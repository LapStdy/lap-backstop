"""Supervisor 的租约看护：到期处置、丢失送恢复与周期续租。

Supervisor 只保留 tick 的推进顺序与调度决策；租约过期后的运行去向、
恢复预算的判定与续租节律归本模块（docs/09）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from contracts import Clock, Logger, RunState
from core.jobs.errors import RunNotFoundError
from core.jobs.run_service import JobRunService
from core.jobs.state_machine import can_transition, is_terminal
from core.recovery.policy import RecoveryPolicy
from core.resources.service import LeaseService
from core.worker.run_progress import RunProgressRegistry
from storage.defaults import default
from storage.repositories.job_runs import JobRunRecord
from storage.repositories.job_templates import JobTemplateRepository
from storage.repositories.leases import LeaseRow

_RENEW_INTERVAL = timedelta(seconds=int(default("leases", "renew_interval_seconds")))
_LEASE_RECOVER_DELAY = timedelta(seconds=int(default("leases", "recover_delay_seconds")))
# 续租证据阈值与 TTL 同源：证据停更超过一个 TTL 即视为推进者失联（docs/09）。
_PROGRESS_GRACE = timedelta(seconds=int(default("leases", "default_ttl_seconds")))
_HOLDING_LEASE_STATES = frozenset(
    {
        RunState.PREPARING,
        RunState.WAITING,
        RunState.EXECUTING,
        RunState.VERIFYING,
        # docs/09：租约持有到 cleanup 完成；cleaning 期间同样续租，
        # 不让长 cleanup 因 TTL 过期被回收后把运行标成 failed。
        RunState.CLEANING,
    }
)
# 迁移表不许这两个状态直接落 failed：租约过期收口与执行线程收口同款，先过 cleaning。
_FAILED_VIA_CLEANING_STATES = frozenset({RunState.EXECUTING, RunState.VERIFYING})


@dataclass(frozen=True, slots=True)
class LeaseSupervisionDeps:
    """租约看护的协作对象：运行状态机、租约服务、模板仓储与推进证据登记。"""

    runs: JobRunService
    leases: LeaseService
    templates: JobTemplateRepository
    progress: RunProgressRegistry | None = None


class LeaseSupervision:
    """tick 上的租约看护：过期按恢复预算处置，持有中的活动运行周期续租。"""

    def __init__(
        self,
        deps: LeaseSupervisionDeps,
        clock: Clock,
        *,
        log: Logger,
    ) -> None:
        self._runs = deps.runs
        self._leases = deps.leases
        self._templates = deps.templates
        self._progress = deps.progress if deps.progress is not None else RunProgressRegistry()
        self._clock = clock
        self._log = log
        self._last_renew_at: datetime | None = None

    def expire(self, now: datetime) -> None:
        """回收已到期的租约，受影响的运行按恢复预算送 recovering 或标 failed。"""
        for lease in self._leases.expire(now):
            self._lease_lost(lease)

    def renew(self, now: datetime) -> None:
        """每 60 秒给仍持有租约的活动运行续租，前提是推进证据在阈值内（docs/09）。

        waiting 的运行没有执行线程、等计划时点或预热期持租，不判证据照旧续租；
        其余持有态的运行证据停更超过一个 TTL、或本进程从未登记过，就跳过续租
        并记一条日志，让租约走既有 TTL 过期回收把运行送回 recovering。
        """
        if self._last_renew_at is not None and now - self._last_renew_at < _RENEW_INTERVAL:
            return
        self._last_renew_at = now
        # 同一运行可能持多条租约：每个 run_id 无论续成、跳过还是续空都只处置一次。
        settled: set[str] = set()
        for lease in self._leases.active():
            if lease.run_id in settled:
                continue
            run = self._runs.get(lease.run_id)
            if run is None or run.state not in _HOLDING_LEASE_STATES:
                continue
            if not self._progress_is_fresh(run, now):
                self._log_renew_skipped(run, now)
                settled.add(lease.run_id)
                continue
            if not self._leases.renew(lease.run_id):
                # 租约已被并发回收：续租落空，证据一并清掉，不留悬空条目。
                self._progress.forget(lease.run_id)
                settled.add(lease.run_id)
                continue
            settled.add(lease.run_id)

    def _progress_is_fresh(self, run: JobRunRecord, now: datetime) -> bool:
        """运行是否值得续租：waiting 不判证据；其余持有态要证据在阈值内。"""
        if run.state is RunState.WAITING:
            return True
        touched = self._progress.last_touch(run.id)
        if touched is None:
            return False
        return now - touched <= _PROGRESS_GRACE

    def _log_renew_skipped(self, run: JobRunRecord, now: datetime) -> None:
        """跳过续租的留痕：载荷键固定为 run_id 与证据年龄，无证据记 None。"""
        touched = self._progress.last_touch(run.id)
        self._log.warn(
            {
                "event": "supervisor.lease_renew_skipped",
                "run_id": run.id,
                "evidence_age_s": (
                    None if touched is None else round((now - touched).total_seconds(), 3)
                ),
            }
        )

    def _lease_lost(self, lease: LeaseRow) -> None:
        """租约过期：按恢复预算把运行送回 recovering，预算耗尽记 failed。

        租约在而运行行缺失属库损坏，回收动作在 expire 里已完成，这里无运行可处置。
        """
        try:
            run = self._runs.get(lease.run_id)
        except RunNotFoundError:
            return
        if is_terminal(run.state):
            return
        if not can_transition(run.state, RunState.RECOVERING):
            if can_transition(run.state, RunState.FAILED):
                self._transition_failed(run)
            return
        decision = self._policy_for(run).decide(
            error_code="E_RESOURCE_LEASE_LOST",
            attempt=run.attempt,
        )
        if decision.exhausted:
            self._transition_failed(run)
            return
        retry_at = self._clock.utc_now() + _LEASE_RECOVER_DELAY
        self._runs.mark_recovering(
            run.id,
            next_attempt=decision.next_attempt,
            retry_at=retry_at,
            error_code="E_RESOURCE_LEASE_LOST",
        )

    def _transition_failed(self, run: JobRunRecord) -> None:
        """把租约过期的运行按预算耗尽落 failed：executing/verifying 先过 cleaning。

        迁移表不许这两个状态直接迁 failed（docs/02）；租约已由 expire 释放，
        中间的 cleaning 不再有租约可续，只是收口的机械步。
        """
        if run.state in _FAILED_VIA_CLEANING_STATES:
            self._runs.transition(run.id, RunState.CLEANING, reason="lease_expired")
        self._runs.transition(
            run.id,
            RunState.FAILED,
            reason="lease_expired",
            error_code="E_RESOURCE_LEASE_LOST",
        )

    def _policy_for(self, run: JobRunRecord) -> RecoveryPolicy:
        template = self._templates.get(run.template_id)
        if template is None:
            return RecoveryPolicy()
        try:
            return RecoveryPolicy.from_mapping(template.recovery_policy)
        except ValueError:
            return RecoveryPolicy()


__all__ = ["LeaseSupervision", "LeaseSupervisionDeps"]
