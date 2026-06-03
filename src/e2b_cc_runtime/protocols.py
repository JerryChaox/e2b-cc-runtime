from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from e2b_cc_runtime.models import WorkspaceMount


class SandboxCommands(Protocol):
    async def run(
        self,
        cmd: str,
        *,
        timeout: int | None = ...,
        background: bool = ...,
        user: str | None = ...,
        envs: Mapping[str, str] | None = ...,
        on_stdout: Callable[[str], Awaitable[None] | None] | None = ...,
    ) -> Any: ...


class SandboxFiles(Protocol):
    async def write(self, path: str, data: str) -> Any: ...


class SandboxHandle(Protocol):
    @property
    def sandbox_id(self) -> str: ...

    @property
    def commands(self) -> SandboxCommands: ...

    @property
    def files(self) -> SandboxFiles: ...


class SandboxFactory(Protocol):
    async def create(
        self,
        template: str,
        *,
        timeout: int,
        lifecycle: dict[str, Any],
    ) -> SandboxHandle: ...

    async def connect(self, sandbox_id: str) -> SandboxHandle: ...


class WorkspaceProvider(Protocol):
    def mount(self, *, session_id: str) -> WorkspaceMount: ...

    async def prepare(self, *, sandbox: SandboxHandle, session_id: str) -> WorkspaceMount: ...
