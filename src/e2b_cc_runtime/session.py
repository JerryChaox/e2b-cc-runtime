from __future__ import annotations

import asyncio
import json
import shlex
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from e2b_cc_runtime.config import RuntimeConfig
from e2b_cc_runtime.driver_script import build_driver_script
from e2b_cc_runtime.exceptions import SandboxDriverNotReadyError, SandboxTurnError
from e2b_cc_runtime.models import TurnEvent, TurnResult, WorkspaceMount
from e2b_cc_runtime.protocols import SandboxHandle


@dataclass(slots=True)
class SandboxAgentSession:
    sandbox: SandboxHandle
    session_id: str
    config: RuntimeConfig
    mount: WorkspaceMount

    @property
    def sandbox_id(self) -> str:
        return self.sandbox.sandbox_id

    async def driver_ready(self) -> bool:
        driver_path = shlex.quote(self.config.driver.driver_path)
        ready_path = shlex.quote(f"{self.mount.io_dir}/ready")
        result = await self._run(
            f"pgrep -f {driver_path} >/dev/null 2>&1 && "
            f"cat {ready_path} 2>/dev/null || echo __DEAD__",
            timeout=20,
        )
        out = _stdout(result)
        if "__DEAD__" in out:
            return False
        return "continue" in out or "new" in out

    async def cold_boot(self) -> None:
        script = build_driver_script(mount=self.mount, config=self.config.driver)
        await self.sandbox.files.write(self.config.driver.driver_path, script)

        envs = {
            "ANTHROPIC_API_KEY": self.config.anthropic_api_key,
            "ANTHROPIC_AUTH_TOKEN": self.config.anthropic_api_key,
            "ANTHROPIC_MODEL": self.config.driver.model,
            "CLAUDE_CONFIG_DIR": self.mount.state_dir,
            "CC_RUNTIME_WORKSPACE": self.mount.workspace_dir,
            "CC_RUNTIME_APPEND_PROMPT": self.mount.append_prompt or "",
            "CC_RUNTIME_DISALLOWED_TOOLS": json.dumps(list(self.config.driver.disallowed_tools)),
            "CC_RUNTIME_SYSTEM_PROMPT_PRESET": self.config.driver.system_prompt_preset,
            **self.mount.env,
            **self.config.extra_driver_env,
        }
        if self.config.driver.base_url:
            envs["ANTHROPIC_BASE_URL"] = self.config.driver.base_url
        if self.config.driver.small_fast_model:
            envs["ANTHROPIC_SMALL_FAST_MODEL"] = self.config.driver.small_fast_model

        await self.sandbox.commands.run(
            f"python3 -u {shlex.quote(self.config.driver.driver_path)}",
            background=True,
            user="user",
            envs=envs,
            timeout=self.config.sandbox_timeout_seconds,
        )
        await self._await_driver_ready()

    async def _await_driver_ready(self) -> None:
        for _ in range(self.config.driver.ready_timeout_seconds):
            if await self.driver_ready():
                return
            await asyncio.sleep(1)
        raise SandboxDriverNotReadyError(
            f"driver not ready after {self.config.driver.ready_timeout_seconds}s "
            f"(sandbox={self.sandbox_id})"
        )

    async def submit_turn(self, prompt: str, *, turn_id: str | None = None) -> str:
        tid = turn_id or _new_turn_id()
        tmp = f"{self.mount.io_dir}/req-{tid}.json.tmp"
        final = f"{self.mount.io_dir}/req-{tid}.json"
        await self.sandbox.files.write(tmp, json.dumps({"prompt": prompt}, ensure_ascii=False))
        await self._run(f"mv {shlex.quote(tmp)} {shlex.quote(final)}", timeout=10)
        await self._notify_turn(tid)
        return tid

    async def stream_turn(
        self,
        turn_id: str,
        *,
        budget_seconds: float | None = None,
    ) -> AsyncIterator[TurnEvent]:
        budget = budget_seconds or self.config.driver.turn_budget_seconds
        queue: asyncio.Queue[str] = asyncio.Queue()

        def _on_stdout(chunk: str) -> None:
            queue.put_nowait(chunk)

        stream_path = shlex.quote(f"{self.mount.io_dir}/resp-{turn_id}.stream")
        poll = max(self.config.driver.stream_poll_seconds, 0.05)
        handle = await self.sandbox.commands.run(
            f"while [ ! -f {stream_path} ]; do sleep {poll}; done; "
            f"tail -c +1 -f {stream_path}",
            background=True,
            timeout=int(budget),
            on_stdout=_on_stdout,
        )

        buffer = ""
        deadline = time.time() + budget
        try:
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise SandboxTurnError("timeout")
                try:
                    chunk = await asyncio.wait_for(queue.get(), timeout=remaining)
                except TimeoutError as exc:
                    raise SandboxTurnError("timeout") from exc
                buffer += chunk
                cut = buffer.rfind("\n")
                if cut == -1:
                    continue
                ready, buffer = buffer[: cut + 1], buffer[cut + 1 :]
                for line in ready.splitlines():
                    event = _parse_event(line)
                    if event is None:
                        continue
                    if event.get("kind") == "error":
                        raise SandboxTurnError(str(event.get("message") or "error"))
                    if event.get("kind") == "done":
                        return
                    yield event
        finally:
            with _suppress_any():
                await handle.kill()

    async def run_turn(
        self,
        prompt: str,
        *,
        budget_seconds: float | None = None,
    ) -> TurnResult:
        tid = await self.submit_turn(prompt)
        async for _event in self.stream_turn(tid, budget_seconds=budget_seconds):
            pass
        result = await self._run(
            f"cat {shlex.quote(f'{self.mount.io_dir}/resp-{tid}.json')} 2>/dev/null || echo '{{}}'",
            timeout=30,
        )
        return _parse_final(_stdout(result))

    async def _notify_turn(self, tid: str) -> None:
        payload = json.dumps({"tid": tid}).encode("utf-8") + b"\n"
        host = self.config.driver.host
        port = self.config.driver.notify_port
        code = (
            "import socket\n"
            f"payload = {payload!r}\n"
            f"s = socket.create_connection(({host!r}, {port!r}), timeout=3)\n"
            "s.sendall(payload)\n"
            "s.recv(16)\n"
            "s.close()\n"
        )
        with _suppress_any():
            await self._run(f"python3 - <<'PY'\n{code}PY", timeout=5)

    async def _run(
        self,
        cmd: str,
        *,
        timeout: int = 120,
        envs: Mapping[str, str] | None = None,
    ) -> Any:
        try:
            return await self.sandbox.commands.run(cmd, timeout=timeout, envs=envs)
        except Exception as exc:  # noqa: BLE001 - E2B exceptions often still carry stdout.
            return exc


def _new_turn_id() -> str:
    return f"{time.time_ns():020d}-{uuid4().hex}"


def _stdout(result: Any) -> str:
    out = getattr(result, "stdout", None)
    if out is None and isinstance(result, dict):
        out = result.get("stdout")
    if out is None:
        return "" if result is None else str(result)
    return str(out)


def _parse_event(line: str) -> TurnEvent | None:
    try:
        obj = json.loads(line)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    return obj  # type: ignore[return-value]


def _parse_final(raw: str) -> TurnResult:
    obj: dict[str, Any] | None = None
    try:
        obj = json.loads(raw.strip())
    except Exception:
        for line in reversed(raw.strip().splitlines()):
            try:
                parsed = json.loads(line)
            except Exception:
                continue
            if isinstance(parsed, dict):
                obj = parsed
                break
    if not isinstance(obj, dict):
        obj = {"text": raw}
    return TurnResult(
        text=str(obj.get("text") or ""),
        error=_optional_str(obj.get("error")),
        first_byte=_optional_float(obj.get("first_byte")),
        elapsed=_optional_float(obj.get("elapsed")),
        cost=_optional_float(obj.get("cost")),
    )


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None


def _optional_float(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


class _suppress_any:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        return True

    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        return True
