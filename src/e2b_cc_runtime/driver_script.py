from __future__ import annotations

import json

from e2b_cc_runtime.config import DriverConfig
from e2b_cc_runtime.models import WorkspaceMount


def build_driver_script(*, mount: WorkspaceMount, config: DriverConfig) -> str:
    """Render the sandbox-side Python driver.

    The driver runs inside the E2B sandbox, owns one persistent
    ``ClaudeSDKClient``, and processes durable ``req-*.json`` files serially.
    Socket notifications wake it immediately; startup scan + periodic sweep are
    the durability backstops.
    """

    replacements = {
        "__IO_DIR__": json.dumps(mount.io_dir),
        "__WORKSPACE_DIR__": json.dumps(mount.workspace_dir),
        "__NOTIFY_HOST__": json.dumps(config.host),
        "__NOTIFY_PORT__": str(config.notify_port),
        "__SWEEP_SECONDS__": repr(float(config.sweep_seconds)),
        "__SYSTEM_PROMPT_PRESET__": json.dumps(config.system_prompt_preset),
    }
    script = _DRIVER_SCRIPT_TEMPLATE
    for key, value in replacements.items():
        script = script.replace(key, value)
    return script


_DRIVER_SCRIPT_TEMPLATE = r"""
import asyncio, glob, json, os, sys, time

IO = __IO_DIR__
WORKSPACE = __WORKSPACE_DIR__
HOST = __NOTIFY_HOST__
PORT = __NOTIFY_PORT__
SWEEP_SECONDS = __SWEEP_SECONDS__
SYSTEM_PROMPT_PRESET = __SYSTEM_PROMPT_PRESET__

os.makedirs(IO, exist_ok=True)

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)


def _log(*a):
    print("[e2b-cc-driver]", *a, file=sys.stderr, flush=True)


def _options():
    append_parts = []
    env_append = os.environ.get("CC_RUNTIME_APPEND_PROMPT", "")
    if env_append.strip():
        append_parts.append(env_append)
    try:
        file_append = open("/home/user/.append.txt").read()
        if file_append.strip():
            append_parts.append(file_append)
    except Exception:
        pass
    sysp = {"type": "preset", "preset": SYSTEM_PROMPT_PRESET}
    append = "\n\n".join(append_parts)
    if append.strip():
        sysp["append"] = append
    cfg = os.environ.get("CLAUDE_CONFIG_DIR", "")
    cont = bool(glob.glob(f"{cfg}/projects/*/*.jsonl")) if cfg else False
    try:
        disallowed = json.loads(os.environ.get("CC_RUNTIME_DISALLOWED_TOOLS", "[]"))
    except Exception:
        disallowed = []
    opts = ClaudeAgentOptions(
        cwd=os.environ.get("CC_RUNTIME_WORKSPACE", WORKSPACE),
        permission_mode="bypassPermissions",
        system_prompt=sysp,
        model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5"),
        include_partial_messages=True,
        continue_conversation=cont,
        disallowed_tools=disallowed,
    )
    return opts, cont


async def _new_client():
    opts, cont = _options()
    client = ClaudeSDKClient(options=opts)
    await client.connect()
    open(f"{IO}/ready", "w").write("continue" if cont else "new")
    return client


def _emit(sp, obj):
    sp.write(json.dumps(obj, ensure_ascii=False))
    sp.write("\n")
    sp.flush()


def _block_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for p in content:
            if isinstance(p, dict):
                out.append(str(p.get("text") or p.get("content") or ""))
            else:
                out.append(str(p))
        return "".join(out)
    return "" if content is None else str(content)


async def _run_turn(client, prompt, tid):
    t0 = time.time()
    first = None
    texts = []
    cost = None
    sp = open(f"{IO}/resp-{tid}.stream", "w")
    try:
        await client.query(prompt)
        async for m in client.receive_response():
            if isinstance(m, StreamEvent):
                ev = m.event or {}
                if ev.get("type") == "content_block_delta":
                    d = ev.get("delta", {})
                    if d.get("type") == "text_delta":
                        if first is None:
                            first = time.time() - t0
                        tk = d.get("text", "")
                        texts.append(tk)
                        _emit(sp, {"kind": "text_delta", "text": tk})
                    elif d.get("type") == "thinking_delta":
                        _emit(sp, {"kind": "thinking_delta", "text": d.get("thinking", "")})
            elif isinstance(m, AssistantMessage):
                for b in m.content:
                    if isinstance(b, ToolUseBlock):
                        _emit(
                            sp,
                            {
                                "kind": "tool_call",
                                "name": b.name,
                                "input": b.input if isinstance(b.input, dict) else {},
                            },
                        )
            elif isinstance(m, UserMessage):
                content = m.content
                if isinstance(content, list):
                    for b in content:
                        if isinstance(b, ToolResultBlock):
                            txt = _block_text(b.content)
                            _emit(
                                sp,
                                {
                                    "kind": "tool_result",
                                    "tool_id": str(b.tool_use_id or ""),
                                    "content": txt[:300],
                                },
                            )
            elif isinstance(m, ResultMessage):
                cost = getattr(m, "total_cost_usd", None)
        _emit(sp, {"kind": "done", "cost": cost})
        out = {
            "text": "".join(texts),
            "first_byte": first,
            "elapsed": time.time() - t0,
            "cost": cost,
        }
    finally:
        sp.close()
    json.dump(out, open(f"{IO}/resp-{tid}.json", "w"))
    open(f"{IO}/resp-{tid}.done", "w").write("1")


def _finalize_error(tid, msg, t0):
    try:
        with open(f"{IO}/resp-{tid}.stream", "a") as sp:
            _emit(sp, {"kind": "error", "message": msg[:300]})
    except Exception:
        pass
    try:
        json.dump({"error": msg, "elapsed": time.time() - t0}, open(f"{IO}/resp-{tid}.json", "w"))
    except Exception:
        pass
    try:
        open(f"{IO}/resp-{tid}.done", "w").write("1")
    except Exception:
        pass


def _tid_from_req(path):
    name = os.path.basename(path)
    if not name.startswith("req-") or not name.endswith(".json"):
        return ""
    return name[4:-5]


async def main():
    client = await _new_client()
    queue = asyncio.Queue()
    queued = set()
    active = set()

    def enqueue(tid):
        if not tid or tid in queued or tid in active:
            return
        if os.path.exists(f"{IO}/resp-{tid}.done"):
            return
        queued.add(tid)
        queue.put_nowait(tid)

    async def scan_once():
        for rq in sorted(glob.glob(f"{IO}/req-*.json")):
            enqueue(_tid_from_req(rq))

    async def sweep_loop():
        while True:
            await scan_once()
            await asyncio.sleep(SWEEP_SECONDS)

    async def notify_handler(reader, writer):
        try:
            raw = await reader.readline()
            obj = json.loads(raw.decode("utf-8") or "{}")
            if obj.get("scan"):
                await scan_once()
            else:
                enqueue(str(obj.get("tid") or ""))
            writer.write(b"ok\n")
            await writer.drain()
        except Exception as e:
            _log("notify error:", repr(e))
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    try:
        server = await asyncio.start_server(notify_handler, HOST, PORT)
        asyncio.create_task(server.serve_forever())
        _log(f"notify listening on {HOST}:{PORT}")
    except Exception as e:
        _log("notify unavailable, relying on sweep:", repr(e))

    await scan_once()
    asyncio.create_task(sweep_loop())

    while True:
        tid = await queue.get()
        queued.discard(tid)
        if os.path.exists(f"{IO}/resp-{tid}.done"):
            continue
        active.add(tid)
        t0 = time.time()
        try:
            try:
                prompt = json.load(open(f"{IO}/req-{tid}.json")).get("prompt")
            except Exception as e:
                _finalize_error(tid, f"bad request: {e}", t0)
                continue
            if not prompt:
                _finalize_error(tid, "empty prompt", t0)
                continue
            await _run_turn(client, prompt, tid)
        except Exception as e:
            _log("turn failed tid=%s err=%r" % (tid, e))
            _finalize_error(tid, str(e) or type(e).__name__, t0)
            try:
                await client.disconnect()
            except Exception:
                pass
            try:
                client = await _new_client()
            except Exception as e2:
                _log("client recreate failed:", repr(e2))
        finally:
            active.discard(tid)


asyncio.run(main())
"""
