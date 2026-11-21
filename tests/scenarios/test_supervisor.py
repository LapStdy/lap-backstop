"""场景：核心 supervisor 的启动扫描、租约、保温与队列推进。"""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

from contracts import EnvironmentState, RunState
from core.clock import VirtualClock
from core.environments.service import EnvironmentService
from core.jobs.run_service import JobRunService
from core.plugins.rpc_host import RpcPluginHost
from core.resources.service import LeaseService
from core.scheduler.scan import ROW_INVALID_EVENT
from core.supervisor import Supervisor
from core.worker.run_progress import RunProgressRegistry
from storage.repositories.environments import EnvironmentRepository
from storage.repositories.resources import ResourceRepository, ResourceSpec
from tests.scenarios.supervisor_scenario_support import (
    _STABLE_DISK_FREE,
    ENV_ID,
    T0,
    TEMPLATE_ID,
    RunOverrides,
    insert_template,
    make_registry,
    prepare_run,
    supervisor_for,
)
from tests.supervisor_support import tick_and_settle

SCHEDULE_ID = "schedule-1"


def insert_schedule(connection: sqlite3.Connection, *, keep_warm_minutes: int) -> None:
    connection.execute(
        "INSERT INTO schedules (id, name, kind, expr, at, timezone, catch_up, window_minutes, "
        "coalesce, priority, deadline_minutes, preheat_minutes, keep_warm_minutes, "
        "job_template_id, enabled, next_run_at, created_at, updated_at) "
        "VALUES (?, '每小时', 'interval', '60', NULL, 'UTC', 'run_once', 120, 1, 0, 180, 0, ?, ?, "
        "0, NULL, ?, ?)",
        (SCHEDULE_ID, keep_warm_minutes, TEMPLATE_ID, T0.isoformat(), T0.isoformat()),
    )


def insert_bad_cron_schedule(connection: sqlite3.Connection) -> None:
    """插入一条无法还原成调度语义的启用 cron 行：表达式少一个字段。"""
    connection.execute(
        "INSERT INTO schedules (id, name, kind, expr, at, timezone, catch_up, window_minutes, "
        "coalesce, priority, deadline_minutes, preheat_minutes, keep_warm_minutes, "
        "job_template_id, enabled, next_run_at, created_at, updated_at) "
        "VALUES (?, '坏行', 'cron', '0 3 * *', NULL, 'UTC', 'run_once', 120, 1, 0, 180, 0, 0, "
        "?, 1, ?, ?, ?)",
        (
            SCHEDULE_ID,
            TEMPLATE_ID,
            (T0 + timedelta(hours=1)).isoformat(),
            T0.isoformat(),
            T0.isoformat(),
        ),
    )


