"""Step 5 unit tests: sealed scorer, static AST rules, metrics & batch CLI helpers (no cloud calls)."""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCH_DIR = REPO_ROOT / "benchmarks"
for p in (str(BENCH_DIR), str(REPO_ROOT / "backend")):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.benchmark.catalog import CASES, get_case  # noqa: E402
from app.benchmark.frozen import load_frozen_record, prepare_frozen_dag  # noqa: E402
from app.scheduler.topology import analyze_dag  # noqa: E402
from app.schemas.dag import DagSpec  # noqa: E402

from run_metrics import jain_index, node_intervals_from_events  # noqa: E402
from run_all import (  # noqa: E402
    ABLATION_CASES,
    RunSpec,
    breaker_reason,
    classify_balance_probe,
    build_ordered_suite_specs,
    filter_pending_specs,
    interleave_specs,
    load_completed_rows,
    weights_for_w_load,
)
from scorer import SealedExamRunner, assemble_project_files, compute_static_rules_locally  # noqa: E402


def test_static_rules_clean_and_all_deductions(tmp_path: Path):
    score, ded = compute_static_rules_locally({"solution.py": "def add(a, b):\n    return a + b\n"})
    assert score == 1.0 and ded == []

    # Syntax error -> -0.4
    s, d = compute_static_rules_locally({"solution.py": "def broken(:\n"})
    assert s == pytest.approx(0.6) and d[0]["rule"] == "syntax_error"

    # eval/exec -> -0.2 (per node occurrence)
    s, d = compute_static_rules_locally({"solution.py": "x = eval('1+1')\n"})
    assert s == pytest.approx(0.8) and any(x["rule"] == "eval_exec" for x in d)

    # SQL string concatenation into execute -> -0.2
    s, d = compute_static_rules_locally(
        {"db.py": 'cur.execute("SELECT * FROM t WHERE id=" + str(uid))\n'}
    )
    assert s == pytest.approx(0.8) and d[0]["rule"] == "sql_concat_execute"

    # f-string SQL into execute -> -0.2
    s, d = compute_static_rules_locally(
        {"db.py": 'cur.execute(f"SELECT * FROM t WHERE id={uid}")\n'}
    )
    assert s == pytest.approx(0.8)

    # Hardcoded sk- key -> -0.2
    s, d = compute_static_rules_locally({"cfg.py": 'KEY = "sk-abcdef1234567890"\n'})
    assert s == pytest.approx(0.8) and d[0]["rule"] == "hardcoded_sk_key"

    # Hardcoded password= keyword -> -0.2
    s, d = compute_static_rules_locally({"db.py": 'connect(host="localhost", password="123456")\n'})
    assert s == pytest.approx(0.8) and d[0]["rule"] == "hardcoded_password_kw"

    # Bare except: pass -> -0.1
    s, d = compute_static_rules_locally({"a.py": "try:\n    pass\nexcept:\n    pass\n"})
    assert s == pytest.approx(0.9) and d[0]["rule"] == "bare_except_pass"

    # Score clamped at 0.0 (never negative)
    many = "\n".join(f'k{i} = "sk-abcdef12345{i}"' for i in range(10)) + "\nx = eval('1')\n"
    s, _d = compute_static_rules_locally({"bad.py": many})
    assert s == 0.0

    # Test files & _private scripts ignored; no project python source -> 0.0
    s, _d = compute_static_rules_locally({"test_case.py": "x=eval('1')", "_exam_runner.py": "def ("})
    assert s == 0.0


def test_stage_overrides_agent_tampered_exam_files(tmp_path: Path):
    runner = SealedExamRunner(mode="local", work_root=tmp_path / "work")
    real_test = (BENCH_DIR / "cases" / "S01" / "test_case.py").read_text(encoding="utf-8")
    stage = runner._stage(
        "S01",
        {
            "test_case.py": "assert False  # agent cheat",
            "checks.py": "assert False",
            "_static_rules.py": "assert False",
            "_exam_runner.py": "assert False",
            "solution.py": "def f(): return 1",
            "../escape.py": "x = 1",
        },
        run_key="ut",
    )
    assert (stage / "test_case.py").read_text(encoding="utf-8") == real_test
    assert (stage / "_exam_runner.py").read_text(encoding="utf-8") != "assert False"
    assert (stage / "solution.py").exists()
    assert not (stage.parent / "escape.py").exists()


