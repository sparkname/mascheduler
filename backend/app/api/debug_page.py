"""Minimal built-in HTML debug console for Step 3 E2E verification (§Step3 line 497).

Served at GET /debug (no extra frontend build needed).
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter()

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>MAS Scheduler - Step3 联调测试台</title>
<style>
  body { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; margin: 20px; background:#f7f8fa; color:#1f2329; }
  h1 { font-size: 20px; margin-bottom: 8px; }
  .bar { display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin: 10px 0; }
  input, select, textarea, button { font-size: 13px; padding: 6px 10px; border:1px solid #d0d7de; border-radius:6px; }
  textarea { width: 100%; min-height: 80px; box-sizing: border-box; }
  button { background:#1677ff; color:white; border:none; cursor:pointer; }
  button.secondary { background:#59636e; }
  button.warn { background:#d48806; }
  .grid { display:grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap:10px; margin:12px 0; }
  .node { background:white; border:2px solid #d0d7de; border-radius:8px; padding:10px; }
  .node.SUCCESS { border-color:#52c41a; }
  .node.RUNNING { border-color:#1677ff; background:#e6f4ff; }
  .node.WAITING_HUMAN { border-color:#fadb14; background:#fffbe6; animation: blink 1.2s infinite; }
  .node.READY { border-color:#91caff; }
  .node.FAILED, .node.SKIPPED { border-color:#ff4d4f; background:#fff1f0; }
  .node small { color:#666; display:block; margin-top:4px; }
  @keyframes blink { 0%,100%{opacity:1} 50%{opacity:.55} }
  #hitl { background:#fffbe6; border:1px solid #fadb14; padding:14px; border-radius:8px; margin:12px 0; display:none; }
  #log { background:#111827; color:#d1fae5; font-family:monospace; font-size:12px; padding:10px; border-radius:8px; height:260px; overflow:auto; white-space:pre-wrap; }
  .meta { color:#555; font-size:13px; }
</style>
</head>
<body>
<h1>多智能体调度系统 · Step 3 HITL 闭环联调台</h1>
<div class="meta" id="meta">尚未选择任务。点击「创建 7 节点预设并注入 B 故障」可一键跑通 DoD 演示流程。</div>
<div class="bar">
  <input id="req" size="48" value="实现一个 Python 限流器并配套测试与说明文档" />
  <select id="policy"><option>Ours</option><option>B1</option><option>B2</option><option>B3</option></select>
  <button onclick="createCustom()">创建自定义任务</button>
  <button onclick="createPresetAndInject()" style="background:#722ed1">创建 7 节点预设并注入 B 故障</button>
  <input id="taskIdInput" placeholder="输入已有 task_id" size="20" />
  <button class="secondary" onclick="attachTask(document.getElementById('taskIdInput').value)">接入任务</button>
</div>
<div id="nodes" class="grid"></div>

<div id="hitl">
  <h3 style="margin-top:0">HITL 人工介入 · 挂起节点 <span id="hNode"></span></h3>
  <div class="meta" id="hReason"></div>
  <div class="meta" id="hDown" style="margin:6px 0;color:#ad6800"></div>
  <label>修改 goal_description：</label>
  <textarea id="hGoal"></textarea>
  <div class="bar">
    <label>指定接手 Agent：</label>
    <select id="hAgent">
      <option value="">Auto（按加权算法自动选择）</option>
      <option>CoderAgent-1</option>
      <option value="CoderAgent-2" selected>CoderAgent-2</option>
      <option>TesterAgent-1</option>
      <option>DesignerAgent-1</option>
    </select>
    <label><input type="checkbox" id="hForce" style="width:auto" /> force_rerun_downstream</label>
    <button onclick="doResume()">恢复执行（resume）</button>
    <button class="warn" onclick="doResume()">双击测试（第二次应返回 409）</button>
  </div>
</div>

<div class="bar" id="injectBar" style="display:none">
  <span>故障注入：</span>
  <input id="faultNode" value="B" size="6" />
  <button class="warn" onclick="injectFault()">对指定节点注入 always_fail_tests</button>
</div>
<h3>实时事件流（EventSource + Last-Event-ID）</h3>
<div id="log"></div>

<script>
let taskId = null, es = null;
function logLine(s) {
  const el = document.getElementById('log');
  el.textContent += s + "\n";
  el.scrollTop = el.scrollHeight;
}
async function createCustom() {
  const r = await fetch('/api/tasks', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({requirement: document.getElementById('req').value, policy: document.getElementById('policy').value})});
  const d = await r.json();
  attachTask(d.task_id);
}
async function createPresetAndInject() {
  const r = await fetch('/api/tasks', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({requirement: 'HITL 七节点演示', policy: 'Ours', preset_dag_id: 'hitl_7node', auto_start: false})});
  const d = await r.json();
  await fetch(`/api/tasks/${d.task_id}/inject_fault`, {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({node_id: 'B', mode: 'always_fail_tests'})});
  attachTask(d.task_id);
  await fetch(`/api/tasks/${d.task_id}/start`, {method:'POST'});
}
function attachTask(id) {
  if (!id) return;
  taskId = id;
  document.getElementById('taskIdInput').value = id;
  document.getElementById('injectBar').style.display = 'flex';
  if (es) es.close();
  es = new EventSource(`/api/tasks/${taskId}/events`);
  ['dag_initialized','node_status_changed','node_retry','hitl_required','hitl_resolved','agent_metrics','task_finished'].forEach(ev => {
    es.addEventListener(ev, (e) => {
      const d = JSON.parse(e.data);
      if (ev !== 'agent_metrics') logLine(`[${ev}] ${JSON.stringify(d).slice(0, 260)}`);
      if (ev === 'hitl_required') showHitl(d);
      refreshSnapshot();
    });
  });
  refreshSnapshot();
}
async function refreshSnapshot() {
  if (!taskId) return;
  const r = await fetch(`/api/tasks/${taskId}`);
  if (!r.ok) return;
  const d = await r.json();
  document.getElementById('meta').textContent =
    `任务 ${d.task_id}｜状态 ${d.status}｜策略 ${d.policy}｜Tokens ${d.total_tokens}｜费用 ¥${(d.cost_yuan||0).toFixed(4)}｜耗时 ${d.makespan_sec}s`;
  const wrap = document.getElementById('nodes');
  wrap.innerHTML = '';
  for (const n of d.nodes) {
    const div = document.createElement('div');
    div.className = `node ${n.status}`;
    const title = document.createElement('b');
    title.textContent = `${n.node_id} · ${n.title}`;
    const st = document.createElement('small');
    st.textContent = `状态：${n.status}${n.blocked_by_hitl ? '（被上游挂起阻塞）' : ''}`;
    const ag = document.createElement('small');
    ag.textContent = `Agent：${n.assigned_agent_id || '-'}｜重试：${n.retry_count}｜执行次数：${n.run_count}`;
    div.appendChild(title);
    div.appendChild(st);
    div.appendChild(ag);
    wrap.appendChild(div);
  }
}
function showHitl(d) {
  document.getElementById('hitl').style.display = 'block';
  document.getElementById('hNode').textContent = d.node_id;
  document.getElementById('hReason').textContent = `原因：${d.reason}`;
  document.getElementById('hGoal').value = d.current_prompt;
  document.getElementById('hDown').textContent = `影响范围：恢复后仅重跑当前节点及下游（${d.affected_downstream.join(', ')}）；已完成上游直接复用`;
}
async function doResume() {
  const body = {
    node_id: document.getElementById('hNode').textContent,
    goal_description: document.getElementById('hGoal').value,
    manual_agent_id: document.getElementById('hAgent').value || null,
    force_rerun_downstream: document.getElementById('hForce').checked
  };
  const r = await fetch(`/api/tasks/${taskId}/resume`, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  const d = await r.json();
  logLine(`resume HTTP ${r.status}: ${JSON.stringify(d)}`);
  if (r.status === 200) document.getElementById('hitl').style.display = 'none';
}
async function injectFault() {
  const nid = document.getElementById('faultNode').value;
  const r = await fetch(`/api/tasks/${taskId}/inject_fault`, {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({node_id: nid, mode: 'always_fail_tests'})});
  logLine(`inject_fault ${nid}: HTTP ${r.status}`);
}
</script>
</body>
</html>
"""


@router.get("/debug", response_class=HTMLResponse)
async def debug_page() -> HTMLResponse:
    return HTMLResponse(HTML_PAGE)
