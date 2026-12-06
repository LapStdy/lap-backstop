"""调度扫描：next_run 推进、预热点、补跑与幂等。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from contracts import Logger, RunState
from core.api.store import put_settings
from core.clock import VirtualClock
from core.hostops.timesync import CATCH_UP_PAUSED_KEY
from core.jobs.run_service import JobRunService
from core.scheduler.scan import PAST_DEADLINE_EVENT, InvalidRowReporter, ScheduleScanner
from storage import migrate, open_database
from storage.repositories.schedules import ScheduleRepository

T0 = datetime(2026, 10, 23, 0, 0, tzinfo=UTC)
TEMPLATE_ID = "template-1"
SCHEDULE_ID = "schedule-1"
BAD_ROW_ID = "schedule-bad"

Env = tuple[sqlite3.Connection, VirtualClock, JobRunService, ScheduleScanner]


class RecordingLog:
    """记录结构化日志调用；断言扫描留痕的内容与次数。"""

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


def _discard_event(event: str, payload: Mapping[str, Any]) -> None:
    """事件出口：本文件的观测断言只看日志。"""


def scanner_with_log(env: Env, log: Logger) -> ScheduleScanner:
    """带日志出口的扫描器；坏行边沿状态归这个实例。"""
    connection, clock, runs, _scanner = env
    return ScheduleScanner(
        connection, clock, runs, invalid_rows=InvalidRowReporter(log, _discard_event)
    )


def insert_template(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT INTO job_templates (id, name, plugin_id, environment_id, "
        "config_schema_version, verification_policy, recovery_policy, enabled, "
        "created_at, updated_at) VALUES (?, '日常', 'plugin-1', 'env-1', '1', '{}', "
        "'{}', 1, ?, ?)",
        (TEMPLATE_ID, "2026-10-23T00:00:00+00:00", "2026-10-23T00:00:00+00:00"),
    )


@dataclass(frozen=True, slots=True)
class ScheduleSeed:
    """insert_schedule 的行字段；next_run_at 为 None 表示交给 bootstrap 计算。"""

    next_run_at: datetime | None
    kind: str = "interval"
    expr: str = "60"
    catch_up: str = "run_once"
    window_minutes: int = 120
    deadline_minutes: int = 180
    preheat_minutes: int = 0
    coalesce: int = 1
    enabled: int = 1


def insert_schedule(
    connection: sqlite3.Connection,
    seed: ScheduleSeed,
    *,
    schedule_id: str = SCHEDULE_ID,
) -> None:
    connection.execute(
        "INSERT INTO schedules (id, name, kind, expr, at, timezone, catch_up, "
        "window_minutes, coalesce, priority, deadline_minutes, preheat_minutes, "
        "keep_warm_minutes, job_template_id, enabled, next_run_at, created_at, updated_at) "
        "VALUES (?, '每小时', ?, ?, NULL, 'UTC', ?, ?, ?, 0, ?, ?, 0, ?, ?, ?, ?, ?)",
        (
            schedule_id,
            seed.kind,
            seed.expr,
            seed.catch_up,
            seed.window_minutes,
            seed.coalesce,
            seed.deadline_minutes,
            seed.preheat_minutes,
            TEMPLATE_ID,
            seed.enabled,
            None if seed.next_run_at is None else seed.next_run_at.isoformat(),
            T0.isoformat(),
            T0.isoformat(),
        ),
    )


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    connection = open_database(tmp_path / "state.db")
    migrate(connection)
    insert_template(connection)
    clock = VirtualClock(T0)
    runs = JobRunService(connection, clock)
    scanner = ScheduleScanner(connection, clock, runs)
    try:
        yield connection, clock, runs, scanner
    finally:
        connection.close()


def read_next_run(connection: sqlite3.Connection) -> datetime | None:
    row = connection.execute(
        "SELECT next_run_at FROM schedules WHERE id = ?",
        (SCHEDULE_ID,),
    ).fetchone()
    assert row is not None
    value = row[0]
    return None if value is None else datetime.fromisoformat(str(value))


def row_snapshot(connection: sqlite3.Connection, schedule_id: str) -> tuple[object, ...]:
    """一行 schedules 的全列快照；断言坏行逐列原样不动。"""
    row = connection.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
    assert row is not None
    return tuple(row)


def break_field(connection: sqlite3.Connection, schedule_id: str, column: str, value: str) -> None:
    """把一列改成非法值；枚举列被 CHECK 拦，造数期间临时关掉约束再恢复。"""
    connection.execute("PRAGMA ignore_check_constraints = ON")
    connection.execute(f"UPDATE schedules SET {column} = ? WHERE id = ?", (value, schedule_id))
    connection.execute("PRAGMA ignore_check_constraints = OFF")


def run_count(connection: sqlite3.Connection) -> int:
    """job_runs 行数；断言坏行不建 run。"""
    row = connection.execute("SELECT count(*) FROM job_runs").fetchone()
    assert row is not None
    return int(row[0])


def test_bootstrap_computes_first_next_run(
    env: Env,
) -> None:
    connection, _clock, _runs, scanner = env
    insert_schedule(connection, ScheduleSeed(next_run_at=None))
    assert scanner.tick(T0) == ()
    assert read_next_run(connection) == T0 + timedelta(hours=1)


def test_tick_creates_and_enqueues_due_run(
    env: Env,
) -> None:
    connection, _clock, runs, scanner = env
    insert_schedule(connection, ScheduleSeed(next_run_at=T0 + timedelta(hours=1)))
    created = scanner.tick(T0 + timedelta(hours=1))
    assert len(created) == 1
    record = runs.get(created[0].id)
    assert record.state is RunState.QUEUED
    assert record.scheduled_at == T0 + timedelta(hours=1)
    assert record.deadline_at == T0 + timedelta(hours=1, minutes=180)
    assert read_next_run(connection) == T0 + timedelta(hours=2)


def test_preheat_creates_run_before_scheduled_time(
    env: Env,
) -> None:
    connection, _clock, _runs, scanner = env
    insert_schedule(
        connection,
        ScheduleSeed(next_run_at=T0 + timedelta(hours=1), preheat_minutes=30),
    )
    assert scanner.tick(T0 + timedelta(minutes=20)) == ()
    created = scanner.tick(T0 + timedelta(minutes=40))
    assert len(created) == 1
    assert created[0].scheduled_at == T0 + timedelta(hours=1)
    assert read_next_run(connection) == T0 + timedelta(hours=1)
    assert scanner.tick(T0 + timedelta(hours=1)) == ()
    assert read_next_run(connection) == T0 + timedelta(hours=2)
    assert run_count(connection) == 1


@pytest.mark.parametrize(
    ("seed", "due_point", "next_point"),
    [
        pytest.param(
            ScheduleSeed(next_run_at=T0 + timedelta(hours=1), preheat_minutes=1440),
            T0 + timedelta(hours=1),
            T0 + timedelta(hours=2),
            id="interval",
        ),
        pytest.param(
            ScheduleSeed(
                next_run_at=T0 + timedelta(hours=3),
                kind="cron",
                expr="0 3 * * *",
                preheat_minutes=1440,
            ),
            T0 + timedelta(hours=3),
            T0 + timedelta(hours=27),
            id="cron",
        ),
    ],
)
def test_long_preheat_creates_single_run_per_occurrence(
    env: Env,
    seed: ScheduleSeed,
    due_point: datetime,
    next_point: datetime,
) -> None:
    """预热长过相邻间隔不再逐 tick 复制未来运行：窗口 30 tick 只建一个 run。"""
    connection, _clock, runs, scanner = env
    insert_schedule(connection, seed)
    for minute in range(30):
        assert len(scanner.tick(T0 + timedelta(minutes=minute))) <= 1
    assert run_count(connection) == 1
    row = connection.execute("SELECT id FROM job_runs").fetchone()
    assert row is not None
    assert len(runs.events(str(row[0]))) == 3
    assert scanner.tick(due_point) == ()
    assert read_next_run(connection) == next_point
    assert run_count(connection) == 1


def test_preheat_keeps_next_run_until_due(env: Env) -> None:
    """预热窗口内 next_run_at 保持在该发生点：重复 tick 命中幂等键，到点才推进。"""
    connection, _clock, runs, scanner = env
    insert_schedule(
        connection,
        ScheduleSeed(next_run_at=T0 + timedelta(hours=1), preheat_minutes=30),
    )
    first = scanner.tick(T0 + timedelta(minutes=31))
    assert len(first) == 1
    repeats = [scanner.tick(T0 + timedelta(minutes=31 + minute)) for minute in range(1, 20)]
    assert repeats == [()] * 19
    assert read_next_run(connection) == T0 + timedelta(hours=1)
    assert run_count(connection) == 1
    assert len(runs.events(first[0].id)) == 3
    assert scanner.tick(T0 + timedelta(hours=1)) == ()
    assert read_next_run(connection) == T0 + timedelta(hours=2)
    assert run_count(connection) == 1


def test_catch_up_run_once_keeps_latest_missed_point(
    env: Env,
) -> None:
    connection, _clock, _runs, scanner = env
    insert_schedule(connection, ScheduleSeed(next_run_at=T0 + timedelta(hours=1)))
    created = scanner.tick(T0 + timedelta(hours=4))
    assert len(created) == 1
    assert created[0].scheduled_at == T0 + timedelta(hours=4)
    assert created[0].detail == {}
    assert read_next_run(connection) == T0 + timedelta(hours=5)


def test_catch_up_window_coalesces_missed_points(
    env: Env,
) -> None:
    connection, _clock, runs, scanner = env
    insert_schedule(
        connection,
        ScheduleSeed(
            next_run_at=T0 + timedelta(hours=1),
            catch_up="window",
            window_minutes=60,
            coalesce=1,
        ),
    )
    created = scanner.tick(T0 + timedelta(hours=4))
    assert len(created) == 1
    events = runs.events(created[0].id)
    assert events[0].payload["merged_scheduled_ats"] == [(T0 + timedelta(hours=3)).isoformat()]
    assert read_next_run(connection) == T0 + timedelta(hours=5)


def test_catch_up_skip_creates_nothing(
    env: Env,
) -> None:
    connection, _clock, _runs, scanner = env
    insert_schedule(
        connection,
        ScheduleSeed(next_run_at=T0 + timedelta(hours=1), catch_up="skip"),
    )
    assert scanner.tick(T0 + timedelta(hours=4)) == ()
    assert read_next_run(connection) == T0 + timedelta(hours=5)


def test_catch_up_drops_occurrence_past_deadline(env: Env) -> None:
    """错过点的截止时间已过就不再建 run：出生即 failed 只会产生失败通知噪声。"""
    connection, _clock, _runs, _scanner = env
    log = RecordingLog()
    scanner = scanner_with_log(env, log)
    insert_schedule(
        connection,
        ScheduleSeed(
            next_run_at=T0 - timedelta(hours=21),
            kind="cron",
            expr="0 3 * * *",
            deadline_minutes=180,
        ),
    )
    created = scanner.tick(T0 + timedelta(hours=10))
    assert created == ()
    assert run_count(connection) == 0
    assert read_next_run(connection) == T0 + timedelta(days=1, hours=3)
    warns = [fields for level, fields in log.entries if level == "warn"]
    assert len(warns) == 1
    assert warns[0]["event"] == PAST_DEADLINE_EVENT
    assert warns[0]["schedule_id"] == SCHEDULE_ID
    assert warns[0]["skipped"] == 1
    assert warns[0]["scheduled_at"] == (T0 + timedelta(hours=3)).isoformat()
    assert warns[0]["deadline_at"] == (T0 + timedelta(hours=6)).isoformat()


def test_catch_up_keeps_occurrence_inside_deadline(env: Env) -> None:
    """截止时间未过的正常补跑照旧建 run；跳过只针对已经来不及的发生点。"""
    connection, _clock, _runs, _scanner = env
    log = RecordingLog()
    scanner = scanner_with_log(env, log)
    insert_schedule(
        connection,
        ScheduleSeed(
            next_run_at=T0 - timedelta(hours=21),
            kind="cron",
            expr="0 3 * * *",
            deadline_minutes=180,
        ),
    )
    created = scanner.tick(T0 + timedelta(hours=4))
    assert len(created) == 1
    assert created[0].scheduled_at == T0 + timedelta(hours=3)
    assert [fields for level, fields in log.entries if level == "warn"] == []


def test_repeated_tick_is_idempotent(
    env: Env,
) -> None:
    connection, _clock, _runs, scanner = env
    insert_schedule(connection, ScheduleSeed(next_run_at=T0 + timedelta(hours=1)))
    first = scanner.tick(T0 + timedelta(hours=1))
    second = scanner.tick(T0 + timedelta(hours=1))
    assert len(first) == 1
    assert second == ()


def test_disabled_schedule_is_ignored(
    env: Env,
) -> None:
    connection, _clock, _runs, scanner = env
    insert_schedule(connection, ScheduleSeed(next_run_at=T0 + timedelta(hours=1), enabled=0))
    assert scanner.tick(T0 + timedelta(hours=4)) == ()


def test_schedule_row_exposes_updated_at(env: Env) -> None:
    connection, _clock, _runs, _scanner = env
    insert_schedule(connection, ScheduleSeed(next_run_at=T0 + timedelta(hours=1)))
    repository = ScheduleRepository(connection)
    before = repository.get(SCHEDULE_ID)
    assert before is not None
    assert before.updated_at == T0

    later = T0 + timedelta(minutes=30)
    repository.set_next_run(SCHEDULE_ID, T0 + timedelta(hours=2), updated_at=later)
    after = repository.get(SCHEDULE_ID)
    assert after is not None
    assert after.updated_at == later


def set_catch_up_paused(connection: sqlite3.Connection, paused: bool) -> None:
    put_settings(connection, {CATCH_UP_PAUSED_KEY: paused}, at=T0)


def test_catch_up_paused_skips_missed_occurrences_without_run(
    env: Env,
) -> None:
    """补跑暂停：错过的发生点整段跳过，next_run_at 照常推进，不欠账。"""
    connection, _clock, _runs, scanner = env
    insert_schedule(connection, ScheduleSeed(next_run_at=T0 + timedelta(hours=1)))
    set_catch_up_paused(connection, True)
    assert scanner.tick(T0 + timedelta(hours=4)) == ()
    assert read_next_run(connection) == T0 + timedelta(hours=5)


def test_catch_up_resumes_once_pause_is_cleared(
    env: Env,
) -> None:
    """暂停解除后的第一轮 tick 按既有补跑策略收敛，只补最近一次。"""
    connection, _clock, _runs, scanner = env
    insert_schedule(connection, ScheduleSeed(next_run_at=T0 + timedelta(hours=1)))
    set_catch_up_paused(connection, False)
    created = scanner.tick(T0 + timedelta(hours=4))
    assert len(created) == 1
    assert created[0].scheduled_at == T0 + timedelta(hours=4)


def test_catch_up_paused_does_not_preheat(env: Env) -> None:
    """补跑暂停期间预热分支也不建 run：时钟不可信时不提前占租约。"""
    connection, _clock, _runs, scanner = env
    insert_schedule(
        connection,
        ScheduleSeed(next_run_at=T0 + timedelta(hours=1), preheat_minutes=30),
    )
    set_catch_up_paused(connection, True)
    assert scanner.tick(T0 + timedelta(minutes=40)) == ()
    assert run_count(connection) == 0
    assert read_next_run(connection) == T0 + timedelta(hours=1)
    set_catch_up_paused(connection, False)
    created = scanner.tick(T0 + timedelta(minutes=41))
    assert len(created) == 1
    assert created[0].scheduled_at == T0 + timedelta(hours=1)


def test_invalid_cron_row_is_skipped_and_other_rows_advance(env: Env) -> None:
    """坏 cron 行只跳过它自己：合法行照常建 run 并推进，坏行逐列原样不动。"""
    connection, _clock, runs, scanner = env
    insert_schedule(connection, ScheduleSeed(next_run_at=T0 + timedelta(hours=1)))
    insert_schedule(
        connection,
        ScheduleSeed(next_run_at=T0 + timedelta(hours=1), kind="cron", expr="0 3 * *"),
        schedule_id=BAD_ROW_ID,
    )
    before = row_snapshot(connection, BAD_ROW_ID)
    created = scanner.tick(T0 + timedelta(hours=1))
    assert len(created) == 1
    assert runs.get(created[0].id).state is RunState.QUEUED
    assert read_next_run(connection) == T0 + timedelta(hours=2)
    assert row_snapshot(connection, BAD_ROW_ID) == before


@pytest.mark.parametrize(
    ("column", "value"),
    [
        pytest.param("kind", "hourly", id="kind"),
        pytest.param("catch_up", "sometimes", id="catch_up"),
        pytest.param("expr", "abc", id="interval_expr_not_int"),
        pytest.param("expr", "999999999999999", id="interval_expr_overflow"),
    ],
)
def test_invalid_enum_and_interval_rows_are_skipped(env: Env, column: str, value: str) -> None:
    """枚举或数值非法的行只跳过它自己：tick 不抛、不建 run。"""
    connection, _clock, _runs, scanner = env
    insert_schedule(connection, ScheduleSeed(next_run_at=T0 + timedelta(hours=1)))
    break_field(connection, SCHEDULE_ID, column, value)
    assert scanner.tick(T0 + timedelta(hours=1)) == ()
    assert run_count(connection) == 0


@pytest.mark.parametrize(
    ("column", "value"),
    [
        pytest.param("created_at", "not-a-time", id="created_at"),
        pytest.param("next_run_at", "garbage", id="next_run_at"),
    ],
)
def test_unmappable_row_does_not_abort_scan(env: Env, column: str, value: str) -> None:
    """时间列读不出时刻：解码失败只挡那一行，其余行照常建 run 并推进。"""
    connection, _clock, _runs, scanner = env
    insert_schedule(connection, ScheduleSeed(next_run_at=T0 + timedelta(hours=1)))
    insert_schedule(connection, ScheduleSeed(next_run_at=None), schedule_id=BAD_ROW_ID)
    break_field(connection, BAD_ROW_ID, column, value)
    before = row_snapshot(connection, BAD_ROW_ID)
    created = scanner.tick(T0 + timedelta(hours=1))
    assert len(created) == 1
    assert run_count(connection) == 1
    assert read_next_run(connection) == T0 + timedelta(hours=2)
    assert row_snapshot(connection, BAD_ROW_ID) == before
