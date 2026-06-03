from __future__ import annotations

from typing import Protocol

from e2b_cc_runtime.config import RuntimeConfig
from e2b_cc_runtime.exceptions import SandboxDriverNotReadyError
from e2b_cc_runtime.protocols import SandboxFactory
from e2b_cc_runtime.session import SandboxAgentSession


class SandboxIdStore(Protocol):
    """Application-provided persistence for ``session_id -> sandbox_id``."""

    async def get(self, session_id: str) -> str | None: ...

    async def set(self, session_id: str, sandbox_id: str | None) -> None: ...


class RuntimeRegistry:
    """Resolve a reusable sandbox session by application-level session id."""

    def __init__(
        self,
        *,
        sandbox_factory: SandboxFactory,
        sandbox_id_store: SandboxIdStore,
        config: RuntimeConfig,
    ) -> None:
        self._factory = sandbox_factory
        self._store = sandbox_id_store
        self._config = config

    async def get_or_create(self, session_id: str) -> SandboxAgentSession:
        existing_id = await self._store.get(session_id)
        if existing_id:
            session = await self._try_resume(session_id, existing_id)
            if session is not None:
                return session
            await self._store.set(session_id, None)
        return await self._cold_boot(session_id)

    async def _try_resume(
        self,
        session_id: str,
        sandbox_id: str,
    ) -> SandboxAgentSession | None:
        try:
            handle = await self._factory.connect(sandbox_id)
        except Exception:
            return None
        session = SandboxAgentSession(
            sandbox=handle,
            session_id=session_id,
            config=self._config,
            mount=self._config.workspace_provider.mount(session_id=session_id),
        )
        try:
            if await session.driver_ready():
                return session
        except Exception:
            return None
        return None

    async def _cold_boot(self, session_id: str) -> SandboxAgentSession:
        handle = await self._factory.create(
            self._config.template_id,
            timeout=self._config.sandbox_timeout_seconds,
            lifecycle=dict(self._config.lifecycle),
        )
        mount = await self._config.workspace_provider.prepare(
            sandbox=handle,
            session_id=session_id,
        )
        session = SandboxAgentSession(
            sandbox=handle,
            session_id=session_id,
            config=self._config,
            mount=mount,
        )
        try:
            await session.cold_boot()
        except SandboxDriverNotReadyError:
            raise
        await self._store.set(session_id, handle.sandbox_id)
        return session
