"""Local subprocess pytest fallback runner (§6.4 SANDBOX_MODE=local).

Used when Docker Desktop is unavailable. Uses asyncio.create_subprocess_exec +
asyncio.wait_for timeout kill in a temporary directory. Frontend should show a
"当前为本地子进程模式" badge when this mode is active.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

from app.sandbox.results import SandboxResult, parse_pytest_report
from app.sandbox.runner_utils import materialize_workdir

logger = logging.getLogger(__name__)

_SAFE_ENV_KEYS = {
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "PYTHONHOME",
    "VIRTUAL_ENV",
}


def _sanitized_local_env(workdir: Path) -> dict[str, str]:
    """Pass only process-needed variables so generated tests cannot read API keys."""
    env = {k: v for k, v in os.environ.items() if k.upper() in _SAFE_ENV_KEYS}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(workdir.resolve())
    env["PYTHONNOUSERSITE"] = "1"
    return env


def _cleanup_workdir(workdir: Path) -> None:
    try:
        shutil.rmtree(workdir, ignore_errors=True)
    except Exception as exc:  # pragma: no cover - best-effort cleanup
        logger.warning("Failed to cleanup local sandbox dir %s: %s", workdir, exc)


class LocalSandboxRunner:
    mode = "local"

    def __init__(self, *, scratch_root: Path | None = None) -> None:
        self.scratch_root = scratch_root or (
            Path.cwd() / "workspace" / ".sandbox_tmp_local"
        )

    async def _run_async(
        self,
        workdir: Path,
        *,
        timeout_sec: float,
        pytest_args: list[str],
    ) -> SandboxResult:
        report_path = workdir / ".pytest_report.json"
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "--json-report",
            f"--json-report-file={report_path}",
            "-q",
            "-p",
            "no:cacheprovider",
            *pytest_args,
        ]
        env = _sanitized_local_env(workdir)

        t0 = time.perf_counter()
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(workdir),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        timed_out = False
        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(), timeout=timeout_sec
            )
            exit_code = int(proc.returncode if proc.returncode is not None else -1)
        except asyncio.TimeoutError:
            timed_out = True
            proc.kill()
            try:
                await asyncio.wait_for(proc.communicate(), timeout=5)
            except Exception:
                pass
            exit_code = -9
            stdout_b, stderr_b = b"", b"timeout killed"

        duration = time.perf_counter() - t0
        report = None
        if report_path.exists():
            try:
                report = json.loads(report_path.read_text(encoding="utf-8"))
            except Exception:
                report = None

        return parse_pytest_report(
            report,
            exit_code=exit_code,
            stdout=stdout_b.decode("utf-8", errors="replace"),
            stderr=stderr_b.decode("utf-8", errors="replace"),
            duration_sec=duration,
            mode=self.mode,
            timed_out=timed_out,
        )

    async def run(
        self,
        files: dict[str, str],
        *,
        test_case: str | None = None,
        timeout_sec: float = 20.0,
        pytest_args: list[str] | None = None,
    ) -> SandboxResult:
        workdir = self.scratch_root / f"local_{uuid.uuid4().hex[:12]}"
        try:
            materialize_workdir(workdir, files, test_case)
            return await self._run_async(
                workdir,
                timeout_sec=timeout_sec,
                pytest_args=pytest_args or [],
            )
        finally:
            await asyncio.to_thread(_cleanup_workdir, workdir)