def row_invalid_events(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    """events_global 里 scheduler.row_invalid 的载荷行，按写入顺序。"""
    rows = connection.execute(
        "SELECT payload FROM events_global WHERE type = 'core.event' ORDER BY seq"
    ).fetchall()
    payloads = [json.loads(row[0]) for row in rows]
    return [payload["payload"] for payload in payloads if payload["event"] == ROW_INVALID_EVENT]


def test_expired_lease_moves_run_to_recovering(
    supervisor_env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    connection, clock, runs, data_root = supervisor_env
    insert_template(connection)
    run_id = prepare_run(connection, runs)
    runs.enqueue(run_id)
    ResourceRepository(connection).ensure(
        ENV_ID, ResourceSpec(resource_type="environment", name=ENV_ID)
    )
    leases = LeaseService(connection, clock)
    leases.acquire(run_id, (ENV_ID,), ttl=timedelta(minutes=10))
    runs.transition(run_id, RunState.PREPARING)
    supervisor = supervisor_for(connection, clock, data_root)
    clock.advance(timedelta(minutes=11))
    tick_and_settle(supervisor)
    record = runs.get(run_id)
    assert record.state is RunState.RECOVERING
    assert record.error_code == "E_RESOURCE_LEASE_LOST"
    assert record.attempt == 1
    assert leases.active_for_run(run_id) == ()


def test_cleaning_run_holds_lease_across_renewal_ticks(
    supervisor_env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    """docs/09：租约一直持有到 cleanup 完成；cleaning 中的长清理靠周期续租保住。"""
    connection, clock, runs, data_root = supervisor_env
    insert_template(connection)
    run_id = prepare_run(connection, runs)
    runs.enqueue(run_id)
    ResourceRepository(connection).ensure(
        ENV_ID, ResourceSpec(resource_type="environment", name=ENV_ID)
    )
    leases = LeaseService(connection, clock)
    leases.acquire(run_id, (ENV_ID,), ttl=timedelta(minutes=10))
    runs.transition(run_id, RunState.PREPARING)
    runs.transition(run_id, RunState.EXECUTING)
    runs.transition(run_id, RunState.CLEANING)
    # 清理中的执行线程按节律刷新推进证据：续租判据据此认定它还活着。
    progress = RunProgressRegistry()
    progress.touch(run_id, T0)
    supervisor = Supervisor(
        connection,
        clock,
        make_registry(),
        data_root=data_root,
        disk_free=lambda: _STABLE_DISK_FREE,
        progress=progress,
    )
    for _ in range(11):
        clock.advance(timedelta(minutes=1))
        progress.touch(run_id, clock.utc_now())
        tick_and_settle(supervisor)
    assert runs.get(run_id).state is RunState.CLEANING
    assert len(leases.active_for_run(run_id)) == 1


def test_expired_warm_window_closes_environment(
    supervisor_env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    connection, clock, _runs, data_root = supervisor_env
    insert_template(connection)
    repository = EnvironmentRepository(connection)
    repository.ensure(ENV_ID, provider_id="fake", name=ENV_ID)
    repository.set_state(ENV_ID, EnvironmentState.READY, at=T0, detail={"action": "test"})
    repository.set_warm_until(ENV_ID, T0 - timedelta(minutes=1))
    tick_and_settle(supervisor_for(connection, clock, data_root))
    record = EnvironmentService(connection, clock).get(ENV_ID)
    assert record.state is EnvironmentState.OFF
    assert record.warm_until is None


def test_dispatch_passes_schedule_keep_warm_to_executor(
    supervisor_env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    connection, clock, runs, data_root = supervisor_env
    insert_template(connection)
    insert_schedule(connection, keep_warm_minutes=30)
    run_id = prepare_run(connection, runs, RunOverrides(schedule_id=SCHEDULE_ID))
    runs.enqueue(run_id)
    tick_and_settle(supervisor_for(connection, clock, data_root))
    assert runs.get(run_id).state is RunState.SUCCEEDED
    environment = EnvironmentService(connection, clock).get(ENV_ID)
    assert environment.state is EnvironmentState.READY
    assert environment.warm_until == T0 + timedelta(minutes=30)


def test_startup_marks_orphan_executing_run_unknown(
    supervisor_env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    connection, clock, runs, data_root = supervisor_env
    insert_template(connection)
    run_id = prepare_run(connection, runs)
    runs.enqueue(run_id)
    ResourceRepository(connection).ensure(
        ENV_ID, ResourceSpec(resource_type="environment", name=ENV_ID)
    )
    leases = LeaseService(connection, clock)
    leases.acquire(run_id, (ENV_ID,))
    runs.transition(run_id, RunState.PREPARING)
    runs.transition(run_id, RunState.EXECUTING)
    supervisor_for(connection, clock, data_root).startup()
    assert runs.get(run_id).state is RunState.UNKNOWN
    assert leases.active_for_run(run_id) == ()


def test_tick_fails_overdue_run(
    supervisor_env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    connection, clock, runs, data_root = supervisor_env
    insert_template(connection)
    run_id = prepare_run(connection, runs, RunOverrides(deadline_at=T0 + timedelta(minutes=1)))
    runs.enqueue(run_id)
    supervisor = supervisor_for(connection, clock, data_root)
    clock.advance(timedelta(minutes=2))
    tick_and_settle(supervisor)
    record = runs.get(run_id)
    assert record.state is RunState.FAILED
    assert record.error_code == "E_DEADLINE"


def test_dispatch_uses_rpc_registry(
    supervisor_env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    """supervisor 拿到 RPC 能力表时，一次 tick 就能把运行推到终态。"""
    connection, clock, runs, data_root = supervisor_env
    insert_template(connection)
    run_id = prepare_run(connection, runs)
    runs.enqueue(run_id)
    plugins_root = Path(__file__).resolve().parents[2] / "plugins"
    with RpcPluginHost(plugins_root, ["fake"]) as host:
        supervisor = Supervisor(
            connection,
            clock,
            host.registry,
            data_root=data_root,
            disk_free=lambda: _STABLE_DISK_FREE,
        )
        tick_and_settle(supervisor)
        assert runs.get(run_id).state is RunState.SUCCEEDED
        assert host.channels["fake"].pid is not None


def test_supervisor_tick_emits_global_event_for_invalid_row(
    supervisor_env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    """真 Supervisor：坏调度行不把 tick 打崩，core.event 按边沿记一次。"""
    connection, clock, _runs, data_root = supervisor_env
    insert_template(connection)
    insert_bad_cron_schedule(connection)
    supervisor_for(connection, clock, data_root).tick()
    events = row_invalid_events(connection)
    assert len(events) == 1
    assert events[0]["schedule_id"] == SCHEDULE_ID
    assert events[0]["error_type"] == "ScheduleError"
    assert events[0]["error_code"] == "E_CONFIG"
    assert events[0]["error"]


def test_dispatch_survives_unreadable_schedule_row(
    supervisor_env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    """待派发运行的调度行读不出：运行照常派发到 succeeded，事件按边沿记一次。"""
    connection, clock, runs, data_root = supervisor_env
    insert_template(connection)
    insert_schedule(connection, keep_warm_minutes=30)
    connection.execute(
        "UPDATE schedules SET created_at = 'not-a-time' WHERE id = ?", (SCHEDULE_ID,)
    )
    run_id = prepare_run(connection, runs, RunOverrides(schedule_id=SCHEDULE_ID))
    runs.enqueue(run_id)
    tick_and_settle(supervisor_for(connection, clock, data_root))
    assert runs.get(run_id).state is RunState.SUCCEEDED
    events = row_invalid_events(connection)
    assert len(events) == 1
    assert events[0]["schedule_id"] == SCHEDULE_ID
