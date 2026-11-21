"""调度扫描的坏行观测：边沿报告一次、修好再坏重新武装、磁盘守卫照常上抛。"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from contracts import Logger
from core.clock import VirtualClock
from core.jobs.run_service import DiskFullError, JobRunService
from core.scheduler.scan import ROW_INVALID_EVENT, InvalidRowReporter, ScheduleScanner
from storage import migrate, open_database
from tests.integration.test_scheduler_scan import (
    SCHEDULE_ID,
    T0,
    ScheduleSeed,
    insert_schedule,
    insert_template,
)

Env = tuple[sqlite3.Connection, VirtualClock, JobRunService]


class _RecordingLog:
    """记录结构化日志调用；断言坏行边沿报告的调试留痕。"""

    def __init__(self) -> None:
        self.entries: list[tuple[str, Mapping[str, Any]]] = []

    def debug(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(("debug", fields))

    def info(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(("info", fields))

    def warn(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(("warn", fields))

    def error(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(("error", fields))


def _recording_emit(
    emitted: list[tuple[str, Mapping[str, Any]]],
) -> Callable[[str, Mapping[str, Any]], None]:
    """返回把全局事件记进列表的 emit；断言事件与日志字段一致。"""

    def emit(event: str, payload: Mapping[str, Any]) -> None:
        emitted.append((event, dict(payload)))

    return emit


def observing_scanner(
    env: Env,
    log: Logger,
    emitted: list[tuple[str, Mapping[str, Any]]],
) -> ScheduleScanner:
    """按注入的日志与事件出口构造扫描器；坏行边沿状态归这个实例。"""
    connection, clock, runs = env
    return ScheduleScanner(
        connection, clock, runs, invalid_rows=InvalidRowReporter(log, _recording_emit(emitted))
    )


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    """与 test_scheduler_scan 同源的库环境；scanner 由用例按观测通道自行构造。"""
    connection = open_database(tmp_path / "state.db")
    migrate(connection)
    insert_template(connection)
    clock = VirtualClock(T0)
    runs = JobRunService(connection, clock)
    try:
        yield connection, clock, runs
    finally:
        connection.close()


def test_invalid_row_reports_once_on_edge(env: Env) -> None:
    """坏行首次观测记恰好一条 WARN 与一条事件；连续多轮 tick 不重复报。"""
    log = _RecordingLog()
    emitted: list[tuple[str, Mapping[str, Any]]] = []
    scanner = observing_scanner(env, log, emitted)
    connection, _clock, _runs = env
    insert_schedule(
        connection,
        ScheduleSeed(next_run_at=T0 + timedelta(hours=1), kind="cron", expr="0 3 * *"),
    )
    scanner.tick(T0 + timedelta(hours=1))
    assert [level for level, _fields in log.entries] == ["warn"]
    fields = log.entries[0][1]
    assert fields["event"] == ROW_INVALID_EVENT
    assert fields["schedule_id"] == SCHEDULE_ID
    assert fields["error_type"] == "ScheduleError"
    assert fields["error_code"] == "E_CONFIG"
    assert fields["error"]
    assert [name for name, _payload in emitted] == [ROW_INVALID_EVENT]
    assert emitted[0][1] == {
        key: fields[key] for key in ("schedule_id", "error", "error_type", "error_code")
    }
    for _ in range(3):
        scanner.tick(T0 + timedelta(hours=1))
    assert [level for level, _fields in log.entries] == ["warn"]
    assert [name for name, _payload in emitted] == [ROW_INVALID_EVENT]


def test_invalid_row_reports_again_after_recovery(env: Env) -> None:
    """坏行修好期间不重复报；再次变坏时边沿已重新武装，再报一次。"""
    log = _RecordingLog()
    emitted: list[tuple[str, Mapping[str, Any]]] = []
    scanner = observing_scanner(env, log, emitted)
    connection, _clock, _runs = env
    insert_schedule(
        connection,
        ScheduleSeed(next_run_at=T0 + timedelta(hours=1), kind="cron", expr="0 3 * *"),
    )
    scanner.tick(T0)
    assert [level for level, _fields in log.entries] == ["warn"]
    connection.execute("UPDATE schedules SET expr = '0 3 * * *' WHERE id = ?", (SCHEDULE_ID,))
    scanner.tick(T0)
    assert [level for level, _fields in log.entries] == ["warn"]
    connection.execute("UPDATE schedules SET expr = '0 3 * *' WHERE id = ?", (SCHEDULE_ID,))
    scanner.tick(T0)
    assert [level for level, _fields in log.entries] == ["warn", "warn"]
    assert [name for name, _payload in emitted] == [ROW_INVALID_EVENT, ROW_INVALID_EVENT]


def test_disk_full_error_still_propagates(env: Env) -> None:
    """磁盘守卫不是脏行：DiskFullError 照原路上抛，不得被逐行隔离吞掉。"""
    connection, clock, _runs = env
    guarded = JobRunService(connection, clock, disk_free=lambda: 0)
    scanner = ScheduleScanner(
        connection, clock, guarded, invalid_rows=InvalidRowReporter(None, None)
    )
    insert_schedule(connection, ScheduleSeed(next_run_at=T0 + timedelta(hours=1)))
    with pytest.raises(DiskFullError):
        scanner.tick(T0 + timedelta(hours=1))
