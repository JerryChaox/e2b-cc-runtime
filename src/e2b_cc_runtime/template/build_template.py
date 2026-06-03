from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class TemplateBuildConfig:
    name: str = "e2b-cc-runtime"
    base_template: str = "base"
    include_archil: bool = False
    cpu_count: int = 2
    memory_mb: int = 2048


_LIBFUSE2_DEB = (
    "http://deb.debian.org/debian/pool/main/f/fuse/libfuse2_2.9.9-6%2Bb1_amd64.deb"
)


def build_template(config: TemplateBuildConfig | None = None) -> Any:
    """Build an E2B template with ``claude-agent-sdk`` installed.

    ``include_archil=True`` also installs libfuse2 and the Archil CLI so
    ``ArchilMount`` can work without per-cold-boot installation.
    """

    from e2b import Template  # type: ignore[import-untyped]

    cfg = config or TemplateBuildConfig()
    builder = Template().from_template(cfg.base_template).pip_install("claude-agent-sdk")
    if cfg.include_archil:
        builder = (
            builder.run_cmd(
                f"curl -fsSL -o /tmp/lf2.deb '{_LIBFUSE2_DEB}' "
                "&& apt-get install -y /tmp/lf2.deb && rm -f /tmp/lf2.deb",
                user="root",
            )
            .run_cmd("curl -fsSL https://archil.com/install | sh", user="root")
            .run_cmd(
                "archil --version && "
                "python3 -c 'import claude_agent_sdk; print(\"sdk ok\")' && "
                "ldconfig -p | grep -q libfuse.so.2 && echo BAKED_OK",
                user="root",
            )
        )
    else:
        builder = builder.run_cmd(
            "python3 -c 'import claude_agent_sdk; print(\"sdk ok\")'",
            user="root",
        )
    return Template.build(
        builder,
        name=cfg.name,
        cpu_count=cfg.cpu_count,
        memory_mb=cfg.memory_mb,
        on_build_logs=lambda event: print("  ", getattr(event, "message", event)),
    )
