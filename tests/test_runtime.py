from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import pytest

from e2b_cc_runtime.config import RuntimeConfig
from e2b_cc_runtime.driver_script import build_driver_script
from e2b_cc_runtime.models import WorkspaceMount
from e2b_cc_runtime.providers import ArchilMount, LocalMount
from e2b_cc_runtime.registry import RuntimeRegistry
from e2b_cc_runtime.session import SandboxAgentSession


@dataclass
class _Result:
    stdout: str = ""


class _FakeCommands:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run(
        self,
        cmd: str,
        *,
        timeout: int | None = None,
        background: bool = False,
        user: str | None = None,
        envs: Mapping[str, str] | None = None,
        on_stdout: Callable[[str], Awaitable[None] | None] | None = None,
    ) -> Any:
        self.calls.append(
            {
                "cmd": cmd,
                "timeout": timeout,
                "background": background,
                "user": user,
                "envs": dict(envs or {}),
                "on_stdout": on_stdout,
            }
        )
        if "pgrep -f" in cmd:
            return _Result("new")
        return _Result("ok")


class _FakeFiles:
    def __init__(self) -> None:
        self.writes: list[tuple[str, str]] = []

    async def write(self, path: str, data: str) -> Any:
        self.writes.append((path, data))
        return None


class _FakeSandbox:
    def __init__(self, sandbox_id: str = "sbx-1") -> None:
        self._sandbox_id = sandbox_id
        self.commands = _FakeCommands()
        self.files = _FakeFiles()

    @property
    def sandbox_id(self) -> str:
        return self._sandbox_id


class _FakeFactory:
    def __init__(self) -> None:
        self.created: list[str] = []
        self.connected: list[str] = []
        self.next_created = _FakeSandbox("created-1")
        self.next_connected = _FakeSandbox("connected-1")

    async def create(
        self,
        template: str,
        *,
        timeout: int,
        lifecycle: dict[str, Any],
    ) -> _FakeSandbox:
        self.created.append(template)
        return self.next_created

    async def connect(self, sandbox_id: str) -> _FakeSandbox:
        self.connected.append(sandbox_id)
        return self.next_connected


class _Store:
    def __init__(self, value: str | None = None) -> None:
        self.value = value
        self.sets: list[str | None] = []

    async def get(self, session_id: str) -> str | None:
        del session_id
        return self.value

    async def set(self, session_id: str, sandbox_id: str | None) -> None:
        del session_id
        self.value = sandbox_id
        self.sets.append(sandbox_id)


@pytest.mark.asyncio
async def test_local_mount_prepares_sandbox_local_workspace() -> None:
    sandbox = _FakeSandbox()
    provider = LocalMount(
        append_prompt="hint",
        extra_workspace_dirs=(".tooling",),
        env={"TOOL_CONFIG": "/home/user/workspace/.tooling/config.json"},
    )

    mount = await provider.prepare(sandbox=sandbox, session_id="s1")

    assert mount.workspace_dir == "/home/user/workspace"
    assert mount.state_dir == "/home/user/workspace/.claudestate"
    assert mount.io_dir == "/home/user/io"
    assert mount.append_prompt == "hint"
    assert mount.env["TOOL_CONFIG"] == "/home/user/workspace/.tooling/config.json"
    assert "mkdir -p /home/user/workspace" in sandbox.commands.calls[0]["cmd"]
    assert "/home/user/workspace/.tooling" in sandbox.commands.calls[0]["cmd"]


@pytest.mark.asyncio
async def test_archil_mount_prepares_archil_session_and_bind_mount() -> None:
    sandbox = _FakeSandbox()
    provider = ArchilMount(
        disk_id="disk",
        region="us-west",
        mount_token="token",
        extra_workspace_dirs=(".museoncli",),
    )

    mount = await provider.prepare(sandbox=sandbox, session_id="conv-1")

    commands = [call["cmd"] for call in sandbox.commands.calls]
    assert mount.workspace_dir == "/home/user/workspace"
    assert any("archil mount disk /mnt/archil --shared --region us-west" in c for c in commands)
    assert any("archil checkout -f -y /mnt/archil/sessions/conv-1" in c for c in commands)
    assert any("archil prefetch /mnt/archil sessions/conv-1" in c for c in commands)
    assert any(
        "mount --bind /mnt/archil/sessions/conv-1 /home/user/workspace" in c for c in commands
    )
    assert any("/home/user/workspace/.museoncli" in c for c in commands)
    archil_calls = [call for call in sandbox.commands.calls if "archil " in call["cmd"]]
    assert all(call["envs"].get("ARCHIL_MOUNT_TOKEN") == "token" for call in archil_calls)


@pytest.mark.asyncio
async def test_submit_turn_writes_tmp_then_renames_and_notifies() -> None:
    sandbox = _FakeSandbox()
    session = SandboxAgentSession(
        sandbox=sandbox,
        session_id="s1",
        config=RuntimeConfig(
            template_id="tpl",
            e2b_api_key="e2b",
            anthropic_api_key="anth",
            workspace_provider=LocalMount(),
        ),
        mount=WorkspaceMount(
            workspace_dir="/home/user/workspace",
            state_dir="/home/user/workspace/.claudestate",
            io_dir="/home/user/io",
        ),
    )

    tid = await session.submit_turn("hello", turn_id="t1")

    assert tid == "t1"
    assert sandbox.files.writes == [("/home/user/io/req-t1.json.tmp", '{"prompt": "hello"}')]
    commands = [call["cmd"] for call in sandbox.commands.calls]
    assert "mv /home/user/io/req-t1.json.tmp /home/user/io/req-t1.json" in commands[0]
    assert "socket.create_connection(('127.0.0.1', 8765)" in commands[1]


@pytest.mark.asyncio
async def test_registry_resume_does_not_prepare_workspace_again() -> None:
    factory = _FakeFactory()
    store = _Store("existing-1")
    provider = LocalMount()
    registry = RuntimeRegistry(
        sandbox_factory=factory,
        sandbox_id_store=store,
        config=RuntimeConfig(
            template_id="tpl",
            e2b_api_key="e2b",
            anthropic_api_key="anth",
            workspace_provider=provider,
        ),
    )

    session = await registry.get_or_create("s1")

    assert session.sandbox_id == "connected-1"
    assert factory.connected == ["existing-1"]
    assert factory.created == []
    assert not any("mkdir -p" in call["cmd"] for call in factory.next_connected.commands.calls)


def test_driver_script_has_socket_wake_and_sweep() -> None:
    script = build_driver_script(
        mount=WorkspaceMount(
            workspace_dir="/home/user/workspace",
            state_dir="/home/user/workspace/.claudestate",
            io_dir="/home/user/io",
        ),
        config=RuntimeConfig(
            template_id="tpl",
            e2b_api_key="e2b",
            anthropic_api_key="anth",
            workspace_provider=LocalMount(),
        ).driver,
    )

    assert "asyncio.start_server(notify_handler, HOST, PORT)" in script
    assert "asyncio.create_task(sweep_loop())" in script
    assert "await queue.get()" in script
    assert "glob.glob(f\"{IO}/req-*.json\")" in script
