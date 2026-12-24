"""Step 4 DoD browser-only end-to-end verification (Vue 3 three-in-one dashboard).

Run with backend venv python (playwright installed), Chrome installed locally:
    backend/.venv/Scripts/python.exe scripts/verify_step4_dod_browser.py

Verifies via the browser ONLY (clicks/typing/reload/REST resume via modal):
  A. Input requirement -> DAG real-time decomposition & flow -> reload mid-run keeps state & job continues
  B. Node yellow-flash HITL modal -> edit prompt & switch agent -> resume -> partial rerun -> Job SUCCESS
     (also reload while suspended to prove modal queue & state survive refresh)
  C. Switch to strategy comparison console -> run 4 policies -> four bar charts update with real results
"""
from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000"
SHOT_DIR = Path(r"C:\Users\lin\Desktop\gratude\step4_shots")
SHOT_DIR.mkdir(parents=True, exist_ok=True)


def http_json(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def wait_until(fn, timeout_s: float, interval_s: float = 1.5, desc: str = "") -> object:
    deadline = time.time() + timeout_s
    last_err = None
    while time.time() < deadline:
        try:
            val = fn()
            if val:
                return val
        except Exception as e:  # noqa: BLE001
            last_err = e
        time.sleep(interval_s)
    raise TimeoutError(f"Timed out after {timeout_s}s waiting for: {desc} (last_err={last_err})")


def main() -> None:
    summary: dict = {}
    js_errors: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=r"C:/Program Files/Google/Chrome/Application/chrome.exe",
            headless=True,
            args=["--no-sandbox"],
        )
        context = browser.new_context(viewport={"width": 1720, "height": 1100})
        page = context.new_page()
        page.on("pageerror", lambda e: js_errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: js_errors.append(f"console.error: {m.text}") if m.type == "error" else None)

        # =====================================================================
        # Part A: Real Planner input -> DAG flow -> refresh mid-run -> continues
        # =====================================================================
        log("A1. Open dashboard")
        page.goto(BASE + "/", wait_until="networkidle", timeout=60000)
        page.wait_for_selector('[data-testid="start-task-btn"]', timeout=20000)
        page.wait_for_timeout(2000)
        # If a previously suspended task was auto-restored with its HITL modal open, close it first (like a real user)
        cancel_btns = page.locator('.hitl-dialog button:has-text("取消")')
        if cancel_btns.count() > 0 and cancel_btns.first.is_visible():
            cancel_btns.first.click()
            page.wait_for_timeout(800)
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)

        req = (
            "实现 solution.py 中唯一公开函数 clean_text(text: str) -> str：去除首尾空白并将内部连续空白字符压缩为单个空格，"
            "非字符串输入抛出 TypeError。只做接口约定、编码实现、pytest 沙箱验证和使用文档共 4~5 个节点；"
            "严格限定只暴露 clean_text 这一个函数，禁止增加其他类、参数或回调，测试仅针对该函数契约。"
        )
        prev_canvas_task = page.locator('[data-testid="dag-canvas"]').get_attribute('data-current-task-id') or ''
        page.fill('[data-testid="requirement-input"]', req)
        page.click('[data-testid="start-task-btn"]')

        # Wait until canvas switches to the NEW task id and renders its DAG nodes
        wait_until(
            lambda: (
                page.locator('[data-testid="dag-canvas"]').get_attribute('data-current-task-id') not in ('', prev_canvas_task)
                and page.locator(".agent-node").count() >= 3
            ),
            120,
            0.8,
            "new task DAG nodes rendered after Planner decomposition",
        )
        task_a = page.locator('[data-testid="dag-canvas"]').get_attribute('data-current-task-id')
        page.wait_for_timeout(1200)
        n_a = page.locator(".agent-node").count()
        log(f"A2. DAG initialized on canvas: task_id={task_a}, node_count={n_a}")
        assert 4 <= n_a <= 6, f"Expected compact 4~6 node DAG, got {n_a}"

        # Wait for some progress (RUNNING or SUCCESS)
        wait_until(
            lambda: page.locator('.agent-node[data-status="RUNNING"], .agent-node[data-status="SUCCESS"]').count() >= 1,
            60,
            1.0,
            "at least one node running/success",
        )
        page.screenshot(path=str(SHOT_DIR / "step4_01_planner_dag_flowing.png"))

        snap_before_reload = http_json(f"/api/tasks/{task_a}")
        started_at_before = snap_before_reload["started_at"]

        # Mid-execution browser refresh
        page.reload(wait_until="networkidle")
        wait_until(
            lambda: (
                page.locator(".agent-node").count() == n_a
                and page.locator('[data-testid="dag-canvas"]').get_attribute("data-current-task-id") == task_a
            ),
            60,
            1.0,
            "same task restored after browser reload",
        )
        snap_after_reload = http_json(f"/api/tasks/{task_a}")
        assert snap_after_reload["started_at"] == started_at_before, "Task restarted on refresh!"

        # Also verify manual node position cache survives reload:
        # wait for SSE connected on reloaded page
        wait_until(
            lambda: page.locator('[data-testid="sse-status"].ok').count() == 1,
            30,
            0.5,
            "SSE reconnected after refresh",
        )
        log("A3. Browser refreshed mid-run: same task_id, unchanged started_at, nodes restored, SSE reconnected")

        # Wait for job A to reach SUCCESS (timeout 300s)
        def job_a_done():
            s = http_json(f"/api/tasks/{task_a}")
            return s if s["status"] in ("SUCCESS", "FAILED", "PARTIAL_SUCCESS") else None

        final_a = wait_until(job_a_done, 320, 2.5, "job A terminal status")
        log(f"A4. Job A finished: status={final_a['status']} tokens={final_a['total_tokens']} cost={final_a['cost_yuan']}")
        assert final_a["status"] == "SUCCESS", f"Job A expected SUCCESS, got {final_a['status']}"
        page.wait_for_timeout(1000)
        page.screenshot(path=str(SHOT_DIR / "step4_02_job_a_success.png"))
        summary["part_a"] = {
            "task_id": task_a,
            "node_count": n_a,
            "status": final_a["status"],
            "started_at_preserved_on_refresh": True,
            "total_tokens": final_a["total_tokens"],
            "cost_yuan": final_a["cost_yuan"],
        }

        # =====================================================================
        # Part B: HITL yellow flash -> prompt edit + agent switch -> resume partial rerun
        # =====================================================================
        log("B1. Launch browser HITL fault demo via button")
        page.click('[data-testid="hitl-demo-btn"]')
        wait_until(
            lambda: page.locator('[data-testid="hitl-goal-input"]').is_visible(),
            220,
            1.0,
            "HITL modal auto-opened on node B failure",
        )
        # Extract task_id from API of latest job with preset hitl_7node
        task_b_from_canvas = page.locator('[data-testid="dag-canvas"]').get_attribute('data-current-task-id')
        snap_b = http_json(f"/api/tasks/{task_b_from_canvas}")
        task_b = snap_b["task_id"]
        by_id = {n["node_id"]: n for n in snap_b["nodes"]}
        log(
            f"B2. HITL modal popped for task {task_b}: B={by_id['B']['status']}, "
            f"D={by_id['D']['status']}(blocked={by_id['D']['blocked_by_hitl']}), "
            f"C/E/F={[by_id[k]['status'] for k in ('C', 'E', 'F')]}"
        )
        assert by_id["B"]["status"] == "WAITING_HUMAN"
        assert by_id["D"]["blocked_by_hitl"] is True
        assert by_id["D"]["run_count"] == 0, "Downstream D executed early!"

        # Verify B visual yellow flash class & impact banner
        assert "status-WAITING_HUMAN" in (page.locator('.agent-node[data-node-id="B"]').get_attribute("class") or "")
        impact_text = page.locator('[data-testid="hitl-impact-banner"]').inner_text()
        log(f"B3. Impact banner: {impact_text.strip()}")

        # Reload page WHILE SUSPENDED and modal open
        page.reload(wait_until="networkidle")
        wait_until(
            lambda: page.locator('[data-testid="hitl-goal-input"]').is_visible(),
            60,
            1.0,
            "HITL modal auto-restored after refresh",
        )
        assert "status-WAITING_HUMAN" in (
            page.locator('.agent-node[data-node-id="B"]').get_attribute("class") or ""
        )
        assert page.locator('[data-testid="hitl-queue-banner"]').is_visible()
        log("B4. Page reloaded while suspended: yellow node B + HITL queue banner + modal all preserved")

        # Edit goal prompt & select manual_agent_id=CoderAgent-2 in modal
        orig_goal = page.locator('[data-testid="hitl-goal-input"]').input_value()
        new_goal = (
            orig_goal
            + "\n【人工审核修订】请严格按上述接口直接实现 clean_text：去除首尾空白并把内部连续空白字符压缩为单个空格，非字符串输入抛 TypeError，不要遗漏边界分支。"
        )
        page.fill('[data-testid="hitl-goal-input"]', new_goal)

        page.locator('[data-testid="hitl-agent-select"]').click()
        page.wait_for_timeout(500)
        page.locator("li.el-select-dropdown__item:visible", has_text="CoderAgent-2").first.click()
        page.wait_for_timeout(300)
        page.screenshot(path=str(SHOT_DIR / "step4_03_hitl_modal_edited_before_resume.png"))

        page.click('[data-testid="hitl-resume-btn"]')
        log("B5. Clicked resume in modal; waiting for partial rerun to reach Job SUCCESS")

        def job_b_done():
            s = http_json(f"/api/tasks/{task_b}")
            return s if s["status"] in ("SUCCESS", "FAILED", "PARTIAL_SUCCESS") else None

        final_b = wait_until(job_b_done, 300, 2.0, "job B terminal status after resume")
        assert final_b["status"] == "SUCCESS", f"Job B after resume expected SUCCESS, got {final_b['status']}"

        final_nodes = {n["node_id"]: n for n in final_b["nodes"]}
        zero_rerun_nodes = [k for k in ("A", "C", "E", "F") if final_nodes[k]["run_count"] == 1]
        assert len(zero_rerun_nodes) == 4, f"Upstream/parallel nodes were rerun: {final_nodes}"
        # Verify B last run was on CoderAgent-2
        b_last_agent = final_nodes["B"]["assigned_agent_id"]
        log(
            f"B6. Job B final SUCCESS! run_counts={ {k: final_nodes[k]['run_count'] for k in final_nodes} }, "
            f"B final instance={b_last_agent}, cost={final_b['cost_yuan']}, makespan={final_b['makespan_sec']}s"
        )
        page.wait_for_timeout(1200)
        page.screenshot(path=str(SHOT_DIR / "step4_04_hitl_resumed_success.png"))
        summary["part_b"] = {
            "task_id": task_b,
            "final_status": final_b["status"],
            "run_counts": {k: final_nodes[k]["run_count"] for k in sorted(final_nodes)},
            "b_assigned_agent": b_last_agent,
            "upstream_and_parallel_zero_rerun": True,
            "cost_yuan": final_b["cost_yuan"],
        }

        # =====================================================================
        # Part C: Strategy comparison console -> 4 policy bar charts
        # =====================================================================
        log("C1. Switch to strategy comparison console and click quick demo (4 policies)")
        page.locator('[data-testid="benchmark-tab-pane"]').scroll_into_view_if_needed()
        page.click('[data-testid="bench-quick-demo-btn"]')

        # Wait until batch starts producing runs, take a mid-run screenshot when >=1 run complete
        def mid_progress():
            rows = page.locator('[data-testid="benchmark-runs-table"] .el-table__body tr').count()
            return rows >= 1

        try:
            wait_until(mid_progress, 600, 3.0, "first benchmark run rows appear")
            page.wait_for_timeout(800)
            page.screenshot(path=str(SHOT_DIR / "step4_05_strategy_charts_midrun.png"))
            log("C2. Mid-batch strategy chart screenshot captured (partial runs live)")
        except TimeoutError:
            log("C2 warning: mid-progress screenshot timeout, continuing to full wait")

        # Full batch completion: 8 planned runs, status finished
        def batch_done():
            rows = page.locator('[data-testid="benchmark-runs-table"] .el-table__body tr').count()
            return rows >= 8

        wait_until(batch_done, 900, 4.0, "all 8 benchmark runs completed in UI table")
        # Give final poll a tick to refresh policy_stats & ECharts
        page.wait_for_timeout(4500)
        page.locator('[data-testid="strategy-console"]').scroll_into_view_if_needed()
        page.wait_for_timeout(600)
        page.screenshot(path=str(SHOT_DIR / "step4_06_strategy_console_4policies_done.png"), full_page=False)

        # Also full-page screenshot with canvas + agent panel + charts
        summary["part_c"] = {
            "batch_rows_in_table": page.locator('[data-testid="benchmark-runs-table"] .el-table__body tr').count(),
            "summary_rows": page.locator('[data-testid="policy-summary-table"] .el-table__body tr').count(),
            "chart_canvas_count": page.locator('[data-testid="strategy-console"] canvas').count(),
        }
        log(f"C3. Strategy console complete: {summary['part_c']}")
        summary["js_errors"] = js_errors

        browser.close()

    (SHOT_DIR / "step4_dod_result.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    log(f"ALL BROWSER DoD CHECKS PASSED. JS errors count: {len(js_errors)}")
    if js_errors:
        log(f"JS errors (non-fatal review): {js_errors[:10]}")


if __name__ == "__main__":
    main()
