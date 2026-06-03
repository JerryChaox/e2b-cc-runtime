from __future__ import annotations

from dataclasses import dataclass

from e2b_cc_runtime.models import WorkspaceMount
from e2b_cc_runtime.protocols import SandboxHandle, WorkspaceProvider


@dataclass(frozen=True, slots=True)
class LocalMount(WorkspaceProvider):
    """Use sandbox-local directories as the runtime workspace.

    This provider does not mount external storage. Claude state survives sandbox
    pause/resume while the sandbox exists, but not sandbox deletion.
    """

    workspace_dir: str = "/home/user/workspace"
    io_dir: str = "/home/user/io"
    state_subdir: str = ".claudestate"
    append_prompt: str | None = None
    extra_workspace_dirs: tuple[str, ...] = ()
    env: dict[str, str] | None = None

    def mount(self, *, session_id: str) -> WorkspaceMount:
        del session_id
        return WorkspaceMount(
            workspace_dir=self.workspace_dir,
            state_dir=f"{self.workspace_dir}/{self.state_subdir}",
            io_dir=self.io_dir,
            env=dict(self.env or {}),
            append_prompt=self.append_prompt,
        )

    async def prepare(self, *, sandbox: SandboxHandle, session_id: str) -> WorkspaceMount:
        mount = self.mount(session_id=session_id)
        extra_dirs = " ".join(
            f"{self.workspace_dir}/{part.strip('/')}" for part in self.extra_workspace_dirs
        )
        await sandbox.commands.run(
            f"mkdir -p {self.workspace_dir} {self.io_dir} {mount.state_dir} {extra_dirs}; "
            f"chmod 777 {self.io_dir}; touch /home/user/.append.txt; echo ok",
            timeout=120,
        )
        return mount
