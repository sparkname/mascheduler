"""Sandbox facade selecting Docker isolated mode or explicit local subprocess mode."""
from __future__ import annotations

import asyncio
import logging
import time

from app.core.config import AppSettings, get_settings
from app.core.exceptions import SandboxUnavailableError
from app.sandbox.docker_runner import DockerSandboxRunner, SANDBOX_IMAGE
from app.sandbox.local_runner import LocalSandboxRunner
from app.sandbox.results import SandboxResult

logger = logging.getLogger(__name__)

_DOCKER_PROBE_TTL_SEC = 30.0


class SandboxRunner:
    """Honor SANDBOX_MODE=docker|local. Docker mode never silently falls back to the host."""

    def __init__(self, settings: AppSettings | None = None) -> None:
        self.settings = settings or get_settings()
        scratch = self.settings.project_root / "workspace" / ".sandbox_tmp"
        self.docker_runner = DockerSandboxRunner(
            image=SANDBOX_IMAGE, scratch_root=scratch
        )
        self.local_runner = LocalSandboxRunner(
            scratch_root=scratch.parent / ".sandbox_tmp_local"
        )
        self._docker_probe_ok: bool | None = None
        self._docker_probe_at: float = 0.0

    def _probe_docker_cached(self) -> bool:
        now = time.monotonic()
        if (
            self._docker_probe_ok is not None
            and (now - self._docker_probe_at) < _DOCKER_PROBE_TTL_SEC
        ):
            return self._docker_probe_ok
        ok = self.docker_runner.is_available()
        self._docker_probe_ok = ok
        self._docker_probe_at = now
        return ok

    def effective_mode(self) -> str:
        if self.settings.sandbox_mode == "local":
            return "local"
        if self._probe_docker_cached():
            return "docker"
        raise SandboxUnavailableError(
            "Docker 沙箱不可用。请启动 Docker Desktop 并确认镜像 mascheduler-sandbox:1.0 已构建；"
            "仅在明确设置 SANDBOX_MODE=local 时才允许宿主机子进程模式。"
        )

    async def effective_mode_async(self) -> str:
        if self.settings.sandbox_mode == "local":
            return "local"
        ok = await asyncio.to_thread(self._probe_docker_cached)
        if ok:
            return "docker"
        raise SandboxUnavailableError(
            "Docker 沙箱不可用。请启动 Docker Desktop 并确认镜像 mascheduler-sandbox:1.0 已构建；"
            "仅在明确设置 SANDBOX_MODE=local 时才允许宿主机子进程模式。"
        )

    async def run(
        self,
        files: dict[str, str],
        *,
        test_case: str | None = None,
        timeout_sec: float = 30.0,
        pytest_args: list[str] | None = None,
    ) -> SandboxResult:
        mode = await self.effective_mode_async()
        if mode == "docker":
            return await self.docker_runner.run(
                files,
                test_case=test_case,
                timeout_sec=timeout_sec,
                pytest_args=pytest_args,
            )
        logger.warning("SANDBOX_MODE=local：正在宿主机子进程中执行生成代码，不具备 Docker 隔离")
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
