"""Supervisor 的执行线程兜底收口：异常记账、运行终态落盘与资源归还。

执行线程在收尾/恢复路径自身抛异常（写库 busy、磁盘满、约束冲突）时，运行会停在
executing：fail_overdue 的逾期状态不含它、租约续租名单持有它、派发只认排队与等待，
三重兜底全部落空。本模块让线程在自己的异常路径里就地收口，全部动作尽力而为，
不向线程顶层冒泡（docs/09 崩溃恢复）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from contracts import (
    Clock,
    EnvironmentRef,
    EnvironmentState,
    ErrorCode,
    EventType,
    Logger,
    RunContext,
    RunState,
)
from core.environments.service import EnvironmentCall, EnvironmentService
from core.jobs.errors import RunNotFoundError
from core.jobs.run_service import JobRunService
from core.plugins.registry import PluginRegistry
from core.resources.service import LeaseService
from core.worker.executor import CancelFlag
from storage.repositories.environments import EnvironmentRow
from storage.repositories.events import EventLog
from storage.repositories.job_runs import JobRunRecord
from storage.repositories.job_templates import JobTemplateRepository

# 收口写进 run.state.changed 的 reason；与兜底记账事件同名，事件流里可直接对账。
_SETTLE_REASON = "executor_failed"


@dataclass(frozen=True, slots=True)
class ExecutorSettlementDeps:
    """兜底收口的协作对象：注册表、时钟、数据根与日志出口。

    仓储不进 deps：收口全部写在线程自己的连接上（docs/12-工程-宪法与规约.md 并发），按传入连接现建。
    """

    clock: Clock
    registry: PluginRegistry
    data_root: Path
    log: Logger


class ExecutorFailureSettlement:
    """执行线程异常的兜底收口：记账，并把仍执行中的运行按 E_INTERNAL 落失败。"""

    def __init__(self, deps: ExecutorSettlementDeps) -> None:
        self._clock = deps.clock
        self._registry = deps.registry
        self._data_root = deps.data_root
        self._log = deps.log

    def settle(
        self,
        connection: sqlite3.Connection,
        run_id: str,
        error: Exception,
    ) -> None:
        """执行线程异常的就地收口：先记账，再把仍在执行中的运行落失败。

        只迁移仍在 EXECUTING 的运行：已终态或已被恢复路径改走的不做迁移，只记日志，
        重复触发不重复收口。收口的每一步都尽力而为：失败只记日志，不向线程顶层
        冒泡，也不让核心退出（docs/09 崩溃恢复）。
        """
        self._record_failure(connection, run_id, error)
        run = self._read_run(connection, run_id)
        if run is None:
            return
        if run.state is not RunState.EXECUTING:
            self._log.info(
                {
                    "event": "supervisor.executor_settle_skipped",
                    "run_id": run_id,
                    "state": run.state.value,
                }
            )
            return
        self._cleanup_environment(connection, run)
        self._release_leases(connection, run_id)
        self._fail_run(connection, run_id)

    def _record_failure(
        self,
        connection: sqlite3.Connection,
        run_id: str,
        error: Exception,
    ) -> None:
        """兜底记账：日志与全局事件都写在线程自己的连接上（docs/12-工程-宪法与规约.md 并发）。"""
        payload = {"run_id": run_id, "error": str(error), "error_type": type(error).__name__}
        self._log.error({"event": "supervisor.executor_failed", **payload})
        try:
            EventLog(connection).append_global(
                EventType.CORE_EVENT,
                {"event": "supervisor.executor_failed", "payload": payload},
                at=self._clock.utc_now(),
            )
        except sqlite3.Error as db_error:
            self._log.error(
                {
                    "event": "supervisor.executor_event_failed",
                    "run_id": run_id,
                    "error": str(db_error),
                }
            )

    def _read_run(self, connection: sqlite3.Connection, run_id: str) -> JobRunRecord | None:
        """读运行行供收口判定；运行缺失或读库失败按无运行处置，只留日志。"""
        try:
            return JobRunService(connection, self._clock).get(run_id)
        except (RunNotFoundError, sqlite3.Error) as error:
            self._log.error(
                {
                    "event": "supervisor.executor_settle_read_failed",
                    "run_id": run_id,
                    "error": str(error),
                }
            )
            return None

    def _cleanup_environment(self, connection: sqlite3.Connection, run: JobRunRecord) -> None:
        """尽力清理执行中的环境：busy 环境按无运行归属的调用件清理（docs/09 保温同款）。

        清理失败只记 WARN：环境残留由启动探测与下一次 prepare 重判，不阻断收口。
        """
        try:
            template = JobTemplateRepository(connection).get(run.template_id)
            if template is None:
                return
            environments = EnvironmentService(connection, self._clock)
            row = environments.get(template.environment_id)
            if row.state is not EnvironmentState.BUSY:
                return
            call = EnvironmentCall(
                environment_id=row.id,
                provider=self._registry.environment(template.plugin_id),
                ref=EnvironmentRef(id=row.id, provider_id=template.plugin_id),
                ctx=self._standalone_context(connection, row),
            )
            result = environments.cleanup(call, keep_warm=False, warm_minutes=0)
        except Exception as error:
            self._log.warn(
                {
                    "event": "supervisor.executor_cleanup_failed",
                    "run_id": run.id,
                    "error": str(error),
                }
            )
            return
        if not result.ok:
            self._log.warn(
                {
                    "event": "supervisor.executor_cleanup_failed",
                    "run_id": run.id,
                    "error_code": result.error_code or "",
                    "detail": result.detail,
                }
            )

    def _standalone_context(
        self,
        connection: sqlite3.Connection,
        row: EnvironmentRow,
    ) -> RunContext:
        """无运行归属清理给插件的最小上下文；不接受证据（docs/09）。

        emit 走传入连接：deps 里的 emit_global 绑定 tick 线程的连接，执行线程不能
        跨线程共用（docs/12-工程-宪法与规约.md 并发）。
        """
        purpose = f"executor_cleanup:{row.id}"
        now = self._clock.utc_now()
        return RunContext(
            # 无运行归属的清理没有 Advisor 决策点：advisor 恒缺席（docs/05 RunContext）。
            run_id=purpose,
            attempt=0,
            template_id="",
            plugin_id=row.provider_id,
            environment_id=row.id,
            config={},
            work_dir=self._data_root / "work" / purpose,
            evidence_dir=self._data_root / "evidence" / purpose,
            deadline_at=now,
            cancel=CancelFlag(),
            clock=self._clock,
            secrets={},
            log=self._log,
            emit=self._emit_on(connection),
            record_evidence=_reject_evidence,
        )

    def _emit_on(
        self,
        connection: sqlite3.Connection,
    ) -> Callable[[str, Mapping[str, Any]], None]:
        """线程连接上的全局事件出口，供插件上下文的 emit 使用。"""

        def emit(event: str, payload: Mapping[str, Any]) -> None:
            EventLog(connection).append_global(
                EventType.CORE_EVENT,
                {"event": event, "payload": dict(payload)},
                at=self._clock.utc_now(),
            )

        return emit

    def _release_leases(self, connection: sqlite3.Connection, run_id: str) -> None:
        """释放该运行的资源租约；失败只记 WARN，残留租约由启动扫描回收（docs/09 租约）。"""
        try:
            LeaseService(connection, self._clock).release(run_id, reason=_SETTLE_REASON)
        except Exception as error:
            self._log.warn(
                {
                    "event": "supervisor.executor_lease_release_failed",
                    "run_id": run_id,
                    "error": str(error),
                }
            )

    def _fail_run(self, connection: sqlite3.Connection, run_id: str) -> None:
        """把执行中的运行经 cleaning 落失败（E_INTERNAL）；迁移失败只记日志。

        落到终态自带 run.finished；并发改写或库故障时迁移未生效，运行留给启动扫描。
        """
        try:
            runs = JobRunService(connection, self._clock)
            if runs.get(run_id).state is RunState.EXECUTING:
                runs.transition(run_id, RunState.CLEANING, reason=_SETTLE_REASON)
            runs.transition(
                run_id,
                RunState.FAILED,
                reason=_SETTLE_REASON,
                error_code=ErrorCode.INTERNAL.value,
            )
        except Exception as error:
            self._log.error(
                {
                    "event": "supervisor.executor_settle_failed",
                    "run_id": run_id,
                    "error": str(error),
                }
            )


def _reject_evidence(kind: str, path: Path, summary: str) -> str:
    """拒绝证据写入：无运行归属的清理没有可挂靠的运行与证据目录。"""
    raise ValueError("无运行归属的内核动作不接收证据")


__all__ = ["ExecutorFailureSettlement", "ExecutorSettlementDeps"]
