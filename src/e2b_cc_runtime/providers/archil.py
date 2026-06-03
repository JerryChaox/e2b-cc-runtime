from __future__ import annotations

from dataclasses import dataclass

from e2b_cc_runtime.models import WorkspaceMount
from e2b_cc_runtime.protocols import SandboxHandle, WorkspaceProvider


@dataclass(frozen=True, slots=True)
class ArchilMount(WorkspaceProvider):
    """Mount an Archil-backed per-session workspace inside the sandbox."""

    disk_id: str
    region: str
    mount_token: str
    disk_root: str = "/mnt/archil"
    workspace_dir: str = "/home/user/workspace"
    io_dir: str = "/home/user/io"
    state_subdir: str = ".claudestate"
    session_prefix: str = "sessions"
    append_prompt: str | None = None
    extra_workspace_dirs: tuple[str, ...] = ()
    env: dict[str, str] | None = None
    prefetch: bool = True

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
        session_rel = f"{self.session_prefix}/{session_id}"
        session_dir = f"{self.disk_root}/{session_rel}"
        token_env = {"ARCHIL_MOUNT_TOKEN": self.mount_token}
        mount = self.mount(session_id=session_id)
        extra_dirs = " ".join(
            f"{self.workspace_dir}/{part.strip('/')}" for part in self.extra_workspace_dirs
        )

        await sandbox.commands.run(f"sudo mkdir -p {self.disk_root}", timeout=120)
        await sandbox.commands.run(
            f"sudo -E archil mount {self.disk_id} {self.disk_root} "
            f"--shared --region {self.region} 2>&1 | tail -1",
            envs=token_env,
            timeout=120,
        )
        await sandbox.commands.run(f"sudo mkdir -p {session_dir}", timeout=120)
        await sandbox.commands.run(
            f"sudo -E archil checkout -f -y {session_dir} 2>&1 | tail -1",
            envs=token_env,
            timeout=120,
        )
        if self.prefetch:
            await sandbox.commands.run(
                f"sudo -E archil prefetch {self.disk_root} {session_rel} 2>&1 | tail -1",
                envs=token_env,
                timeout=120,
            )

        await sandbox.commands.run(
            f"sudo mkdir -p {self.workspace_dir} && "
            f"sudo mount --bind {session_dir} {self.workspace_dir} && "
            f"sudo chown -R user:user {self.workspace_dir} 2>/dev/null; "
            f"mkdir -p {self.io_dir} {mount.state_dir} {extra_dirs}; "
            f"chmod 777 {self.io_dir}; touch /home/user/.append.txt; echo ok",
            timeout=120,
        )
        return mount
