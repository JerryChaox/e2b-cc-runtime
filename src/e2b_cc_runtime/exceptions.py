class SandboxRuntimeError(RuntimeError):
    """Base exception for sandbox runtime failures."""


class SandboxDriverNotReadyError(SandboxRuntimeError):
    """Raised when a sandbox driver process cannot be observed as ready."""


class SandboxTurnError(SandboxRuntimeError):
    """Raised when a sandbox turn returns an error or times out."""
