from __future__ import annotations

from dataclasses import dataclass, field

from e2b_cc_runtime.protocols import WorkspaceProvider


@dataclass(frozen=True, slots=True)
class DriverConfig:
    driver_path: str = "/home/user/driver.py"
    host: str = "127.0.0.1"
    notify_port: int = 8765
    ready_timeout_seconds: int = 90
    stream_poll_seconds: float = 0.15
    sweep_seconds: float = 10.0
    turn_budget_seconds: float = 300.0
    model: str = "claude-sonnet-4-5"
    small_fast_model: str | None = None
    base_url: str | None = None
    disallowed_tools: tuple[str, ...] = ("WebSearch", "WebFetch")
    system_prompt_preset: str = "claude_code"


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    template_id: str
    e2b_api_key: str
    anthropic_api_key: str
    workspace_provider: WorkspaceProvider
    sandbox_timeout_seconds: int = 15 * 60
    lifecycle: dict[str, object] = field(
        default_factory=lambda: {"on_timeout": "pause", "auto_resume": True}
    )
    driver: DriverConfig = field(default_factory=DriverConfig)
    extra_driver_env: dict[str, str] = field(default_factory=dict)
