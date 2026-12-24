"""Pytest sandbox result model and JSON report parser (§6.4)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SandboxResult:
    exit_code: int = -1
    total: int = 0
    passed_count: int = 0
    failed_count: int = 0
    error_count: int = 0
    skipped_count: int = 0
    collection_error: bool = False
    timed_out: bool = False
    duration_sec: float = 0.0
    mode: str = "docker"
    failures: list[dict[str, Any]] = field(default_factory=list)
    stdout_tail: str = ""
    stderr_tail: str = ""

    @property
    def pass_rate(self) -> float:
        if self.timed_out or self.collection_error or self.total <= 0:
            return 0.0
        return max(0.0, min(1.0, self.passed_count / self.total))

    @property
    def pytest_passed(self) -> bool:
        return (
            not self.timed_out
            and not self.collection_error
            and self.exit_code == 0
            and self.failed_count == 0
            and self.error_count == 0
        )

    @property
    def error_brief(self) -> str:
        if self.timed_out:
            return "沙箱执行超时强杀（疑似死循环或长时间阻塞）"
        if self.collection_error:
            tail = (self.stderr_tail or self.stdout_tail)[-1500:]
            return f"pytest 收集/导入失败（exit_code={self.exit_code}）: {tail}"
        parts = [
            f"pytest exit_code={self.exit_code}: "
            f"{self.passed_count} passed, {self.failed_count} failed, "
            f"{self.error_count} errors / {self.total} total"
        ]
        for f in self.failures[:3]:
            tb = (f.get("traceback") or "")[-1500:]
            parts.append(f"[{f.get('nodeid')}] {tb}")
        return "\n".join(parts)[-4000:]

    def to_dict(self) -> dict[str, Any]:
        return {
            "exit_code": self.exit_code,
            "passed": self.pytest_passed,
            "total": self.total,
            "passed_count": self.passed_count,
            "failed_count": self.failed_count,
            "error_count": self.error_count,
            "skipped_count": self.skipped_count,
            "pass_rate": round(self.pass_rate, 4),
            "collection_error": self.collection_error,
            "timed_out": self.timed_out,
            "duration_sec": round(self.duration_sec, 3),
            "mode": self.mode,
            "error_brief": self.error_brief,
            "failures": self.failures[:10],
        }


def parse_pytest_report(
    report: dict[str, Any] | None,
    *,
    exit_code: int,
    stdout: str = "",
    stderr: str = "",
    duration_sec: float = 0.0,
    mode: str = "docker",
    timed_out: bool = False,
) -> SandboxResult:
    res = SandboxResult(
        exit_code=exit_code,
        duration_sec=duration_sec,
        mode=mode,
        timed_out=timed_out,
        stdout_tail=(stdout or "")[-3000:],
        stderr_tail=(stderr or "")[-3000:],
    )
    if timed_out:
        return res

    if report and isinstance(report, dict):
        summary = report.get("summary") or {}
        res.total = int(summary.get("total") or 0)
        res.passed_count = int(summary.get("passed") or 0)
        res.failed_count = int(summary.get("failed") or 0)
        res.error_count = int(summary.get("error") or summary.get("errors") or 0)
        res.skipped_count = int(summary.get("skipped") or 0)
        res.exit_code = int(report.get("exitcode", exit_code))
        for t in report.get("tests") or []:
            if t.get("outcome") in ("failed", "error"):
                tb = ""
                for phase in ("call", "setup", "teardown"):
                    ph = t.get(phase)
                    if isinstance(ph, dict) and ph.get("traceback"):
                        tb = str(ph["traceback"])[-1500:]
                        break
                if not tb:
                    tb = str(t.get("longrepr") or t.get("crash") or "")[-1500:]
                res.failures.append(
                    {"nodeid": t.get("nodeid", ""), "outcome": t.get("outcome"), "traceback": tb}
                )
        # Collection errors: pytest exit code 2 (interrupted/collect error) or errors with no tests
        if res.exit_code == 2 or (res.total == 0 and res.exit_code != 0):
            res.collection_error = True
    else:
        # No JSON report produced (e.g. SyntaxError during collection or crash before report write)
        if exit_code != 0:
            res.collection_error = True

    return res
