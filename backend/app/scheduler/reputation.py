"""EWMA reputation updater (§4.2 Rep(a)).

Rule:
    Rep_new = (1 - alpha) * Rep_old + alpha * q   (alpha=0.2, cold start=0.8)
    q mapping (objective delivery outcome):
      - one-shot pass & critic_score >= 0.85 -> 1.0
      - normal pass                         -> 0.8
      - test failed -> retried              -> 0.4
      - final failure or human takeover     -> 0.2

Persists to MySQL `agent_reputation` (reputation, ewma_score, success_cnt, fail_cnt)
when an async session factory is provided.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppSettings, get_settings
from app.db.crud import upsert_reputation
from app.db.models import AgentReputationRow

logger = logging.getLogger(__name__)

Q_FIRST_PASS_EXCELLENT = 1.0
Q_NORMAL_PASS = 0.8
Q_RETRY_AFTER_FAIL = 0.4
Q_FINAL_FAIL_OR_TAKEOVER = 0.2
CRITIC_EXCELLENT_THRESHOLD = 0.85


@dataclass
class RepState:
    agent_id: str
    role: str
    reputation: float
    ewma_score: float
    success_cnt: int = 0
    fail_cnt: int = 0

    @property
    def success_rate(self) -> float:
        total = self.success_cnt + self.fail_cnt
        return self.success_cnt / total if total else 1.0


class ReputationTracker:
    def __init__(
        self,
        *,
        settings: AppSettings | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        alpha: float | None = None,
        init_rep: float | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.session_factory = session_factory
        self.alpha = alpha if alpha is not None else self.settings.ewma_alpha
        self.init_rep = init_rep if init_rep is not None else self.settings.rep_init
        self._states: dict[str, RepState] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def ensure(self, agent_id: str, role: str = "") -> RepState:
        st = self._states.get(agent_id)
        if st is None:
            st = RepState(
                agent_id=agent_id,
                role=role,
                reputation=self.init_rep,
                ewma_score=self.init_rep,
            )
            self._states[agent_id] = st
        elif role and not st.role:
            st.role = role
        return st

    def get_reputation(self, agent_id: str) -> float:
        st = self._states.get(agent_id)
        return st.reputation if st else self.init_rep

    def get_state(self, agent_id: str, role: str = "") -> RepState:
        return self.ensure(agent_id, role)

    def snapshot(self) -> dict[str, RepState]:
        return dict(self._states)

    async def load_from_db(self) -> int:
        if self.session_factory is None:
            return 0
        async with self.session_factory() as db:
            rows = (await db.execute(select(AgentReputationRow))).scalars().all()
            for r in rows:
                self._states[r.agent_id] = RepState(
                    agent_id=r.agent_id,
                    role=r.role,
                    reputation=r.reputation,
                    ewma_score=r.ewma_score,
                    success_cnt=r.success_cnt,
                    fail_cnt=r.fail_cnt,
                )
        return len(rows)

    def _ewma(self, old: float, q: float) -> float:
        return round((1.0 - self.alpha) * old + self.alpha * q, 6)

    async def update_quality(
        self, agent_id: str, role: str, q: float, *, success_delta: int = 0, fail_delta: int = 0
    ) -> float:
        q = max(0.0, min(1.0, float(q)))
        lock = self._locks.setdefault(agent_id, asyncio.Lock())
        async with lock:
            st = self.ensure(agent_id, role)
            st.reputation = self._ewma(st.reputation, q)
            st.ewma_score = self._ewma(st.ewma_score, q)
            st.success_cnt += success_delta
            st.fail_cnt += fail_delta

            if self.session_factory is not None:
                try:
                    async with self.session_factory() as db:
                        await upsert_reputation(
                            db,
                            agent_id=agent_id,
                            role=st.role,
                            reputation=st.reputation,
                            ewma_score=st.ewma_score,
                            success_cnt=st.success_cnt,
                            fail_cnt=st.fail_cnt,
                        )
                except Exception as exc:
                    logger.warning("Failed to persist reputation for %s: %s", agent_id, exc)
            return st.reputation

    async def record_first_pass(
        self, agent_id: str, role: str, critic_score: float | None = None
    ) -> float:
        q = (
            Q_FIRST_PASS_EXCELLENT
            if (critic_score is not None and critic_score >= CRITIC_EXCELLENT_THRESHOLD)
            else Q_NORMAL_PASS
        )
        return await self.update_quality(agent_id, role, q, success_delta=1)

    async def record_retry(self, agent_id: str, role: str) -> float:
        """Called when a test/quality check failed and node enters business retry."""
        return await self.update_quality(agent_id, role, Q_RETRY_AFTER_FAIL, fail_delta=1)

    async def record_final_fail_or_takeover(self, agent_id: str, role: str) -> float:
        return await self.update_quality(
            agent_id, role, Q_FINAL_FAIL_OR_TAKEOVER, fail_delta=1
        )

    async def record_outcome(
        self,
        agent_id: str,
        role: str,
        *,
        passed: bool,
        critic_score: float | None = None,
        retry_count: int = 0,
        human_takeover: bool = False,
    ) -> float:
        """Convenience entry for node-level outcome mapping (§4.2)."""
        if human_takeover or not passed:
            return await self.record_final_fail_or_takeover(agent_id, role)
        if retry_count > 0:
            # Retried before succeeding: delivered with difficulty -> Q_RETRY_AFTER_FAIL
            return await update_retry_pass(self, agent_id, role)
        return await self.record_first_pass(agent_id, role, critic_score)


async def update_retry_pass(tracker: ReputationTracker, agent_id: str, role: str) -> float:
    return await tracker.update_quality(
        agent_id, role, Q_RETRY_AFTER_FAIL, success_delta=1
    )
