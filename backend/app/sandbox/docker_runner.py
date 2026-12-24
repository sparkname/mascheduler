"""Docker isolated pytest sandbox runner (§6.4).

Isolation guarantees:
- image: mascheduler-sandbox:1.0 (pre-installed pytest / fastapi / pydantic / httpx ...)
- network_mode="none" (断网), mem_limit="256m", nano_cpus=500_000_000 (0.5 CPU)
- host-side wall-clock timeout (default 30s) -> kill + force remove (--rm semantics)
- workspace mounted from a temporary isolated copy, never the project root
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import shutil
import tarfile
import time
import uuid
from pathlib import Path

import docker
from docker.errors import DockerException, NotFound

from app.sandbox.results import SandboxResult, parse_pytest_report
from app.sandbox.runner_utils import materialize_workdir

logger = logging.getLogger(__name__)

SANDBOX_IMAGE = "mascheduler-sandbox:1.0"


class DockerSandboxRunner:
    mode = "docker"

    def __init__(
        self,
        *,
        image: str = SANDBOX_IMAGE,
        memory_limit: str = "256m",
        nano_cpus: int = 500_000_000,
        scratch_root: Path | None = None,
        client: docker.DockerClient | None = None,
    ) -> None:
        self.image = image
        self.memory_limit = memory_limit
        self.nano_cpus = nano_cpus
        self.scratch_root = scratch_root or (
            Path.cwd() / "workspace" / ".sandbox_tmp"
        )
        self._client = client

    def _get_client(self) -> docker.DockerClient:
        if self._client is None:
            self._client = docker.from_env(timeout=120)
        return self._client

    @staticmethod
    def is_available(image: str = SANDBOX_IMAGE) -> bool:
        try:
            client = docker.from_env(timeout=5)
            client.ping()
            client.images.get(image)
            return True
        except DockerException:
            return False

    def _run_sync(
        self,
        workdir: Path,
        *,
        timeout_sec: float,
        pytest_args: list[str],
    ) -> SandboxResult:
        client = self._get_client()
        name = f"mascheduler_sb_{uuid.uuid4().hex[:10]}"
        cmd = [
            "python",
            "-m",
            "pytest",
            "--json-report",
            "--json-report-file=/tmp/pytest_report.json",
            "-q",
            "-p",
            "no:cacheprovider",
            *pytest_args,
        ]
        t0 = time.perf_counter()
        container = None
        timed_out = False
        exit_code = -1
        logs_raw = b""
        report: dict | None = None
        try:
            container = client.containers.run(
                self.image,
                command=cmd,
                detach=True,
                name=name,
                working_dir="/work",
                volumes={str(workdir.resolve()): {"bind": "/work", "mode": "rw"}},
                network_mode="none",
                mem_limit=self.memory_limit,
                nano_cpus=self.nano_cpus,
                environment={"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": "/work"},
                auto_remove=False,
            )
            deadline = t0 + timeout_sec
            while time.perf_counter() < deadline:
                container.reload()
                if container.status in ("exited", "dead"):
                    exit_code = int(container.attrs.get("State", {}).get("ExitCode", -1))
                    break
                time.sleep(0.15)
            else:
                timed_out = True
                try:
                    container.kill()
                except Exception:
                    pass
                exit_code = -9

            try:
                logs_raw = container.logs(stdout=True, stderr=True) or b""
            except Exception:
                logs_raw = b""

            if not timed_out:
                try:
                    stream, _stat = container.get_archive("/tmp/pytest_report.json")
                    data = b"".join(chunk for chunk in stream)
                    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
                        member = tf.extractfile("pytest_report.json")
                        if member is not None:
                            report = json.loads(member.read().decode("utf-8"))
                except Exception as exc:
                    logger.warning("Failed to read pytest report from sandbox: %s", exc)
        except Exception as exc:
            logger.error("Docker sandbox execution error: %s", exc)
            return SandboxResult(
                exit_code=-1,
                stderr_tail=str(exc)[-3000:],
                duration_sec=time.perf_counter() - t0,
                mode=self.mode,
            )
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except (NotFound, Exception):
                    pass

        text = logs_raw.decode("utf-8", errors="replace")
        duration = time.perf_counter() - t0
        res = parse_pytest_report(
            report,
            exit_code=exit_code,
            stdout=text,
            stderr="",
            duration_sec=duration,
            mode=self.mode,
            timed_out=timed_out,
        )
        return res

    async def run(
        self,
        files: dict[str, str],
        *,
        test_case: str | None = None,
        timeout_sec: float = 30.0,
        pytest_args: list[str] | None = None,
    ) -> SandboxResult:
        workdir = self.scratch_root / f"job_{uuid.uuid4().hex[:12]}"
        try:
            materialize_workdir(workdir, files, test_case)
            return await asyncio.to_thread(
                self._run_sync,
                workdir,
                timeout_sec=timeout_sec,
                pytest_args=pytest_args or [],
            )
        finally:
            # Deliberately keep the unique workdir instead of shutil.rmtree:
            # long-lived benchmark processes perform thousands of sandbox runs and
            # repeated deletions accumulate into the environment's bulk-delete guard.
            # Each workdir is uniquely named and lives under gitignored workspace/.
            pass
