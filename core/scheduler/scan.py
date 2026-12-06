"""调度扫描：把持久化的 next_run_at 变成 JobRun。

每个调度一次 tick 只推进自己的 next_run_at；创建运行与推进发生在同一事务里，
崩溃时要么两件事都落盘，要么都不落盘，重启后按补跑策略重算。
补跑暂停（启动校时写入的 settings 标记，docs/07-行为-宿主与运维.md）期间跳过错过的发生点。
单条调度行无法还原成调度语义时只跳过该行，按边沿报告一次（docs/09）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from contracts import Clock, Logger, RunState
from core.hostops.timesync import catch_up_paused
from core.jobs.run_service import DiskFullError, JobRunService
from core.logging import NullLogger
from core.scheduler.occurrences import (
    CatchUp,
    Occurrence,
    ScheduleKind,
    ScheduleSpec,
    next_occurrence,
    plan_missed,
    scheduled_idempotency_key,
)
from storage.db.transaction import transaction
from storage.repositories.job_runs import JobRunRecord, NewRun
from storage.repositories.schedules import ScheduleRepository, ScheduleRow

# docs/04-契约-接口.md core.event 取值：调度行无法还原成调度语义，本轮跳过该行。
ROW_INVALID_EVENT = "scheduler.row_invalid"
# 日志行标识，不是 core.event 的取值：补跑的发生点连截止时间都已过，本轮不建 run。
PAST_DEADLINE_EVENT = "scheduler.catch_up_past_deadline"
# 隔离只捕数据形态错误；sqlite3.Error、OSError、断言与其余程序错误一律上抛。
ROW_DATA_ERRORS: tuple[type[Exception], ...] = (TypeError, ValueError, OverflowError)


def _void_emit(event: str, payload: Mapping[str, Any]) -> None:
    """未装配事件出口时的丢弃落点。"""
    return None


class InvalidRowReporter:
    """坏调度行的边沿报告：一个坏段只报一次，修好再坏重新武装。

    观测状态只放在 tick 线程内存里；扫描与派发两条读路径共用同一实例，HTTP 线程
    改或删行不与它共享任何状态。log 或 emit_global 缺省时只记边沿状态：不打日志、
    不发事件。
    """

    def __init__(
        self,
        log: Logger | None,
        emit_global: Callable[[str, Mapping[str, Any]], None] | None,
    ) -> None:
        self._log = NullLogger() if log is None else log
        self._emit_global = emit_global if emit_global is not None else _void_emit
        self._invalid: set[str] = set()

    def observe_invalid(self, schedule_id: str, error: Exception) -> None:
        """一行无法还原时按边沿报告；同一坏段只有首次观测那一条。"""
        if schedule_id in self._invalid:
            return
        self._invalid.add(schedule_id)
        fields = {
            "schedule_id": schedule_id,
            "error": str(error),
            "error_type": type(error).__name__,
            "error_code": "E_CONFIG",
        }
        self._log.warn({"event": ROW_INVALID_EVENT, **fields})
        self._emit_global(ROW_INVALID_EVENT, fields)

    def observe_valid(self, schedule_id: str) -> None:
        """行恢复可还原时清掉边沿；之后再变坏要重新报告。"""
        self._invalid.discard(schedule_id)

    def warn(self, fields: Mapping[str, Any]) -> None:
        """坏行边沿以外的扫描留痕：与坏行报告共用同一日志装配。"""
        self._log.warn(fields)


class ScheduleScanner:
    """扫描启用调度，到点或到预热点就建 run。"""

    def __init__(
        self,
        connection: sqlite3.Connection,
        clock: Clock,
        runs: JobRunService,
        invalid_rows: InvalidRowReporter | None = None,
    ) -> None:
        self._connection = connection
        self._clock = clock
        self._runs = runs
        self._schedules = ScheduleRepository(connection)
        # 边沿状态归 tick 线程；派发路径要共用同一实例，缺省装配只静默记边沿。
        self._invalid_rows = (
            InvalidRowReporter(None, None) if invalid_rows is None else invalid_rows
        )

    def tick(self, now: datetime | None = None) -> tuple[JobRunRecord, ...]:
        """推进一步；返回本次新建（并已入队）的运行。

        单条调度行无法还原成调度语义时只跳过该行：其余行照常建 run 与推进，
        坏行按边沿报告一次（docs/09）。
        """
        moment = self._clock.utc_now() if now is None else now
        rows, failures = self._schedules.enabled_with_failures()
        for failure in failures:
            self._invalid_rows.observe_invalid(failure.schedule_id, failure.error)
        paused = catch_up_paused(self._connection) if rows else False
        created: list[JobRunRecord] = []
        for row in rows:
            created.extend(self._advance_row(row, moment, paused))
        return tuple(created)

    def _advance_row(
        self,
        row: ScheduleRow,
        moment: datetime,
        paused: bool,
    ) -> tuple[JobRunRecord, ...]:
        """推进一行；数据形态错误只跳过该行，磁盘守卫照原路上抛。"""
        try:
            spec = spec_from_row(row)
            created = self._advance(row, spec, moment, paused)
        except DiskFullError:
            raise
        except ROW_DATA_ERRORS as error:
            self._invalid_rows.observe_invalid(row.id, error)
            return ()
        self._invalid_rows.observe_valid(row.id)
        return created

    def _advance(
        self,
        row: ScheduleRow,
        spec: ScheduleSpec,
        moment: datetime,
        paused: bool,
    ) -> tuple[JobRunRecord, ...]:
        if spec.next_run_at is None:
            with transaction(self._connection):
                if not self._is_row_unchanged(row):
                    return ()
                self._set_next_run(spec, moment)
            return ()
        trigger = spec.next_run_at - timedelta(minutes=spec.preheat_minutes)
        if moment < trigger:
            return ()
        if moment >= spec.next_run_at:
            # 补跑暂停时把已到点的发生点整段跳过，next_run_at 照常推进；
            # 时钟不可信期间的欠账不补，等暂停解除后从下一个发生点继续。
            occurrences = () if paused else plan_missed(spec, moment)
            is_due = True
        elif paused:
            # 暂停期间不建预热运行：时钟不可信时提前占租约，收口时预算也算不准。
            return ()
        else:
            # 预热只提前建 run，不推进 next_run_at：发生点保持到到点，由到点分支推进；
            # 窗口内重复扫描命中幂等键，不重复建（docs/09 预热）。
            occurrences = (Occurrence(scheduled_at=spec.next_run_at),)
            is_due = False
        with transaction(self._connection):
            if not self._is_row_unchanged(row):
                return ()
            if is_due:
                occurrences = self._drop_past_deadline(row, occurrences, moment)
            created = self._create_runs(row, moment, occurrences)
            if is_due:
                self._set_next_run(spec, moment)
        return tuple(created)

    def _drop_past_deadline(
        self,
        row: ScheduleRow,
        occurrences: tuple[Occurrence, ...],
        moment: datetime,
    ) -> tuple[Occurrence, ...]:
        """截止时间已过的发生点不再建 run：出生即失败只会产生失败通知噪声。"""
        dropped = [
            occurrence
            for occurrence in occurrences
            if _deadline_at(row, occurrence.scheduled_at) <= moment
        ]
        if not dropped:
            return occurrences
        newest = max(dropped, key=lambda occurrence: occurrence.scheduled_at)
        self._invalid_rows.warn(
            {
                "event": PAST_DEADLINE_EVENT,
                "schedule_id": row.id,
                "skipped": len(dropped),
                "scheduled_at": newest.scheduled_at.isoformat(),
                "deadline_at": _deadline_at(row, newest.scheduled_at).isoformat(),
            }
        )
        return tuple(
            occurrence
            for occurrence in occurrences
            if _deadline_at(row, occurrence.scheduled_at) > moment
        )

    def _create_runs(
        self,
        row: ScheduleRow,
        moment: datetime,
        occurrences: tuple[Occurrence, ...],
    ) -> list[JobRunRecord]:
        """按幂等键创建发生点的运行并入队；只返回本次新建的运行。"""
        created: list[JobRunRecord] = []
        for occurrence in occurrences:
            record, is_new = self._runs.create_scheduled(
                _new_run(row, occurrence, moment),
                merged_scheduled_ats=occurrence.merged_scheduled_ats,
            )
            if is_new or record.state is RunState.SCHEDULED:
                self._runs.enqueue(record.id)
            if is_new:
                created.append(record)
        return created

    def _set_next_run(self, spec: ScheduleSpec, moment: datetime) -> None:
        self._schedules.set_next_run(spec.id, next_occurrence(spec, moment), updated_at=moment)

    def _is_row_unchanged(self, row: ScheduleRow) -> bool:
        """写前重读该行：行在 tick 读入后被编辑或删除就让位（docs/09 编辑与重算）。"""
        fresh = self._schedules.get(row.id)
        return fresh is not None and fresh.updated_at == row.updated_at


def schedule_of(
    repository: ScheduleRepository,
    schedule_id: str,
    reporter: InvalidRowReporter,
) -> ScheduleRow | None:
    """读一行调度；无法还原时按边沿报警并按缺失处置（docs/09）。

    派发路径与扫描共用这一处置：坏行不阻断运行派发，保温窗口按无调度计。
    """
    try:
        schedule = repository.get(schedule_id)
    except ROW_DATA_ERRORS as error:
        reporter.observe_invalid(schedule_id, error)
        return None
    reporter.observe_valid(schedule_id)
    return schedule


def spec_from_row(row: ScheduleRow) -> ScheduleSpec:
    """把仓储记录还原成调度语义对象。

    Raises:
        ValueError: 枚举取值或 interval 的数值无法解析。
        core.scheduler.occurrences.ScheduleError: 调度字段自相矛盾。
    """
    return ScheduleSpec(
        id=row.id,
        kind=ScheduleKind(row.kind),
        timezone=row.timezone,
        catch_up=CatchUp(row.catch_up),
        window_minutes=row.window_minutes,
        coalesce=row.coalesce,
        priority=row.priority,
        deadline_minutes=row.deadline_minutes,
        preheat_minutes=row.preheat_minutes,
        keep_warm_minutes=row.keep_warm_minutes,
        expr=row.expr,
        at=row.at,
        every_minutes=_interval_minutes(row),
        created_at=row.created_at,
        next_run_at=row.next_run_at,
        enabled=row.enabled,
    )


def _interval_minutes(row: ScheduleRow) -> int | None:
    if row.kind != ScheduleKind.INTERVAL.value:
        return None
    if row.expr is None:
        raise ValueError(f"调度 {row.id} 是 interval 但缺 every_minutes")
    return int(row.expr)


def _new_run(row: ScheduleRow, occurrence: Occurrence, created_at: datetime) -> NewRun:
    return NewRun(
        template_id=row.job_template_id,
        schedule_id=row.id,
        scheduled_at=occurrence.scheduled_at,
        created_at=created_at,
        idempotency_key=scheduled_idempotency_key(row.id, occurrence.scheduled_at),
        priority=row.priority,
        deadline_at=_deadline_at(row, occurrence.scheduled_at),
    )


def _deadline_at(row: ScheduleRow, scheduled_at: datetime) -> datetime:
    """发生点的截止时刻：计划时间加调度的 deadline_minutes。"""
    return scheduled_at + timedelta(minutes=row.deadline_minutes)
