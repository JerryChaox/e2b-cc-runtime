from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

TurnEventKind = Literal[
    "text_delta",
    "thinking_delta",
    "tool_call",
    "tool_result",
    "done",
    "error",
]


class TurnEvent(TypedDict, total=False):
    kind: TurnEventKind
    text: str
    name: str
    input: dict[str, Any]
    tool_id: str
    content: str
    cost: float | None
    message: str


@dataclass(frozen=True, slots=True)
class TurnResult:
    text: str
    error: str | None = None
    first_byte: float | None = None
    elapsed: float | None = None
    cost: float | None = None


@dataclass(frozen=True, slots=True)
class WorkspaceMount:
    workspace_dir: str
    state_dir: str
    io_dir: str
    env: dict[str, str] = field(default_factory=dict)
    append_prompt: str | None = None
