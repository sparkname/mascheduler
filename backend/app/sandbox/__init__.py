"""Sandbox facade selecting Docker isolated mode or local subprocess fallback."""
from __future__ import annotations

import logging

from app.core.config import AppSettings, get_settings
from app.sandbox.docker_runner import DockerSandboxRunner, SANDBOX_IMAGE
from app.sandbox.local_runner import LocalSandboxRunner
from app.sandbox.results import SandboxResult

logger = logging.getLogger(__name__)


class SandboxRunner:
    """Facade honoring SANDBOX_MODE=docker|local and degrading to local if Docker is down."""

    def __init__(self, settings: AppSettings | None = None) -> None:
        self.settings = settings or get_settings()
        scratch = self.settings.project_root / "workspace" / ".sandbox_tmp"
        self.docker_runner = DockerSandboxRunner(
            image=SANDBOX_IMAGE, scratch_root=scratch
        )
        self.local_runner = LocalSandboxRunner(
            scratch_root=scratch.parent / ".sandbox_tmp_local"
        )

    def effective_mode(self) -> str:
        if self.settings.sandbox_mode != "docker":
            return "local"
        return "docker" if self.docker_runner.is_available() else "local"

    async def run(
        self,
        files: dict[str, str],
        *,
        test_case: str | None = None,
        timeout_sec: float = 30.0,
        pytest_args: list[str] | None = None,
    ) -> SandboxResult:
        mode = self.effective_mode()
        if mode == "docker":
            try:
                return await self.docker_runner.run(
                    files,
                    test_case=test_case,
                    timeout_sec=timeout_sec,
                    pytest_args=pytest_args,
                )
            except Exception as exc:
                logger.warning(
                    "Docker sandbox failed (%s); falling back to local runner", exc
                )
        return await self.local_runner.run(
            files,
            test_case=test_case,
            timeout_sec=min(timeout_sec, 30.0),
            pytest_args=pytest_args,
        )


__all__ = [
    "SandboxRunner",
    "DockerSandboxRunner",
    "LocalSandboxRunner",
    "SandboxResult",
    "SANDBOX_IMAGE",
]