def test_assemble_project_files_success_filter_and_topology():
    records = [
        {
            "node_id": "n1", "preferred_role": "CoderAgent", "depends_on": [], "status": "SUCCESS",
            "output_json": {"files": {"solution.py": "V1", "test_case.py": "cheat"}},
            "finished_at": "2026-12-24T10:00:01",
        },
        {
            "node_id": "n2", "preferred_role": "CoderAgent", "depends_on": ["n1"], "status": "SUCCESS",
            "output_json": {"files": {"solution.py": "V2"}},
            "finished_at": "2026-12-24T10:00:02",
        },
        {
            "node_id": "n3", "preferred_role": "CoderAgent", "depends_on": ["n2"], "status": "FAILED",
            "output_json": {"files": {"solution.py": "BROKEN"}},
            "finished_at": "2026-12-24T10:00:03",
        },
        {
            "node_id": "n4", "preferred_role": "DocReviewerAgent", "depends_on": ["n2"], "status": "SUCCESS",
            "output_json": {"files": {"README.md": "DocReviewer README. " * 30, "../evil.py": "bad"}},
            "finished_at": "2026-12-24T10:00:04",
        },
        {
            "node_id": "n5", "preferred_role": "TesterAgent", "depends_on": ["n2"], "status": "SUCCESS",
            "output_json": {"files": {"test_app.py": "def test_x(): pass"}},
            "finished_at": "2026-12-24T10:00:05",
        },
    ]
    files = assemble_project_files(records)
    assert files["solution.py"] == "V2"  # deeper SUCCESS coder overrides V1; FAILED n3 excluded
    assert "test_case.py" not in files and "test_app.py" not in files
    assert "../evil.py" not in files
    assert files["README.md"].startswith("DocReviewer README")


def test_node_intervals_from_stream_and_jain():
    entries = [
        ("1710000000000-0", {"data": json.dumps({"event": "node_status_changed", "node_id": "n1", "to_status": "RUNNING", "agent_id": "CoderAgent-1"})}),
        ("1710000002000-0", b'{"event": "node_status_changed", "node_id": "n2", "to_status": "RUNNING", "agent_id": "CoderAgent-2"}'),
        ("1710000005000-0", {"data": json.dumps({"event": "node_status_changed", "node_id": "n1", "to_status": "FAILED"})}),
        ("1710000008000-0", {"data": json.dumps({"event": "node_status_changed", "node_id": "n2", "to_status": "SUCCESS"})}),
        ("1710000009000-0", {"data": json.dumps({"event": "node_status_changed", "node_id": "n1", "to_status": "RUNNING", "agent_id": "CoderAgent-2"})}),
        ("1710000012000-0", {"data": json.dumps({"event": "node_status_changed", "node_id": "n1", "to_status": "SUCCESS"})}),
    ]
    iv = node_intervals_from_events(entries)
    assert len(iv) == 3
    by_node_agent = {(i["node_id"], i["agent_id"], i["start_ts"]): i["duration_sec"] for i in iv}
    assert by_node_agent[("n1", "CoderAgent-1", 1710000000.0)] == 5.0
    assert by_node_agent[("n2", "CoderAgent-2", 1710000002.0)] == 6.0
    assert by_node_agent[("n1", "CoderAgent-2", 1710000009.0)] == 3.0
    assert jain_index([1.0, 1.0]) == pytest.approx(1.0)
    assert jain_index([1.0, 0.0]) == pytest.approx(0.5)
    assert jain_index([0.0, 0.0]) == pytest.approx(1.0)
    assert jain_index([]) == pytest.approx(1.0)


def _node_deps_map(dag: DagSpec) -> dict[str, list[str]]:
    return {n.node_id: list(n.depends_on) for n in dag.nodes}


