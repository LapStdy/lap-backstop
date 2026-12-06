"""全局事件保留维护：清理口径、日闸门与消费方不受清理影响。"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from contracts import EventType
from core.api.events_api import StreamOptions, stream_frames
from core.clock import VirtualClock
from core.events.maintenance import (
    GLOBAL_EVENTS_PRUNED_EVENT,
    GLOBAL_EVENTS_PRUNED_ON_KEY,
    GlobalEventsPruner,
    PruneOutcome,
)
from core.hostops.serve import (
    HeartbeatWriter,
    ServeLoop,
    ServeLoopParts,
    ServeOptions,
    run_serve,
)
from core.hostops.watchdog import WATCHDOG_GAVE_UP_EVENT
from core.jobs.run_service import JobRunService
from core.notify.service import NotifyOptions, NotifyService
from core.supervisor import Supervisor
from storage import migrate, open_database
from storage.repositories.events import GLOBAL_EVENTS_KEEP, EventLog
from tests.hostops_support import unique_mutex_name
from tests.integration.serve_shell_support import isolate_serve_port
from tests.notify_support import ENABLED, StubChannel, record_outcomes_within

NOW = datetime(2026, 10, 26, 12, 0, tzinfo=UTC)
# 固定的可用磁盘字节数：serve 启动写不写 host.disk_low 由它决定，
# 用例因此不看宿主机余量（真磁盘低于 5 GB 会多出全局事件，保留数随之漂移）。
_STABLE_DISK_FREE = 100 * 1024**3


@pytest.fixture
def database(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = open_database(tmp_path / "backstop.sqlite")
    migrate(connection)
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def clock() -> VirtualClock:
    return VirtualClock(NOW)


def last_global_seq(connection: sqlite3.Connection) -> int:
    row = connection.execute("SELECT COALESCE(MAX(seq), 0) FROM events_global").fetchone()
    return int(row[0])


def global_count(connection: sqlite3.Connection) -> int:
    row = connection.execute("SELECT COUNT(*) FROM events_global").fetchone()
    return int(row[0])


def min_global_seq(connection: sqlite3.Connection) -> int | None:
    row = connection.execute("SELECT MIN(seq) FROM events_global").fetchone()
    return None if row[0] is None else int(row[0])


def seed_global_events(connection: sqlite3.Connection, count: int) -> None:
    """按显式序号批量种全局事件，从当前末尾接续，模拟已积累的历史。"""
    start = last_global_seq(connection) + 1
    connection.executemany(
        "INSERT INTO events_global (seq, type, payload, ts) VALUES (?, ?, '{}', ?)",
        [(start + offset, EventType.CORE_EVENT.value, NOW.isoformat()) for offset in range(count)],
    )


def core_event_payloads(connection: sqlite3.Connection, name: str) -> list[dict[str, Any]]:
    payloads = []
    rows = connection.execute(
        "SELECT payload FROM events_global WHERE type = ? ORDER BY seq",
        (EventType.CORE_EVENT.value,),
    ).fetchall()
    for row in rows:
        payload = json.loads(str(row["payload"]))
        if payload.get("event") == name:
            payloads.append(payload)
    return payloads


def pruned_on_value(connection: sqlite3.Connection) -> str | None:
    row = connection.execute(
        "SELECT value FROM settings WHERE key = ?",
        (GLOBAL_EVENTS_PRUNED_ON_KEY,),
    ).fetchone()
    return None if row is None else str(row[0])


def test_prune_keeps_exactly_1000_without_deleting(database: sqlite3.Connection) -> None:
    seed_global_events(database, GLOBAL_EVENTS_KEEP)
    deleted = EventLog(database).prune_global()
    assert deleted == 0
    assert global_count(database) == GLOBAL_EVENTS_KEEP
    assert min_global_seq(database) == 1


def test_prune_1001_deletes_only_oldest(database: sqlite3.Connection) -> None:
    seed_global_events(database, GLOBAL_EVENTS_KEEP + 1)
    deleted = EventLog(database).prune_global()
    assert deleted == 1
    assert global_count(database) == GLOBAL_EVENTS_KEEP
    assert min_global_seq(database) == 2
    assert last_global_seq(database) == GLOBAL_EVENTS_KEEP + 1


def test_prune_deletes_all_rows_beyond_keep(database: sqlite3.Connection) -> None:
    seed_global_events(database, GLOBAL_EVENTS_KEEP + 300)
    deleted = EventLog(database).prune_global()
    assert deleted == 300
    assert global_count(database) == GLOBAL_EVENTS_KEEP


def test_prune_empty_table_returns_zero(database: sqlite3.Connection) -> None:
    assert EventLog(database).prune_global() == 0
    assert global_count(database) == 0


def test_prune_repeat_call_is_idempotent(database: sqlite3.Connection) -> None:
    seed_global_events(database, GLOBAL_EVENTS_KEEP + 100)
    log = EventLog(database)
    assert log.prune_global() == 100
    assert log.prune_global() == 0
    assert global_count(database) == GLOBAL_EVENTS_KEEP


def test_prune_keeps_survivor_seq_and_autoincrement(database: sqlite3.Connection) -> None:
    seed_global_events(database, GLOBAL_EVENTS_KEEP + 5)
    log = EventLog(database)
    assert log.prune_global() == 5
    appended = log.append_global(EventType.CORE_EVENT, {"event": "x"}, at=NOW)
    assert appended.seq == GLOBAL_EVENTS_KEEP + 6


def test_pruner_runs_once_per_day_then_again_next_day(
    database: sqlite3.Connection, clock: VirtualClock
) -> None:
    seed_global_events(database, GLOBAL_EVENTS_KEEP + 100)
    pruner = GlobalEventsPruner(database, clock)
    assert pruner.run_once() == PruneOutcome(deleted=100, retained=GLOBAL_EVENTS_KEEP)
    assert pruned_on_value(database) == json.dumps(NOW.date().isoformat())
    assert core_event_payloads(database, GLOBAL_EVENTS_PRUNED_EVENT) == [
        {
            "event": GLOBAL_EVENTS_PRUNED_EVENT,
            "detail": {"deleted": 100, "retained": GLOBAL_EVENTS_KEEP},
        }
    ]

    assert pruner.run_once() is None
    assert len(core_event_payloads(database, GLOBAL_EVENTS_PRUNED_EVENT)) == 1

    clock.advance(timedelta(days=1))
    assert pruner.run_once() == PruneOutcome(deleted=1, retained=GLOBAL_EVENTS_KEEP)
    assert len(core_event_payloads(database, GLOBAL_EVENTS_PRUNED_EVENT)) == 2
    assert pruned_on_value(database) == json.dumps((NOW + timedelta(days=1)).date().isoformat())


def test_pruner_restart_same_day_skips_via_settings(tmp_path: Path, clock: VirtualClock) -> None:
    path = tmp_path / "backstop.sqlite"
    first = open_database(path)
    migrate(first)
    try:
        seed_global_events(first, GLOBAL_EVENTS_KEEP)
        GlobalEventsPruner(first, clock).run_once()
    finally:
        first.close()
    reopened = open_database(path)
    try:
        assert GlobalEventsPruner(reopened, clock).run_once() is None
        assert len(core_event_payloads(reopened, GLOBAL_EVENTS_PRUNED_EVENT)) == 1
    finally:
        reopened.close()


@pytest.mark.parametrize("raw_value", ['"not-a-date"', "123", "null", "{"])
def test_pruner_treats_bad_date_value_as_never_pruned(
    database: sqlite3.Connection, clock: VirtualClock, raw_value: str
) -> None:
    seed_global_events(database, GLOBAL_EVENTS_KEEP + 1)
    database.execute(
        "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
        (GLOBAL_EVENTS_PRUNED_ON_KEY, raw_value, NOW.isoformat()),
    )
    pruner = GlobalEventsPruner(database, clock)
    assert pruner.run_once() == PruneOutcome(deleted=1, retained=GLOBAL_EVENTS_KEEP)
    assert pruned_on_value(database) == json.dumps(NOW.date().isoformat())


class _StubSupervisor:
    """失败路径专用的最小 Supervisor：只计数 tick。"""

    def __init__(self) -> None:
        self.ticks = 0

    def tick(self) -> None:
        self.ticks += 1

    def join_executors(
        self,
        timeout_seconds: float,
        *,
        abort_grace_seconds: float = 0.0,
    ) -> None:
        return None

    @property
    def is_disk_critical(self) -> bool:
        return False


class _RecordingLogger:
    """只留 error 行的记录器；断言维护失败进了日志。"""

    def __init__(self) -> None:
        self.errors: list[dict[str, Any]] = []

    def debug(self, fields: Mapping[str, Any]) -> None:
        return None

    def info(self, fields: Mapping[str, Any]) -> None:
        return None

    def warn(self, fields: Mapping[str, Any]) -> None:
        return None

    def error(self, fields: Mapping[str, Any]) -> None:
        self.errors.append(dict(fields))


def test_serve_loop_survives_prune_failure_and_keeps_ticking(
    tmp_path: Path, clock: VirtualClock
) -> None:
    connection = open_database(tmp_path / "backstop.sqlite")
    migrate(connection)
    broken = open_database(tmp_path / "broken.sqlite")
    broken.close()
    recorder = _RecordingLogger()
    supervisor = _StubSupervisor()
    try:
        loop = ServeLoop(
            ServeLoopParts(
                cast(Supervisor, supervisor),
                JobRunService(connection, clock),
                HeartbeatWriter(
                    path=tmp_path / "run" / "heartbeat.json",
                    started_at=NOW,
                    pid=1,
                    version="dev",
                ),
                ServeOptions(clock=clock, max_ticks=2, tick_interval_seconds=0.0, log=recorder),
                pruner=GlobalEventsPruner(broken, clock),
            )
        )
        assert loop.run() == 0
        assert supervisor.ticks == 2
        assert recorder.errors
        assert recorder.errors[0]["event"] == "maintenance.global_events_prune_failed"
        # 失败不落闸门键，重启或下个 tick 还会补试
        assert pruned_on_value(connection) is None
    finally:
        connection.close()


def test_run_serve_executes_prune_once_and_survives_restart(tmp_path: Path) -> None:
    isolate_serve_port(tmp_path)
    options = ServeOptions(
        mutex_name=unique_mutex_name("serve-events-maintenance"),
        clock=VirtualClock(NOW),
        max_ticks=1,
        tick_interval_seconds=0.0,
        register_tasks=False,
        run_timesync=False,
        registry_get=lambda _key, _name: "0",
        disk_free=lambda: _STABLE_DISK_FREE,
    )
    assert run_serve(tmp_path, options) == 0
    reader = open_database(tmp_path / "backstop.sqlite")
    try:
        assert pruned_on_value(reader) == json.dumps(NOW.date().isoformat())
        assert core_event_payloads(reader, GLOBAL_EVENTS_PRUNED_EVENT) == [
            {"event": GLOBAL_EVENTS_PRUNED_EVENT, "detail": {"deleted": 0, "retained": 1}}
        ]
    finally:
        reader.close()
    assert run_serve(tmp_path, options) == 0
    reader = open_database(tmp_path / "backstop.sqlite")
    try:
        assert len(core_event_payloads(reader, GLOBAL_EVENTS_PRUNED_EVENT)) == 1
    finally:
        reader.close()


def test_stream_resumes_with_reset_when_history_pruned(tmp_path: Path, clock: VirtualClock) -> None:
    path = tmp_path / "backstop.sqlite"
    writer = open_database(path)
    migrate(writer)
    try:
        seed_global_events(writer, GLOBAL_EVENTS_KEEP + 1)
        EventLog(writer).prune_global()
        stop = threading.Event()
        frames = stream_frames(
            path,
            StreamOptions(
                clock=clock,
                stop=stop,
                last_event_id="g:1",
                poll_interval_seconds=5.0,
                heartbeat_interval_seconds=5.0,
            ),
        )
        try:
            assert b"event: heartbeat" in next(frames)
            assert b"event: reset" in next(frames)
        finally:
            stop.set()
    finally:
        writer.close()


def test_stream_resumes_inside_window_after_prune(tmp_path: Path, clock: VirtualClock) -> None:
    path = tmp_path / "backstop.sqlite"
    writer = open_database(path)
    migrate(writer)
    try:
        seed_global_events(writer, GLOBAL_EVENTS_KEEP + 1)
        EventLog(writer).prune_global()
        stop = threading.Event()
        frames = stream_frames(
            path,
            StreamOptions(
                clock=clock,
                stop=stop,
                last_event_id="g:2",
                poll_interval_seconds=5.0,
                heartbeat_interval_seconds=5.0,
            ),
        )
        try:
            assert b"event: heartbeat" in next(frames)
            assert b"id: g:3" in next(frames)
        finally:
            stop.set()
    finally:
        writer.close()


def _notify_service(
    database: sqlite3.Connection, clock: VirtualClock, stub: StubChannel
) -> NotifyService:
    return NotifyService(
        database,
        clock,
        data_root=Path("data"),
        options=NotifyOptions(
            settings_reader=lambda: dict(ENABLED),
            channel_factory=lambda config: stub,
            wait=lambda seconds: None,
        ),
    )


def test_notify_running_service_continues_after_prune_without_repush(
    database: sqlite3.Connection, clock: VirtualClock, stub: StubChannel
) -> None:
    seed_global_events(database, GLOBAL_EVENTS_KEEP)
    service = _notify_service(database, clock, stub)
    try:
        # 游标停在第 1000 条；下一条触发事件随后被清理窗口吞掉
        EventLog(database).append_global(
            EventType.HOST_EVENT,
            {"event": WATCHDOG_GAVE_UP_EVENT, "detail": "清理前未读"},
            at=NOW,
        )
        seed_global_events(database, 1200)
        EventLog(database).prune_global()
        minimum = min_global_seq(database)
        assert minimum is not None and minimum > GLOBAL_EVENTS_KEEP
        EventLog(database).append_global(
            EventType.HOST_EVENT,
            {"event": WATCHDOG_GAVE_UP_EVENT, "detail": "清理后新事件"},
            at=NOW,
        )
        assert record_outcomes_within(service, lambda: len(stub.sent) == 1)
        assert [message.title for message in stub.sent] == ["看门狗停手"]
    finally:
        service.close()


def test_notify_restarted_service_does_not_repush_history(
    database: sqlite3.Connection, clock: VirtualClock, stub: StubChannel
) -> None:
    seed_global_events(database, GLOBAL_EVENTS_KEEP)
    EventLog(database).append_global(
        EventType.HOST_EVENT,
        {"event": WATCHDOG_GAVE_UP_EVENT, "detail": "历史停手"},
        at=NOW,
    )
    seed_global_events(database, 100)
    EventLog(database).prune_global()
    assert min_global_seq(database) == 102
    service = _notify_service(database, clock, stub)
    try:
        service.poll()
        service.poll()
        assert stub.sent == []
    finally:
        service.close()
