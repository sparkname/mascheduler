"""Sealed terminal scorer for thesis experiments (§9.4, Step 5).

CaseScore = 0.50 * PytestPassRate + 0.30 * AcceptancePassRate + 0.20 * StaticRuleScore
Success iff CaseScore >= score_threshold (default 0.85) and PytestPassRate > 0.

The sealed test_case.py is executed inside the offline Docker sandbox
(`network_mode="none"`), together with non-pytest checks.py and AST static rules.
Staging directories are uniquely named and never deleted in-process (avoiding any
host process bulk-delete hooks); they also serve as auditable exam evidence.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

BENCH_DIR = REPO_ROOT / "benchmarks"
CASES_DIR = BENCH_DIR / "cases"
sys.path.insert(0, str(BENCH_DIR))

from case_defs.exam_lib import EXAM_RUNNER_PY, STATIC_RULES_PY  # noqa: E402

SANDBOX_IMAGE = "mascheduler-sandbox:1.0"

RESERVED_EXAM_NAMES = {
    "test_case.py",
    "checks.py",
    "_sealed_checks.py",
    "_static_rules.py",
    "_exam_runner.py",
    "_pytest_report.json",
    "_exam_result.json",
}


def load_case_meta(case_id: str) -> dict[str, Any]:
    p = CASES_DIR / case_id / "case.yaml"
    if not p.exists():
        raise KeyError(f"找不到密封用例目录文件 {p}")
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def _safe_rel(rel: str) -> Path | None:
    p = Path(rel.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts or not str(p) or str(p) == ".":
        return None
    return p


def _is_test_path(rel: str) -> bool:
    name = rel.replace("\\", "/").split("/")[-1].lower()
    return name in RESERVED_EXAM_NAMES or name.startswith("test_") or name.endswith("_test.py")


def _node_depths(nodes: list[dict[str, Any]]) -> dict[str, int]:
    deps = {n["node_id"]: list(n.get("depends_on") or []) for n in nodes}
    depth: dict[str, int] = {}

    def calc(nid: str, visiting: set[str]) -> int:
        if nid in depth:
            return depth[nid]
        if nid in visiting:
            return 0
        visiting.add(nid)
        val = 0
        for d in deps.get(nid, []):
            if d in deps:
                val = max(val, calc(d, visiting) + 1)
        visiting.discard(nid)
        depth[nid] = val
        return val

    for nid in deps:
        calc(nid, set())
    return depth


def _normalize_files_map(raw: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    files = raw.get("files")
    if isinstance(files, dict):
        return {str(k): str(v) for k, v in files.items() if v is not None}
    if isinstance(files, list):
        out = {}
        for item in files:
            if isinstance(item, dict) and item.get("path"):
                out[str(item["path"])] = str(item.get("content", ""))
        return out
    return {}


def assemble_project_files(records: list[dict[str, Any]]) -> dict[str, str]:
    """Assemble final deliverable files from task node outputs.

    Each record: {node_id, preferred_role/role, depends_on, status, files (or output_json), finished_at}.
    Strategy:
      - Only SUCCESS nodes contribute deliverables (failed/skipped nodes never deliver final code).
      - Base docs/schema from Designer merged first.
      - Coder source files merged in topological depth order (downstream integrator nodes
        that saw upstream code override earlier fragments at the same path).
      - DocReviewer README.md preferred last if non-trivial; test scripts excluded from deliverables.
    """
    # Only SUCCESS nodes deliver final artifacts (records without status default to SUCCESS for unit tests)
    records = [r for r in records if r.get("status", "SUCCESS") == "SUCCESS"]
    depths = _node_depths(records)

    def role_of(r: dict[str, Any]) -> str:
        return r.get("preferred_role") or r.get("role") or (r.get("definition") or {}).get("preferred_role") or ""

    def files_of(r: dict[str, Any]) -> dict[str, str]:
        if "files" in r and isinstance(r["files"], dict):
            return _normalize_files_map({"files": r["files"]})
        return _normalize_files_map(r.get("output_json") or {})

    sorted_nodes = sorted(records, key=lambda r: (depths.get(r["node_id"], 0), str(r.get("finished_at") or ""), r["node_id"]))
    merged: dict[str, str] = {}

    # 1) Non-code support files (e.g. Designer schema.sql, design.md)
    for r in sorted_nodes:
        if role_of(r) == "TesterAgent":
            continue
        for rel, content in files_of(r).items():
            rp = _safe_rel(rel)
            if rp is None or _is_test_path(rel):
                continue
            name = rp.name.lower()
            if name.endswith((".sql",)) or (name.endswith(".md") and name != "readme.md"):
                merged[rp.as_posix()] = content

    # 2) Coder deliverables in topological depth order
    for r in sorted_nodes:
        role = role_of(r)
        for rel, content in files_of(r).items():
            rp = _safe_rel(rel)
            if rp is None or _is_test_path(rel):
                continue
            if role in ("CoderAgent", "DesignerAgent", "") or rp.as_posix() not in merged:
                # Prefer Coder code files; allow non-Coder only when Coder did not already provide the path
                if role != "CoderAgent" and rp.as_posix() in merged:
                    continue
                merged[rp.as_posix()] = content

    # 3) README.md: prefer DocReviewer's README when it is substantial, otherwise longest README candidate
    candidates = []
    for r in sorted_nodes:
        for rel, content in files_of(r).items():
            if Path(rel).name.lower() == "readme.md" and _safe_rel(rel) is not None:
                candidates.append((role_of(r), content))
    best_readme = None
    for role, content in candidates:
        if role == "DocReviewerAgent" and len(content.strip()) >= 150:
            best_readme = content
            break
    if best_readme is None and candidates:
        best_readme = max((c for _r, c in candidates), key=len)
    if best_readme is not None:
        merged["README.md"] = best_readme

    return merged


def compute_static_rules_locally(files: dict[str, str]) -> tuple[float, list[dict]]:
    ns: dict[str, Any] = {}
    exec(compile(STATIC_RULES_PY, "<static_rules>", "exec"), ns)
    import tempfile

    # Use in-memory staging on host (unique dir, overwrite only, no delete calls)
    tmp = Path(os.environ.get("TEMP") or os.environ.get("TMPDIR") or "/tmp") / f"mas_static_{uuid.uuid4().hex[:10]}"
    tmp.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        rp = _safe_rel(rel)
        if rp is not None:
            dest = tmp / rp
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
    return ns["compute_static_rule_score"](tmp)


class SealedExamRunner:
    """Runs sealed test_case.py + checks.py + static rules in offline Docker sandbox."""

    def __init__(
        self,
        *,
        image: str = SANDBOX_IMAGE,
        work_root: Path | None = None,
        timeout_sec: float = 120.0,
        mode: str = "docker",
        mem_limit: str = "512m",
        nano_cpus: int = 1_000_000_000,
    ) -> None:
        self.image = image
        self.work_root = work_root or (BENCH_DIR / "results" / "exam_work")
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.timeout_sec = float(timeout_sec)
        self.mode = mode
        self.mem_limit = mem_limit
        self.nano_cpus = nano_cpus
        self._client = None

    def _docker(self):
        if self._client is None:
            import docker

            self._client = docker.from_env(timeout=120)
        return self._client

    def _stage(self, case_id: str, files: dict[str, str], run_key: str) -> Path:
        safe_key = re.sub(r"[^A-Za-z0-9_.-]", "_", run_key or "run")[:48]
        stage = self.work_root / f"{case_id}_{safe_key}_{uuid.uuid4().hex[:8]}"
        stage.mkdir(parents=True, exist_ok=False)
        for rel, content in files.items():
            rp = _safe_rel(rel)
            if rp is None or rel in RESERVED_EXAM_NAMES or rp.name in RESERVED_EXAM_NAMES:
                continue
            dest = stage / rp
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content or "", encoding="utf-8")

        cdir = CASES_DIR / case_id
        (stage / "test_case.py").write_text((cdir / "test_case.py").read_text(encoding="utf-8"), encoding="utf-8")
        (stage / "_sealed_checks.py").write_text((cdir / "checks.py").read_text(encoding="utf-8"), encoding="utf-8")
        (stage / "_static_rules.py").write_text(STATIC_RULES_PY, encoding="utf-8")
        (stage / "_exam_runner.py").write_text(EXAM_RUNNER_PY, encoding="utf-8")
        return stage

    @staticmethod
    def _postprocess(result: dict[str, Any], case_id: str, run_key: str, stage: Path) -> dict[str, Any]:
        threshold = float(load_case_meta(case_id).get("score_threshold", 0.85))
        out = dict(result)
        out["score_threshold"] = threshold
        out["case_score"] = round(float(out.get("case_score", 0.0)), 4)
        out["success"] = bool(out["case_score"] >= threshold and float(out.get("pytest_pass_rate", 0.0)) > 0)
        out["case_id"] = case_id
        out["run_key"] = run_key
        out["exam_workdir"] = stage.as_posix()
        out["score_formula"] = "0.50*PytestPassRate + 0.30*AcceptancePassRate + 0.20*StaticRuleScore"
        return out

    def score(self, case_id: str, files: dict[str, str], *, run_key: str = "") -> dict[str, Any]:
        stage = self._stage(case_id, files, run_key)
        if self.mode != "docker":
            return self._score_local_subprocess(case_id, stage, run_key)

        import docker
        from docker.errors import DockerException

        client = self._docker()
        name = f"mas_exam_{uuid.uuid4().hex[:12]}"
        container = None
        timed_out = False
        exit_code = -1
        result: dict[str, Any] | None = None
        t0 = time.perf_counter()
        try:
            container = client.containers.run(
                self.image,
                command=["python", "_exam_runner.py"],
                detach=True,
                name=name,
                working_dir="/work",
                volumes={str(stage.resolve()): {"bind": "/work", "mode": "rw"}},
                network_mode="none",
                mem_limit=self.mem_limit,
                nano_cpus=self.nano_cpus,
                environment={
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONPATH": "/work",
                    "EXAM_ROOT": "/work",
                },
                auto_remove=False,
            )
            deadline = t0 + self.timeout_sec
            while time.perf_counter() < deadline:
                container.reload()
                if container.status in ("exited", "dead"):
                    exit_code = int(container.attrs.get("State", {}).get("ExitCode", -1))
                    break
                time.sleep(0.2)
            else:
                timed_out = True
                try:
                    container.kill()
                except Exception:
                    pass
            try:
                stream, _stat = container.get_archive("/work/_exam_result.json")
                raw = b"".join(chunk for chunk in stream)
                with tarfile.open(fileobj=io.BytesIO(raw)) as tf:
                    member = tf.extractfile("_exam_result.json")
                    if member is not None:
                        result = json.loads(member.read().decode("utf-8"))
            except Exception:
                result = None
        except DockerException as exc:
            result = None
            err_detail = str(exc)[:800]
        else:
            err_detail = ""
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except Exception:
                    pass

        if result is None:
            result = {
                "pytest_pass_rate": 0.0,
                "pytest_passed": 0,
                "pytest_failed": 0,
                "pytest_errors": 0,
                "pytest_total": 0,
                "pytest_exit_code": -9 if timed_out else exit_code,
                "pytest_collection_error": True,
                "acceptance_pass_rate": 0.0,
                "acceptance_passed": 0,
                "acceptance_total": 0,
                "acceptance_items": [],
                "static_rule_score": 0.0,
                "static_deductions": [],
                "case_score": 0.0,
                "success": False,
                "score_mode": "sealed_case_score_v1",
                "exam_error": "sandbox_timeout" if timed_out else f"exam_container_failed: {err_detail or f'exit={exit_code}'}",
                "exam_duration_sec": round(time.perf_counter() - t0, 3),
            }
        return self._postprocess(result, case_id, run_key, stage)

    def _score_local_subprocess(self, case_id: str, stage: Path, run_key: str) -> dict[str, Any]:
        env = dict(os.environ, EXAM_ROOT=str(stage.resolve()), PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(stage.resolve()))
        timed_out = False
        try:
            proc = subprocess.run(
                [sys.executable, str(stage / "_exam_runner.py")],
                cwd=str(stage.resolve()),
                env=env,
                capture_output=True,
                text=True,
                timeout=self.timeout_sec,
            )
        except subprocess.TimeoutExpired:
            proc = None
            timed_out = True
        p = stage / "_exam_result.json"
        result = json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
        if result is None:
            result = {
                "pytest_pass_rate": 0.0,
                "acceptance_pass_rate": 0.0,
                "static_rule_score": 0.0,
                "case_score": 0.0,
                "success": False,
                "pytest_total": 0,
                "exam_error": "local_timeout" if timed_out else "no_exam_result",
            }
        return self._postprocess(result, case_id, run_key, stage)


def summarize_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Mean/std summary helpers shared by run_all and plot verification."""
    out: dict[str, Any] = {}
    for key in ("case_score", "makespan_sec", "first_pass_rate", "avg_retry", "total_tokens", "cost_yuan", "jain_coder"):
        vals = [float(r.get(key, 0.0) or 0.0) for r in rows]
        if not vals:
            out[f"{key}_mean"] = 0.0
            out[f"{key}_std"] = 0.0
            continue
        m = sum(vals) / len(vals)
        var = sum((v - m) ** 2 for v in vals) / (len(vals) - 1) if len(vals) > 1 else 0.0
        out[f"{key}_mean"] = round(m, 4)
        out[f"{key}_std"] = round(var ** 0.5, 4)
    out["success_rate"] = round(sum(1 for r in rows if r.get("success")) / max(1, len(rows)), 4)
    out["n_runs"] = len(rows)
    return out