def _ancestors(nid: str, deps: dict[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    stack = list(deps.get(nid, []))
    while stack:
        cur = stack.pop()
        if cur not in seen and cur in deps:
            seen.add(cur)
            stack.extend(deps[cur])
    return seen


def test_prepare_frozen_dag_invariants_on_synthetic_parallel_codors():
    case = get_case("S01")
    dag = DagSpec.model_validate(
        {
            "root_goal": case["requirement"],
            "nodes": [
                {"node_id": "d", "title": "设计", "goal_description": "设计 solution.py", "preferred_role": "DesignerAgent"},
                {"node_id": "c1", "title": "编码1", "goal_description": "实现 solution.py 第一部分", "preferred_role": "CoderAgent", "depends_on": ["d"]},
                {"node_id": "c2", "title": "编码2", "goal_description": "实现 solution.py 第二部分", "preferred_role": "CoderAgent", "depends_on": ["d"]},
                {"node_id": "t1", "title": "测试", "goal_description": "测试", "preferred_role": "TesterAgent", "depends_on": ["c1"]},
                {"node_id": "c3", "title": "修复", "goal_description": "修复 solution.py", "preferred_role": "CoderAgent", "depends_on": ["t1"]},
            ],
        }
    )
    prepared = prepare_frozen_dag(dag, case)
    analyze_dag(prepared)
    deps = _node_deps_map(prepared)
    # Module entry coders are chained (no parallel writers to solution.py)
    c2_deps = deps["c2"] + list(_ancestors("c2", deps))
    assert "c1" in c2_deps
    # Every Coder is covered by at least one downstream Tester
    for cid in ("c1", "c2", "c3"):
        downstream_testers = [
            n.node_id for n in prepared.nodes
            if n.preferred_role == "TesterAgent" and (cid in deps[n.node_id] or cid in _ancestors(n.node_id, deps))
        ]
        assert downstream_testers, f"{cid} has no downstream tester"
    # Contract injected exactly once on Designer/Coder/Tester
    marker = "【精确接口契约】"
    for n in prepared.nodes:
        if n.preferred_role in ("DesignerAgent", "CoderAgent", "TesterAgent"):
            assert n.extra_constraints.count(marker) == 1
        else:
            assert marker not in (n.extra_constraints or "")
    # Idempotent
    prepared2 = prepare_frozen_dag(prepared.model_copy(deep=True), case)
    assert _node_deps_map(prepared2) == deps


def test_all_30_disk_frozen_dags_valid_and_aligned():
    for c in CASES:
        rec = load_frozen_record(c["id"])
        assert rec is not None, c["id"]
        dag = DagSpec.model_validate(rec["dag"])
        analyze_dag(dag)
        deps = _node_deps_map(dag)
        cs = [n.node_id for n in dag.nodes if n.preferred_role == "CoderAgent"]
        assert cs, c["id"]
        for n in dag.nodes:
            if n.preferred_role in ("DesignerAgent", "CoderAgent", "TesterAgent"):
                assert "【精确接口契约】" in (n.extra_constraints or "")
            if n.preferred_role == "CoderAgent":
                assert any(
                    t.node_id in cs or True for t in []
                ) or any(
                    n.node_id in deps[t.node_id] or n.node_id in _ancestors(t.node_id, deps)
                    for t in dag.nodes if t.preferred_role == "TesterAgent"
                ), f"{c['id']} coder {n.node_id} uncovered"


def test_run_all_resume_interleave_breaker_and_weights(tmp_path: Path):
    specs = build_ordered_suite_specs("all")
    # 360 main + 180 ablation + (4 theta + 5 w_load)*15 sens = 675 total
    assert len(specs) == 360 + 180 + 135
    ordered1 = interleave_specs(specs, shuffle_seed=123)
    ordered2 = interleave_specs(specs, shuffle_seed=123)
    assert [s.key for s in ordered1] == [s.key for s in ordered2]
    assert set(s.key for s in ordered1) == set(s.key for s in specs)

    # w_load scan keeps total weights == 1.0
    for wl in (0.0, 0.15, 0.25, 0.35, 0.5):
        w = weights_for_w_load(wl)
        assert sum(w.values()) == pytest.approx(1.0)
        assert w["w_load"] == pytest.approx(wl)

    # Sensitivity config_tags produce unique DB batch_ids <= 64 chars
    s1 = RunSpec("sens_theta", "Ours", "Ours", "S01", 0, config_tag="theta=0.4")
    s2 = RunSpec("sens_theta", "Ours", "Ours", "S01", 0, config_tag="theta=0.8")
    assert s1.key != s2.key
    assert s1.db_batch_id("b" * 60) != s2.db_batch_id("b" * 60)
    assert len(s1.db_batch_id("b" * 60)) <= 64

    # Resume filter via CSV + journal
    csv_p = tmp_path / "b.csv"
    jr_p = tmp_path / "b.journal.jsonl"
    csv_p.write_text(
        "policy,config_tag,case_id,repeat_idx\nB1,default,S01,0\n",
        encoding="utf-8",
    )
    jr_p.write_text(
        json.dumps({"policy": "B2", "config_tag": "default", "case_id": "S01", "repeat_idx": 0}) + "\n",
        encoding="utf-8",
    )
    done = load_completed_rows(csv_p, jr_p)
    pending = filter_pending_specs(
        [RunSpec("main", "B1", "B1", "S01", 0), RunSpec("main", "B2", "B2", "S01", 0), RunSpec("main", "B3", "B3", "S01", 0)],
        done,
    )
    assert [s.policy for s in pending] == ["B3"]
    assert len(filter_pending_specs(specs[:5], done, resume=False)) == 5

    # Breakers
    assert breaker_reason(119.9, 10, max_cost_yuan=120, max_tokens=1000) is None
    assert breaker_reason(120.0, 10, max_cost_yuan=120, max_tokens=1000) is not None
    assert breaker_reason(0.0, 1000, max_cost_yuan=120, max_tokens=1000) is not None
    assert breaker_reason(0.0, 10**9, max_cost_yuan=None, max_tokens=0) is None
    assert classify_balance_probe(402, '{"code":30001,"message":"Sorry, your account balance is insufficient"}') == "api_balance_402"
    assert classify_balance_probe(200, '{"ok":true}') is None
    assert classify_balance_probe(429, '{"message":"rate limit exceeded"}') is None


def test_ablation_cases_exist():
    for cid in ABLATION_CASES:
        get_case(cid)


def test_plot_results_generate_and_verify_from_csv(tmp_path: Path):
    import plot_results
    from run_all import CSV_COLUMNS

    rows = []
    for level, cid in (("easy", "S01"), ("medium", "M01"), ("hard", "C01")):
        for p in ("B1", "B2", "B3", "Ours"):
            rows.append({
                "batch_id": "ut", "suite": "main", "policy": p, "engine_policy": p, "config_tag": "default",
                "case_id": cid, "case_level": level, "case_kind": "module", "repeat_idx": 0,
                "success": True, "job_success": True, "case_score": 0.9, "pytest_pass_rate": 1.0,
                "acceptance_pass_rate": 1.0, "static_rule_score": 1.0, "first_pass_rate": 0.8,
                "avg_retry": 0.1, "retry_total": 0, "executed_nodes": 4, "total_nodes": 4, "success_nodes": 4,
                "makespan_sec": 40.0 + len(p), "uncached_prompt_tokens": 4000, "cached_tokens": 200,
                "completion_tokens": 1500, "prompt_tokens": 4200, "total_tokens": 5700, "cost_yuan": 0.03,
                "llm_calls": 4, "jain_coder": 0.95, "jain_coder_count": 0.95, "jain_dispatch_all": 0.9,
                "coder1_busy_sec": 10.0, "coder2_busy_sec": 10.5, "task_id": "j", "run_timeout": False,
                "run_error": "", "exam_error": "", "exam_workdir": "", "per_agent_dispatches": "{}",
                "intervals_json": "[]",
            })
    with (tmp_path / "ut_main.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        w.writerows(rows)

    manifest = plot_results.generate_all(results_dir=tmp_path, verify=True)
    assert set(manifest["figures"].keys()) == {"fig1", "fig2", "fig3", "fig4"}
    assert (tmp_path / "fig1_success_rate.png").exists() and (tmp_path / "fig1_success_rate.pdf").exists()
    assert (tmp_path / "table_1_strategies.csv").exists() and (tmp_path / "table_2_cases.tex").exists()
    assert (tmp_path / "table_3_main_results.md").exists()
    report = json.loads((tmp_path / "verify_report.json").read_text(encoding="utf-8"))
    assert report["ok"] and report["checked"] > 0


def test_slot_namespace_isolation(monkeypatch):
    """Parallel benchmark workers must use disjoint Redis slot/heartbeat keys."""
    from app.scheduler import slot_lock

    monkeypatch.delenv("MASCHEDULER_SLOT_NS", raising=False)
    prod_slot = slot_lock.slot_key("CoderAgent-1")
    prod_hb = slot_lock.hb_key("CoderAgent-1")
    assert prod_slot == "agent:slots:CoderAgent-1"
    assert prod_hb == "agent:hb:CoderAgent-1"

    monkeypatch.setenv("MASCHEDULER_SLOT_NS", "w2")
    assert slot_lock.slot_key("CoderAgent-1") == "agent:slots:w2:CoderAgent-1"
    assert slot_lock.hb_key("CoderAgent-1") == "agent:hb:w2:CoderAgent-1"
    assert slot_lock.slot_key("CoderAgent-1") != prod_slot
    assert slot_lock.hb_key("CoderAgent-1") != prod_hb
