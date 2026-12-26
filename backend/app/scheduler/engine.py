"""Async DAG scheduling engine with L0~L3 degradation, HITL & Redis Stream events (§3.3, §4.5, §5).

Key invariants:
- PENDING -> READY iff all direct upstreams are SUCCESS/SKIPPED and not blocked_by_hitl.
- Non-downstream branches keep executing while a node is in WAITING_HUMAN.
- Every attempt acquires a Redis Lua slot token + watchdog tracking and ALWAYS releases in finally.
- L1/L2 business retries increment retry_count and feed error briefs back into prompt.
- L3: auto_hitl=True -> WAITING_HUMAN + snapshot + hitl_required SSE; auto_hitl=False -> FAILED +
  all unexecuted transitive downstream nodes SKIPPED, other branches continue to completion.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field, replace as dc_replace
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from redis.asyncio import Redis

from app.agents.artifacts import ArtifactStore
from app.agents.base_agent import AgentServices, attach_job_id
from app.agents.catalog import default_agent_specs, normalize_role_name
from app.agents.fault import get_fault
from app.agents.roles import build_agent_instance
from app.core.config import AppSettings, get_settings
from app.core.exceptions import (
    CapabilityGapError,
    ConfigurationError,
    ManualAgentUnavailable,
    NoAvailableAgent,
    SandboxUnavailableError,
)
from app.db.crud import create_job, save_execution_log
from app.db.models import Job, TaskNodeRow
from app.db.node_repo import load_nodes, load_upstream_outputs, upsert_node_state
from app.events.bus import EventBus
from app.hitl.service import finalize_suspend
from app.llm.deepseek_client import LLMClient
from app.llm.embedding import EmbeddingClient
from app.sandbox import SandboxRunner
from app.scheduler.allocator import AgentInfo, Allocator, build_agent_pool
from app.scheduler.cache import ResultCache
from app.scheduler.planner import Planner
from app.scheduler.policy import DegradationAction, FailureKind, decide_degradation
from app.scheduler.recovery import rebuild_runtime_from_mysql
from app.scheduler.reputation import ReputationTracker
from app.scheduler.slot_lock import SlotManager, SlotWatchdog
from app.scheduler.topology import (
    aggregate_job_status,
    analyze_dag,
    downstream_closure,
    is_ready,
)
from app.schemas.dag import DagSpec, JobStatus, NodeStatus, TaskNode
from app.schemas.envelope import MessageEnvelope, TokenUsage

logger = logging.getLogger(__name__)

TERMINAL_NODE_STATUSES = (NodeStatus.SUCCESS, NodeStatus.FAILED, NodeStatus.SKIPPED)


@dataclass
class JobRuntime:
    task_id: str
    nodes: dict[str, TaskNode] = field(default_factory=dict)
    wake_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    running_tasks: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    feedback: dict[str, str] = field(default_factory=dict)
    model_overrides: dict[str, str] = field(default_factory=dict)
    thinking_overrides: dict[str, bool] = field(default_factory=dict)
    aux_overrides: dict[str, bool] = field(default_factory=dict)
    exclude_once: dict[str, str] = field(default_factory=dict)
    cancel_requests: dict[str, str] = field(default_factory=dict)
    retry_history: dict[str, list[str]] = field(default_factory=dict)
    allocator: Allocator | None = None
    job_cache: ResultCache | None = None
    auto_hitl: bool = True
    l2_enabled: bool = True
    policy: str = "Ours"
    initialized: bool = False
    last_agg_status: str = ""
    t0_monotonic: float = field(default_factory=time.monotonic)
    fatal_error: str = ""


class SchedulerEngine:
    def __init__(
        self,
        *,
        settings: AppSettings,
        session_factory: async_sessionmaker[AsyncSession],
        redis_client: Redis,
        llm_client: LLMClient,
        embedding_client: EmbeddingClient | None = None,
        sandbox: SandboxRunner | None = None,
        artifacts: ArtifactStore | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.redis = redis_client
        self.llm = llm_client
        self.embedding = embedding_client
        self.sandbox = sandbox or SandboxRunner(settings)
        self.artifacts = artifacts or ArtifactStore(settings)
        self.cache = ResultCache(redis_client, settings=settings)
        self.slot_manager = SlotManager(redis_client, settings=settings)
        self.watchdog = SlotWatchdog(self.slot_manager, interval_sec=30.0)
        self.rep_tracker = ReputationTracker(
            settings=settings, session_factory=session_factory
        )
        self.event_bus = EventBus(redis_client)
        self.runtimes: dict[str, JobRuntime] = {}
        self._pool_template: list[AgentInfo] = build_agent_pool(self.rep_tracker)
        self._hb_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._redis_ok = True
        self._recovered_tokens: dict[str, list[str]] = {}

    async def start(self) -> None:
        """Start watchdog, reputation cache load and instance heartbeat loop."""
        self._stop_event.clear()
        try:
            await self.rep_tracker.load_from_db()
        except Exception as exc:
            logger.warning("Load reputation from DB failed: %s", exc)
        self.watchdog.start()
        # Previous process is gone: leftover slot tokens would otherwise block dispatch until lease expiry.
        for aid, _spec in default_agent_specs():
            try:
                await self.slot_manager.clear(aid)
            except Exception as exc:
                logger.warning("Clear stale slots for %s failed: %s", aid, exc)
        self._hb_task = asyncio.create_task(self._heartbeat_loop(), name="agent-heartbeats")

    async def stop(self) -> None:
        self._stop_event.set()
        for rt in self.runtimes.values():
            for t in rt.running_tasks.values():
                t.cancel()
            if rt.task is not None and not rt.task.done():
                rt.task.cancel()
        await asyncio.gather(
            *[rt.task for rt in self.runtimes.values() if rt.task is not None],
            return_exceptions=True,
        )
        await self.watchdog.stop()
        if self._hb_task is not None:
            self._hb_task.cancel()
            try:
                await self._hb_task
            except (asyncio.CancelledError, Exception):
                pass
            self._hb_task = None

    async def _heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.redis.ping()
                if not self._redis_ok:
                    await self._rebuild_slots_after_redis_reconnect()
                    self._redis_ok = True
            except Exception as exc:
                self._redis_ok = False
                logger.warning("Redis heartbeat ping failed: %s", exc)
            for aid, _spec in default_agent_specs():
                try:
                    await self.slot_manager.heartbeat(aid, ttl_sec=15)
                except Exception as exc:
                    logger.warning("Agent heartbeat failed for %s: %s", aid, exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=8.0)
            except asyncio.TimeoutError:
                pass

    async def _rebuild_slots_after_redis_reconnect(self) -> None:
        logger.warning("Redis reconnected; rebuilding slot tokens from MySQL RUNNING rows")
        summary = await rebuild_runtime_from_mysql(
            self.session_factory, self.redis, slot_manager=self.slot_manager
        )
        self._recovered_tokens = {}
        for aid, count in (summary.get("rebuilt_used_slots") or {}).items():
            tokens = [f"recovered_{aid}_{i}" for i in range(int(count))]
            self._recovered_tokens[aid] = tokens
            for tok in tokens:
                self.watchdog.track(aid, tok, lease_sec=self.settings.slot_lease_sec)

    async def resume_incomplete_jobs(self) -> int:
        """Wake RUNNING / WAITING_HUMAN jobs after process restart."""
        async with self.session_factory() as db:
            rows = (
                (
                    await db.execute(
                        select(Job).where(Job.status.in_(["RUNNING", "WAITING_HUMAN"]))
                    )
                )
                .scalars()
                .all()
            )
            ids = [j.id for j in rows]
        for job_id in ids:
            self.wake_up(job_id)
        if ids:
            logger.info("Resumed %d incomplete jobs after startup: %s", len(ids), ids)
        return len(ids)

    def has_live_node_task(self, task_id: str, node_id: str) -> bool:
        rt = self.runtimes.get(task_id)
        if rt is None:
            return False
        task = rt.running_tasks.get(node_id)
        return task is not None and not task.done()

    # ------------------------------------------------------------------
    # Runtime registration & wake-up hooks used by API / HITL service
    # ------------------------------------------------------------------
    def _get_runtime(self, task_id: str) -> JobRuntime:
        rt = self.runtimes.get(task_id)
        if rt is None:
            rt = JobRuntime(task_id=task_id)
            self.runtimes[task_id] = rt
        return rt

    def wake_up(self, task_id: str) -> None:
        """Wake or start the scheduling coroutine for a task (idempotent)."""
        rt = self._get_runtime(task_id)
        if rt.task is None or rt.task.done():
            rt.wake_event.clear()
            rt.task = asyncio.create_task(self._run_job_loop(task_id), name=f"job-{task_id}")
        rt.wake_event.set()

    def request_cooperative_cancel(self, task_id: str, node_id: str, reason: str) -> None:
        rt = self._get_runtime(task_id)
        rt.cancel_requests[node_id] = reason
        rt.wake_event.set()

    def apply_external_node_updates(
        self,
        task_id: str,
        updated_nodes: dict[str, TaskNode],
        *,
        reset_force_rerun: bool = False,
        desc_ids: list[str] | None = None,
    ) -> None:
        rt = self.runtimes.get(task_id)
        if rt is None:
            return
        for nid, n in updated_nodes.items():
            rt.nodes[nid] = n.model_copy(deep=True)
        if desc_ids is not None or reset_force_rerun:
            for nid in desc_ids or []:
                rt.model_overrides.pop(nid, None)
                rt.thinking_overrides.pop(nid, None)
                rt.aux_overrides.pop(nid, None)
        # For the explicitly resumed node, clear old model/feedback overrides so resume is clean
        for nid, n in updated_nodes.items():
            if n.status == NodeStatus.READY and n.retry_count == 0 and not n.hitl_reason:
                rt.model_overrides.pop(nid, None)
                rt.thinking_overrides.pop(nid, None)
                rt.aux_overrides.pop(nid, None)
                rt.feedback.pop(nid, None)
                rt.cancel_requests.pop(nid, None)

    async def load_job_config(self, task_id: str) -> tuple[Job | None, dict[str, Any]]:
        async with self.session_factory() as db:
            job = await db.get(Job, task_id)
            cfg = (job.config_snapshot or {}) if job is not None else {}
            return job, cfg

    # ------------------------------------------------------------------
    # Main per-job scheduling loop
    # ------------------------------------------------------------------
    async def _ensure_initialized(self, task_id: str, rt: JobRuntime, job: Job, cfg: dict[str, Any]) -> None:
        if rt.initialized and rt.nodes:
            return
        async with self.session_factory() as db:
            existing = await load_nodes(db, task_id)
            if not existing:
                dag: DagSpec | None = None
                if cfg.get("preset_dag"):
                    dag = DagSpec.model_validate(cfg["preset_dag"])
                elif cfg.get("preset_dag_id"):
                    from app.scheduler.presets import get_preset_dag

                    dag = get_preset_dag(str(cfg["preset_dag_id"]))
                elif cfg.get("frozen_dag"):
                    dag = DagSpec.model_validate(cfg["frozen_dag"])

                if dag is None:
                    planner = Planner(self.llm, settings=self.settings)
                    pres = await planner.decompose(job.requirement, job_id=task_id)
                    dag = pres.dag
                topo = analyze_dag(dag)
                depth_map = topo.depth
                now = datetime.now().astimezone().replace(tzinfo=None)
                job_row = await db.get(Job, task_id)
                if job_row is not None:
                    job_row.started_at = job_row.started_at or now
                    job_row.status = JobStatus.RUNNING.value
                for n in dag.nodes:
                    if cfg.get("max_retries_override") is not None:
                        n.max_retries = int(cfg["max_retries_override"])
                    n.status = NodeStatus.PENDING
                    n.context_version = max(1, n.context_version)
                    await upsert_node_state(db, task_id, n, commit=False)
                await db.commit()

                edges = [{"source": src, "target": dst} for src, dst in topo.edges]
                await self.event_bus.publish(
                    task_id,
                    "dag_initialized",
                    {
                        "nodes": [
                            {**n.model_dump(mode="json"), "depth": depth_map.get(n.node_id, 0)}
                            for n in dag.nodes
                        ],
                        "edges": edges,
                        "depths": depth_map,
                    },
                )
                existing = {n.node_id: n for n in dag.nodes}
                async with self.session_factory() as db2:
                    existing = await load_nodes(db2, task_id)
            else:
                # Resume or restart from DB: RUNNING nodes whose coroutines are not running here
                # are recovered back to READY so they can be re-dispatched safely.
                for nid, n in existing.items():
                    if n.status == NodeStatus.RUNNING:
                        n.status = NodeStatus.READY
                        await upsert_node_state(db, task_id, n, commit=False)
                await db.commit()

            rows_res = await db.execute(
                select(TaskNodeRow).where(TaskNodeRow.job_id == task_id)
            )
            for r in rows_res.scalars().all():
                snap = r.snapshot_json or {}
                if isinstance(snap, dict):
                    if snap.get("retry_history") and r.node_id not in rt.retry_history:
                        rt.retry_history[r.node_id] = list(snap["retry_history"])
                    if snap.get("last_feedback") and r.node_id not in rt.feedback:
                        rt.feedback[r.node_id] = str(snap["last_feedback"])

        rt.nodes = existing
        rt.policy = job.policy or "Ours"
        rt.auto_hitl = bool(cfg.get("auto_hitl", self.settings.auto_hitl))
        rt.l2_enabled = bool(cfg.get("l2_enabled", True))
        cache_enabled = bool(cfg.get("cache_enabled", self.settings.cache_enabled))
        rt.job_cache = ResultCache(self.redis, settings=self.settings, enabled=cache_enabled)
        rt.allocator = Allocator(
            settings=self.settings,
            embedding_client=self.embedding if rt.policy == "Ours" else None,
            slot_manager=self.slot_manager,
            reputation_tracker=self.rep_tracker,
            weights_override=cfg.get("weights_override"),
            theta_cap=cfg.get("theta_cap_override"),
        )
        rt.initialized = True
        if rt.t0_monotonic == 0:
            rt.t0_monotonic = time.monotonic()

    async def _run_job_loop(self, task_id: str) -> None:
        rt = self._get_runtime(task_id)
        try:
            job, cfg = await self.load_job_config(task_id)
            if job is None:
                logger.error("Job %s not found", task_id)
                return
            await self._ensure_initialized(task_id, rt, job, cfg)

            max_parallel = int(cfg.get("max_concurrency", 8))
            while True:
                # Reap completed node tasks
                for nid, t in list(rt.running_tasks.items()):
                    if t.done():
                        rt.running_tasks.pop(nid, None)
                        if not t.cancelled():
                            exc = t.exception()
                            if exc is not None:
                                logger.error("Node task %s/%s exception: %s", task_id, nid, exc)

                # Reconcile external DB changes (e.g. suspend executed in another process) periodically
                await self._promote_ready_nodes(task_id, rt)

                # Update aggregate Job status
                await self._refresh_job_status(task_id, rt)

                # Dispatch READY nodes that are not already running
                active_count = len(rt.running_tasks)
                if active_count < max_parallel and not rt.fatal_error:
                    candidates = [
                        n
                        for n in sorted(rt.nodes.values(), key=lambda x: x.node_id)
                        if n.status == NodeStatus.READY
                        and n.node_id not in rt.running_tasks
                        and not n.blocked_by_hitl
                        and self._deps_satisfied(n, rt.nodes)
                    ]
                    for node in candidates:
                        if active_count >= max_parallel:
                            break
                        dispatched = await self._try_dispatch(task_id, rt, node)
                        if dispatched:
                            active_count += 1

                if rt.fatal_error and not rt.running_tasks:
                    await self._finalize_job_failed(task_id, rt, rt.fatal_error)
                    return

                # Check terminal condition
                statuses = [n.status for n in rt.nodes.values()]
                if statuses and all(s in TERMINAL_NODE_STATUSES for s in statuses) and not rt.running_tasks:
                    await self._finalize_job(task_id, rt, statuses)
                    return

                # Wait for events (resume, node completion, slot release) with short poll timeout
                rt.wake_event.clear()
                try:
                    await asyncio.wait_for(rt.wake_event.wait(), timeout=0.25)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            raise
        except (Exception, SystemExit) as exc:
            logger.exception("Unhandled error in job loop %s: %s", task_id, exc)
            async with self.session_factory() as db:
                job_row = await db.get(Job, task_id)
                if job_row is not None:
                    job_row.status = JobStatus.FAILED.value
                    job_row.finished_at = datetime.now().astimezone().replace(tzinfo=None)
                    await db.commit()
            await self.event_bus.publish(
                task_id,
                "task_finished",
                {"status": JobStatus.FAILED.value, "error": str(exc)[:500]},
            )

    @staticmethod
    def _deps_satisfied(node: TaskNode, nodes: dict[str, TaskNode]) -> bool:
        return all(
            nodes.get(d) is not None
            and nodes[d].status in (NodeStatus.SUCCESS, NodeStatus.SKIPPED)
            for d in node.depends_on
        )

    async def _promote_ready_nodes(self, task_id: str, rt: JobRuntime) -> None:
        status_by_id = {nid: n.status for nid, n in rt.nodes.items()}
        changed: list[tuple[TaskNode, NodeStatus]] = []
        for node in sorted(rt.nodes.values(), key=lambda x: x.node_id):
            if node.status in (NodeStatus.PENDING, NodeStatus.READY):
                # Recompute hitl block flag from transitive state: if any ancestor is WAITING_HUMAN
                anc_hitl = any(
                    rt.nodes[anc].status == NodeStatus.WAITING_HUMAN
                    for anc in self._ancestors(node, rt.nodes)
                )
                want_block = anc_hitl
                if node.blocked_by_hitl != want_block and node.status != NodeStatus.WAITING_HUMAN:
                    node.blocked_by_hitl = want_block
                    async with self.session_factory() as db:
                        await upsert_node_state(db, task_id, node)
                    await self.event_bus.publish(
                        task_id,
                        "node_status_changed",
                        {
                            "node_id": node.node_id,
                            "from_status": node.status.value,
                            "to_status": node.status.value,
                            "blocked_by_hitl": node.blocked_by_hitl,
                            "agent_id": node.assigned_agent_id,
                            "retry_count": node.retry_count,
                        },
                    )
                if not node.blocked_by_hitl and is_ready(node, status_by_id) and node.status == NodeStatus.PENDING:
                    node.status = NodeStatus.READY
                    status_by_id[node.node_id] = NodeStatus.READY
                    async with self.session_factory() as db:
                        await upsert_node_state(db, task_id, node)
                    changed.append((node, NodeStatus.PENDING))

        for node, prev in changed:
            await self.event_bus.publish(
                task_id,
                "node_status_changed",
                {
                    "node_id": node.node_id,
                    "from_status": prev.value,
                    "to_status": NodeStatus.READY.value,
                    "agent_id": node.assigned_agent_id,
                    "retry_count": node.retry_count,
                    "blocked_by_hitl": node.blocked_by_hitl,
                },
            )

    @staticmethod
    def _ancestors(node: TaskNode, nodes: dict[str, TaskNode]) -> set[str]:
        seen: set[str] = set()
        stack = list(node.depends_on)
        while stack:
            cur = stack.pop()
            if cur not in seen and cur in nodes:
                seen.add(cur)
                stack.extend(nodes[cur].depends_on)
        return seen

    async def _refresh_job_status(self, task_id: str, rt: JobRuntime) -> None:
        statuses = [n.status for n in rt.nodes.values()]
        has_active = any(s in (NodeStatus.RUNNING, NodeStatus.READY, NodeStatus.PENDING) for s in statuses)
        has_hitl = any(s == NodeStatus.WAITING_HUMAN for s in statuses)
        if all(s in TERMINAL_NODE_STATUSES for s in statuses):
            target = aggregate_job_status(statuses).value
        elif has_hitl and not any(s in (NodeStatus.RUNNING, NodeStatus.READY) for s in statuses):
            # Either purely waiting on human, or other branches only have PENDING blocked nodes
            runnable_left = any(
                n.status in (NodeStatus.PENDING, NodeStatus.READY) and not n.blocked_by_hitl
                for n in rt.nodes.values()
            )
            target = JobStatus.WAITING_HUMAN.value if not runnable_left else JobStatus.RUNNING.value
        else:
            target = JobStatus.RUNNING.value

        if target != rt.last_agg_status:
            rt.last_agg_status = target
            async with self.session_factory() as db:
                job = await db.get(Job, task_id)
                if job is not None:
                    job.status = target
                    await db.commit()

    async def _try_dispatch(self, task_id: str, rt: JobRuntime, node: TaskNode) -> bool:
        assert rt.allocator is not None
        pool = [dc_replace(a) for a in self._pool_template]
        allow_aux = rt.aux_overrides.get(node.node_id, False)
        exclude: set[str] = set()
        if node.node_id in rt.exclude_once:
            exclude.add(rt.exclude_once.pop(node.node_id))

        decision = None
        excl_order = [exclude, set()] if exclude else [set()]
        for excl in excl_order:
            try:
                decision = await rt.allocator.pick_agent(
                    node,
                    pool,
                    policy=rt.policy,
                    allow_aux_fallback=allow_aux,
                    exclude_agent_ids=excl or None,
                )
                break
            except CapabilityGapError as exc:
                await self._handle_failure(
                    task_id, rt, node.node_id,
                    FailureKind.CAPABILITY_GAP, str(exc), prev_agent=None,
                )
                return False
            except (ManualAgentUnavailable, NoAvailableAgent) as exc:
                if excl != excl_order[-1]:
                    continue  # L1 prefer other instance failed -> fallback to same instance
                logger.debug("No slot/agent available for %s: %s", node.node_id, exc)
                return False

        if decision is None:
            return False
        agent = decision.agent
        token = await self.slot_manager.acquire(
            agent.agent_id, max_slots=agent.max_slots
        )
        if token is None:
            return False  # slot race lost; try again next tick

        prev_status = node.status.value
        node.status = NodeStatus.RUNNING
        node.assigned_agent_id = agent.agent_id
        attach_job_id(node, task_id)
        async with self.session_factory() as db:
            await upsert_node_state(db, task_id, node)

        self.watchdog.track(agent.agent_id, token, lease_sec=self.settings.slot_lease_sec)

        # Persist REQ envelope to execution_logs (zero extra LLM tokens)
        env = MessageEnvelope(
            trace_id=f"trace_{task_id}",
            task_id=task_id,
            node_id=node.node_id,
            from_agent="SchedulerEngine",
            to_agent=agent.agent_id,
            msg_type="REQ",
            payload={
                "title": node.title,
                "goal_description": node.goal_description,
                "extra_constraints": node.extra_constraints,
                "attempt_no": node.retry_count + 1,
                "reason": decision.reason,
            },
            token_usage=TokenUsage(),
        )
        async with self.session_factory() as db:
            await save_execution_log(
                db,
                job_id=task_id,
                node_id=node.node_id,
                attempt_no=node.retry_count + 1,
                agent_id=agent.agent_id,
                action="DISPATCH_REQ",
                prompt_text=node.goal_description[:2000],
                response_text="",
                usage=TokenUsage(),
                cost_yuan=0.0,
                envelope=env.model_dump(),
            )

        await self.event_bus.publish(
            task_id,
            "node_status_changed",
            {
                "node_id": node.node_id,
                "from_status": prev_status,
                "to_status": NodeStatus.RUNNING.value,
                "agent_id": agent.agent_id,
                "retry_count": node.retry_count,
                "policy": rt.policy,
                "score_reason": decision.reason,
            },
        )
        await self._publish_agent_metrics_throttled(task_id, rt)

        t = asyncio.create_task(
            self._run_node_once(task_id, node.node_id, agent, token),
            name=f"node-{task_id}-{node.node_id}",
        )
        rt.running_tasks[node.node_id] = t
        return True

    async def _run_node_once(
        self, task_id: str, node_id: str, agent: AgentInfo, token: str
    ) -> None:
        rt = self.runtimes[task_id]
        node = rt.nodes[node_id]
        try:
            impl = build_agent_instance(agent.agent_id, agent.role)
            services = AgentServices(
                llm=self.llm,
                artifacts=self.artifacts,
                cache=rt.job_cache or self.cache,
                sandbox=self.sandbox,
                session_factory=self.session_factory,
                redis=self.redis,
                settings=self.settings,
            )
            async with self.session_factory() as db:
                upstream_outputs = await load_upstream_outputs(db, task_id, node)

            fault_mode = await get_fault(self.redis, task_id, node_id)
            snap = node.model_copy(deep=True)
            attach_job_id(snap, task_id)
            res = await asyncio.wait_for(
                impl.execute(
                    snap,
                    upstream_outputs,
                    services,
                    model_tier=rt.model_overrides.get(node_id) or node.model_tier,
                    thinking_enabled=rt.thinking_overrides.get(node_id, False),
                    feedback=rt.feedback.get(node_id, ""),
                    fault_mode=fault_mode,
                ),
                timeout=float(node.timeout_sec + 30),
            )

            cur = rt.nodes.get(node_id)
            if cur is None:
                return
            # Cooperative cancellation check (manual suspend on RUNNING node)
            if node_id in rt.cancel_requests or cur.status == NodeStatus.WAITING_HUMAN:
                reason = rt.cancel_requests.pop(node_id, None) or cur.hitl_reason or "人工主动挂起"
                cur.assigned_agent_id = cur.assigned_agent_id or agent.agent_id
                await self.rep_tracker.record_final_fail_or_takeover(agent.agent_id, agent.role)
                await finalize_suspend(
                    task_id=task_id,
                    node_id=node_id,
                    reason=f"人工主动挂起（协作式取消生效）：{reason}",
                    session_factory=self.session_factory,
                    redis=self.redis,
                    event_bus=self.event_bus,
                    engine=self,
                    trigger="manual_running",
                )
                return

            cur.assigned_agent_id = agent.agent_id
            if res.passed:
                cur.status = NodeStatus.SUCCESS
                cur.critic_score = res.critic_score
                cur.output_ref = res.artifact_dir
                async with self.session_factory() as db:
                    row_res = await db.execute(
                        select(TaskNodeRow).where(
                            TaskNodeRow.job_id == task_id, TaskNodeRow.node_id == node_id
                        )
                    )
                    row = row_res.scalar_one()
                    row.snapshot_json = {
                        **(row.snapshot_json or {}),
                        "last_feedback": "",
                        "retry_history": rt.retry_history.get(node_id, [])[-3:],
                    }
                    await upsert_node_state(db, task_id, cur, output_json=res.output_payload(), snapshot_json=row.snapshot_json, commit=False)
                    await db.commit()

                await self.rep_tracker.record_outcome(
                    agent.agent_id,
                    agent.role,
                    passed=True,
                    critic_score=res.critic_score,
                    retry_count=node.retry_count,
                )
                rt.feedback.pop(node_id, None)
                rt.model_overrides.pop(node_id, None)
                rt.thinking_overrides.pop(node_id, None)
                rt.aux_overrides.pop(node_id, None)
                await self.event_bus.publish(
                    task_id,
                    "node_status_changed",
                    {
                        "node_id": node_id,
                        "from_status": NodeStatus.RUNNING.value,
                        "to_status": NodeStatus.SUCCESS.value,
                        "agent_id": agent.agent_id,
                        "retry_count": cur.retry_count,
                        "critic_score": cur.critic_score,
                        "output_ref": cur.output_ref,
                    },
                )
            else:
                await self._handle_failure(
                    task_id,
                    rt,
                    node_id,
                    res.failure_kind or FailureKind.UNKNOWN.value,
                    res.error_brief or res.summary,
                    prev_agent=agent.agent_id,
                    role=agent.role,
                    verdict=res.verdict,
                )
        except asyncio.TimeoutError:
            await self._handle_failure(
                task_id, rt, node_id, FailureKind.EXEC_TIMEOUT,
                f"节点整体执行超时（>{node.timeout_sec}s）", prev_agent=agent.agent_id, role=agent.role,
            )
        except asyncio.CancelledError:
            raise
        except (ConfigurationError, SandboxUnavailableError) as exc:
            logger.error("Fatal node error %s/%s: %s", task_id, node_id, exc)
            rt.fatal_error = str(exc)[:500]
            cur = rt.nodes.get(node_id)
            if cur is not None and cur.status == NodeStatus.RUNNING:
                cur.status = NodeStatus.FAILED
                async with self.session_factory() as db:
                    await upsert_node_state(db, task_id, cur)
        except (Exception, SystemExit) as exc:
            logger.exception("Unexpected error executing node %s/%s: %s", task_id, node_id, exc)
            await self._handle_failure(
                task_id, rt, node_id, FailureKind.UNKNOWN,
                f"{type(exc).__name__}: {str(exc)[:1000]}", prev_agent=agent.agent_id, role=agent.role,
            )
        finally:
            try:
                await self.watchdog.release_and_untrack(agent.agent_id, token)
            except Exception as rel_exc:
                logger.warning("Release slot failed for %s/%s: %s", task_id, node_id, rel_exc)
            recovered = self._recovered_tokens.get(agent.agent_id) or []
            if recovered:
                tok = recovered.pop()
                try:
                    await self.watchdog.release_and_untrack(agent.agent_id, tok)
                except Exception as rel_exc:
                    logger.warning("Release recovered slot failed: %s", rel_exc)
            await self._publish_agent_metrics_throttled(task_id, rt)
            rt.wake_event.set()

    async def _publish_agent_metrics_throttled(self, task_id: str, rt: JobRuntime) -> None:
        now = time.monotonic()
        last = getattr(self, "_last_metrics_pub", 0.0)
        if now - last < 0.5:
            return
        self._last_metrics_pub = now
        try:
            used_map = await self.slot_manager.used_slots_many([a.agent_id for a in self._pool_template])
            current_running = {
                n.assigned_agent_id: n.node_id
                for n in rt.nodes.values()
                if n.status == NodeStatus.RUNNING and n.assigned_agent_id
            }
            arr = []
            for a in self._pool_template:
                st = self.rep_tracker.get_state(a.agent_id, a.role)
                arr.append({
                    "agent_id": a.agent_id,
                    "role": a.role,
                    "max_slots": a.max_slots,
                    "used_slots": used_map.get(a.agent_id, 0),
                    "reputation": round(st.reputation, 4),
                    "success_rate": round(st.success_rate, 4),
                    "success_cnt": st.success_cnt,
                    "fail_cnt": st.fail_cnt,
                    "current_node_id": current_running.get(a.agent_id),
                })
            await self.event_bus.publish(task_id, "agent_metrics", {"agents": arr})
        except Exception as exc:
            logger.debug("agent_metrics publish skipped: %s", exc)

    async def _handle_failure(
        self,
        task_id: str,
        rt: JobRuntime,
        node_id: str,
        failure_kind: str | FailureKind,
        error_brief: str,
        *,
        prev_agent: str | None,
        role: str | None = None,
        verdict: dict[str, Any] | None = None,
    ) -> None:
        node = rt.nodes.get(node_id)
        if node is None or node.status not in (NodeStatus.RUNNING, NodeStatus.READY):
            return

        fk = FailureKind(failure_kind) if isinstance(failure_kind, str) else failure_kind
        plan = decide_degradation(
            node,
            failure_kind=fk,
            auto_hitl=rt.auto_hitl,
            l2_enabled=rt.l2_enabled,
            max_retries=node.max_retries,
        )

        short_brief = error_brief[:300]
        role_name = role or (node.preferred_role or "CoderAgent")
        role_name = normalize_role_name(role_name) or "CoderAgent"

        if plan.action in (
            DegradationAction.L1_RETRY_INPLACE,
            DegradationAction.L1_RETRY_OTHER_INSTANCE,
            DegradationAction.L2_CROSS_ROLE_AUX,
            DegradationAction.L2_UPGRADE_MODEL,
        ):
            prev_status = node.status.value
            node.retry_count = plan.next_retry_count
            node.model_tier = plan.model_tier  # type: ignore[assignment]
            node.status = NodeStatus.READY
            node.assigned_agent_id = None

            rt.feedback[node_id] = f"{error_brief[:2000]}\n（降级策略：{plan.reason}）"
            rt.model_overrides[node_id] = plan.model_tier
            rt.thinking_overrides[node_id] = plan.use_thinking
            rt.aux_overrides[node_id] = plan.allow_aux_fallback
            if plan.prefer_other_instance and prev_agent:
                rt.exclude_once[node_id] = prev_agent

            hist = rt.retry_history.setdefault(node_id, [])
            hist.append(f"第{node.retry_count}次重试前失败: {short_brief}")
            rt.retry_history[node_id] = hist[-3:]

            if prev_agent:
                await self.rep_tracker.record_retry(prev_agent, role_name)

            async with self.session_factory() as db:
                row_res = await db.execute(
                    select(TaskNodeRow).where(
                        TaskNodeRow.job_id == task_id, TaskNodeRow.node_id == node_id
                    )
                )
                row = row_res.scalar_one()
                snap = {**(row.snapshot_json or {}), "retry_history": hist[-3:], "last_feedback": rt.feedback[node_id][:1500]}
                await upsert_node_state(db, task_id, node, snapshot_json=snap, commit=False)
                await db.commit()

            await self.event_bus.publish(
                task_id,
                "node_status_changed",
                {
                    "node_id": node_id,
                    "from_status": prev_status,
                    "to_status": NodeStatus.READY.value,
                    "agent_id": prev_agent,
                    "retry_count": node.retry_count,
                },
            )
            await self.event_bus.publish(
                task_id,
                "node_retry",
                {
                    "node_id": node_id,
                    "attempt_no": node.retry_count,
                    "error_brief": short_brief,
                    "level": plan.action.value,
                    "reason": plan.reason,
                    "model_tier": plan.model_tier,
                },
            )
        elif plan.action == DegradationAction.L3_HITL_WAIT:
            if prev_agent:
                await self.rep_tracker.record_final_fail_or_takeover(prev_agent, role_name)
            reason = f"{plan.reason}；最近失败：{short_brief}"
            # Node currently RUNNING: temporarily mark READY so finalize_suspend CAS-like logic transitions cleanly
            node.status = NodeStatus.READY
            async with self.session_factory() as db:
                await upsert_node_state(db, task_id, node)
            await finalize_suspend(
                task_id=task_id,
                node_id=node_id,
                reason=reason,
                session_factory=self.session_factory,
                redis=self.redis,
                event_bus=self.event_bus,
                engine=self,
                trigger="auto",
            )
        else:  # FAIL_AND_SKIP (auto_hitl=False batch mode)
            prev_status = node.status.value
            node.status = NodeStatus.FAILED
            if prev_agent:
                await self.rep_tracker.record_final_fail_or_takeover(prev_agent, role_name)
            desc_ids = sorted(downstream_closure(list(rt.nodes.values()), node_id))
            skipped_ids: list[str] = []
            async with self.session_factory() as db:
                await upsert_node_state(db, task_id, node, commit=False)
                # Mark ALL unexecuted transitive downstream nodes SKIPPED (§4.5)
                for did in desc_ids:
                    dn = rt.nodes[did]
                    if dn.status in (NodeStatus.PENDING, NodeStatus.READY):
                        dn.status = NodeStatus.SKIPPED
                        dn.blocked_by_hitl = False
                        dn.hitl_reason = f"上游 {node_id} 失败跳过（auto_hitl=false）"
                        await upsert_node_state(db, task_id, dn, commit=False)
                        skipped_ids.append(did)
                await db.commit()

            for nid2, st in [(node_id, NodeStatus.FAILED), *[(s, NodeStatus.SKIPPED) for s in skipped_ids]]:
                await self.event_bus.publish(
                    task_id,
                    "node_status_changed",
                    {
                        "node_id": nid2,
                        "from_status": prev_status if nid2 == node_id else "PENDING",
                        "to_status": st.value,
                        "agent_id": prev_agent if nid2 == node_id else None,
                        "retry_count": node.retry_count,
                        "reason": "auto_hitl=false FAIL_AND_SKIP",
                    },
                )
        rt.wake_event.set()

    async def _finalize_job_failed(self, task_id: str, rt: JobRuntime, error: str) -> None:
        async with self.session_factory() as db:
            job = await db.get(Job, task_id)
            if job is not None:
                job.status = JobStatus.FAILED.value
                job.finished_at = datetime.now().astimezone().replace(tzinfo=None)
                await db.commit()
        rt.last_agg_status = JobStatus.FAILED.value
        await self.event_bus.publish(
            task_id,
            "task_finished",
            {"status": JobStatus.FAILED.value, "error": error[:500]},
        )

    async def _finalize_job(self, task_id: str, rt: JobRuntime, statuses: list[NodeStatus]) -> None:
        final_status = aggregate_job_status(statuses)
        async with self.session_factory() as db:
            job = await db.get(Job, task_id)
            if job is None:
                return
            job.status = final_status.value
            job.finished_at = datetime.now().astimezone().replace(tzinfo=None)
            total_tokens = job.total_tokens or 0
            cost_yuan = job.cost_yuan or 0.0
            await db.commit()

        makespan = round(time.monotonic() - rt.t0_monotonic, 3) if rt.t0_monotonic else 0.0
        rt.last_agg_status = final_status.value
        await self.event_bus.publish(
            task_id,
            "task_finished",
            {
                "status": final_status.value,
                "makespan_sec": makespan,
                "total_tokens": total_tokens,
                "cost_yuan": round(cost_yuan, 6),
            },
        )
