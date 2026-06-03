from __future__ import annotations

from typing import Any, cast

from e2b_cc_runtime.protocols import SandboxFactory, SandboxHandle


class E2BSandboxFactory(SandboxFactory):
    """Thin adapter around ``e2b.AsyncSandbox``.

    The E2B SDK import is lazy so tests and non-E2B callers can import the package
    without the SDK being initialized at process start.
    """

    def __init__(self, *, api_key: str | None = None) -> None:
        self._api_key = api_key

    async def create(
        self,
        template: str,
        *,
        timeout: int,
        lifecycle: dict[str, Any],
    ) -> SandboxHandle:
        from e2b import AsyncSandbox  # type: ignore[import-untyped]

        kwargs: dict[str, Any] = {"timeout": timeout, "lifecycle": lifecycle}
        if self._api_key:
            kwargs["api_key"] = self._api_key
        sandbox = await AsyncSandbox.create(template, **kwargs)
        return cast(SandboxHandle, sandbox)

    async def connect(self, sandbox_id: str) -> SandboxHandle:
        from e2b import AsyncSandbox  # type: ignore[import-untyped]

        kwargs: dict[str, Any] = {}
        if self._api_key:
            kwargs["api_key"] = self._api_key
        sandbox = await AsyncSandbox.connect(sandbox_id, **kwargs)
        return cast(SandboxHandle, sandbox)
