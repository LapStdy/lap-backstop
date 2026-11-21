"""场景：推进者失联后运行的有界回收（docs/09 资源租约）。

证据登记由测试直接驱动：touch 模拟执行线程刷新，停 touch 模拟推进者失联；
时钟全部虚拟，时序判据用真实默认值（TTL 600 秒、续租节律 60 秒、恢复延迟 60 秒）。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from contracts import RunState
from core.clock import VirtualClock
from core.jobs.run_service import JobRunService
from core.logging import JsonLineLogger
from core.plugins.registry import PluginCapabilities, PluginRegistry
from core.resources.service import LeaseService
from core.supervisor import Supervisor
from core.worker.run_progress import RunProgressRegistry
from plugins.fake.plugin import FakeEnvironmentProvider, FakeScriptAdapter, FakeVerifier
from storage import migrate, open_database
from storage.repositories.job_runs import NewRun
from storage.repositories.resources import ResourceRepository, ResourceSpec

T0 = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)

_STABLE_DISK_FREE = 100 * 1024**3
TEMPLATE_ID = "template-1"
ENV_ID = "env-1"
# 续租证据阈值取 [leases].default_ttl_seconds；循环按续租节律 60 秒逐轮 tick。
GRACE = timedelta(minutes=10)
RECOVER_DELAY = timedelta(minutes=1)


def insert_template(
    connection: sqlite3.Connection,
    recovery: dict[str, object] | None = None,
) -> None:
    connection.execute(
        "INSERT INTO job_templates (id, name, plugin_id, environment_id, config, "
        "config_schema_version, verification_policy, recovery_policy, enabled, "
        "created_at, updated_at) VALUES (?, '日常', 'fake', ?, ?, '1', ?, ?, 1, ?, ?)",
        (
            TEMPLATE_ID,
            ENV_ID,
            json.dumps({"scenario": "instant"}),
            json.dumps(
                {
                    "id": "fake-policy",
                    "verifier_plugin_id": "fake",
                    "required_evidence": ["log"],
                    "params": {},
                }
            ),
            json.dumps(recovery or {}),
            T0.isoformat(),
            T0.isoformat(),
        ),
    )


def make_registry() -> PluginRegistry:
    registry = PluginRegistry()
    registry.register(
        PluginCapabilities(
            plugin_id="fake",
            environment=FakeEnvironmentProvider(),
            script=FakeScriptAdapter(),
            verifier=FakeVerifier(),
        )
    )
    return registry


@pytest.fixture
def env(
    tmp_path: Path,
) -> Iterator[tuple[sqlite3.Connection, VirtualClock, JobRunService, Path]]:
    connection = open_database(tmp_path / "state.db")
    migrate(connection)
    clock = VirtualClock(T0)
    try:
        yield connection, clock, JobRunService(connection, clock), tmp_path
    finally:
        connection.close()


def make_supervisor(
    connection: sqlite3.Connection,
    clock: VirtualClock,
    data_root: Path,
    progress: RunProgressRegistry,
) -> Supervisor:
    return Supervisor(
        connection,
        clock,
        make_registry(),
        data_root=data_root,
        disk_free=lambda: _STABLE_DISK_FREE,
        progress=progress,
    )


def prepare_run(
    connection: sqlite3.Connection,
    runs: JobRunService,
    *,
    key: str,
    scheduled_at: datetime = T0,
) -> str:
    insert_template(connection)
    record, _ = runs.create_scheduled(
        NewRun(
            template_id=TEMPLATE_ID,
            schedule_id=None,
            scheduled_at=scheduled_at,
            created_at=T0,
            idempotency_key=key,
            priority=0,
            deadline_at=None,
        )
    )
    runs.enqueue(record.id)
    return record.id


def executing_run_with_lease(
    connection: sqlite3.Connection,
    clock: VirtualClock,
    *,
    key: str,
    recovery: dict[str, object] | None = None,
) -> str:
    """构造持租的 executing 运行：无执行线程，证据由测试按场景补写。"""
    runs = JobRunService(connection, clock)
    insert_template(connection, recovery)
    record, _ = runs.create_scheduled(
        NewRun(
            template_id=TEMPLATE_ID,
            schedule_id=None,
            scheduled_at=T0,
            created_at=T0,
            idempotency_key=key,
            priority=0,
            deadline_at=None,
        )
    )
    runs.enqueue(record.id)
    ResourceRepository(connection).ensure(
        ENV_ID, ResourceSpec(resource_type="environment", name=ENV_ID)
    )
    LeaseService(connection, clock).acquire(record.id, (ENV_ID,))
    runs.transition(record.id, RunState.PREPARING)
    runs.transition(record.id, RunState.EXECUTING)
    return record.id


def lease_row(connection: sqlite3.Connection, run_id: str) -> tuple[str, datetime] | None:
    row = connection.execute(
        "SELECT state, expires_at FROM resource_leases WHERE run_id = ?", (run_id,)
    ).fetchone()
    if row is None:
        return None
    return str(row["state"]), datetime.fromisoformat(str(row["expires_at"]))


def advance_minutes(
    clock: VirtualClock,
    supervisor: Supervisor,
    *,
    to_minute: int,
    refresh: Callable[[], None] | None = None,
) -> None:
    """把时钟逐分钟推到第 to_minute 分钟，每分钟 tick 一轮；可选逐轮刷新证据。"""
    for step in range(to_minute + 1):
        moment = T0 + timedelta(minutes=step)
        if moment <= clock.utc_now():
            continue
        clock.jump_to(moment)
        if refresh is not None:
            refresh()
        supervisor.tick()


def test_renew_skipped_when_progress_stale(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    """证据停在 T0：T0+600 秒的 tick 还续得动，T0+660 秒起续租跳过、到期不再推后。"""
    connection, clock, runs, data_root = env
    progress = RunProgressRegistry()
    run_id = executing_run_with_lease(connection, clock, key="stale")
    progress.touch(run_id, T0)
    supervisor = make_supervisor(connection, clock, data_root, progress)

    advance_minutes(clock, supervisor, to_minute=10)
    assert lease_row(connection, run_id) == ("leased", T0 + GRACE * 2)

    advance_minutes(clock, supervisor, to_minute=11)
    # 证据年龄 660 秒已超阈值：续租跳过，expires_at 停在最后一次成功续租值。
    assert lease_row(connection, run_id) == ("leased", T0 + GRACE * 2)
    assert runs.get(run_id).state is RunState.EXECUTING


def test_renew_holds_expiry_while_progress_fresh(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    """证据逐轮刷新：每个 tick 到期都严格推后一个 TTL，运行不被回收。"""
    connection, clock, runs, data_root = env
    progress = RunProgressRegistry()
    run_id = executing_run_with_lease(connection, clock, key="fresh")
    progress.touch(run_id, T0)
    supervisor = make_supervisor(connection, clock, data_root, progress)

    for step in range(12):
        clock.jump_to(T0 + timedelta(minutes=step))
        progress.touch(run_id, clock.utc_now())
        supervisor.tick()
        assert lease_row(connection, run_id) == ("leased", T0 + GRACE + timedelta(minutes=step))
    assert runs.get(run_id).state is RunState.EXECUTING


def test_stale_progress_lease_expires_to_recovering(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    """证据停更后最迟 2×TTL：租约 released、运行 recovering，事件沿用既有口径。"""
    connection, clock, runs, data_root = env
    progress = RunProgressRegistry()
    run_id = executing_run_with_lease(connection, clock, key="reclaim")
    progress.touch(run_id, T0)
    supervisor = make_supervisor(connection, clock, data_root, progress)

    advance_minutes(clock, supervisor, to_minute=20)

    record = runs.get(run_id)
    assert record.state is RunState.RECOVERING
    assert record.error_code == "E_RESOURCE_LEASE_LOST"
    assert record.detail["retry_at"] == (T0 + timedelta(minutes=21)).isoformat()
    assert LeaseService(connection, clock).active_for_run(run_id) == ()
    lease_state = lease_row(connection, run_id)
    assert lease_state is not None and lease_state[0] == "released"
    released = [
        event
        for event in runs.events(run_id)
        if event.type == "resource.released" and event.payload.get("reason") == "expired"
    ]
    assert len(released) == 1
    core_events = connection.execute(
        "SELECT payload FROM events_global WHERE type = 'core.event'"
    ).fetchall()
    assert any("core.lease_expired" in str(row["payload"]) for row in core_events)


def test_exhausted_budget_marks_failed_with_lease_lost(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    """恢复预算耗尽：证据停更触发的回收按既有口径落 failed 与 E_RESOURCE_LEASE_LOST。"""
    connection, clock, runs, data_root = env
    progress = RunProgressRegistry()
    run_id = executing_run_with_lease(
        connection, clock, key="exhausted", recovery={"max_attempts": 1}
    )
    progress.touch(run_id, T0)
    supervisor = make_supervisor(connection, clock, data_root, progress)

    advance_minutes(clock, supervisor, to_minute=20)

    record = runs.get(run_id)
    assert record.state is RunState.FAILED
    assert record.error_code == "E_RESOURCE_LEASE_LOST"
    assert LeaseService(connection, clock).active_for_run(run_id) == ()


def test_waiting_run_keeps_renewing_without_executor(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    """waiting 运行没有执行线程：跨多个 TTL 的 tick 照旧续租，不被判失活。"""
    connection, clock, runs, data_root = env
    progress = RunProgressRegistry()
    run_id = prepare_run(connection, runs, key="waiting", scheduled_at=T0 + timedelta(minutes=30))
    runs.transition(run_id, RunState.PREPARING)
    runs.transition(run_id, RunState.WAITING)
    ResourceRepository(connection).ensure(
        ENV_ID, ResourceSpec(resource_type="environment", name=ENV_ID)
    )
    LeaseService(connection, clock).acquire(run_id, (ENV_ID,))
    supervisor = make_supervisor(connection, clock, data_root, progress)

    advance_minutes(clock, supervisor, to_minute=11)

    assert runs.get(run_id).state is RunState.WAITING
    assert lease_row(connection, run_id) == ("leased", T0 + GRACE + timedelta(minutes=11))


def test_fresh_executing_run_is_not_reclaimed(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    """证据每轮刷新、推进 2×TTL 以上：运行仍 executing、租约仍活跃。"""
    connection, clock, runs, data_root = env
    progress = RunProgressRegistry()
    run_id = executing_run_with_lease(connection, clock, key="alive")
    progress.touch(run_id, T0)
    supervisor = make_supervisor(connection, clock, data_root, progress)

    advance_minutes(
        clock,
        supervisor,
        to_minute=21,
        refresh=lambda: progress.touch(run_id, clock.utc_now()),
    )

    assert runs.get(run_id).state is RunState.EXECUTING
    assert lease_row(connection, run_id) == ("leased", T0 + GRACE + timedelta(minutes=21))


def test_skip_writes_renew_skipped_log(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
    tmp_path: Path,
) -> None:
    """跳过续租记一条固定键的日志：event、run_id、evidence_age_s。"""
    connection, clock, _runs, data_root = env
    progress = RunProgressRegistry()
    run_id = executing_run_with_lease(connection, clock, key="skipped")
    progress.touch(run_id, T0)
    log_path = tmp_path / "logs" / "core.jsonl"
    supervisor = Supervisor(
        connection,
        clock,
        make_registry(),
        data_root=data_root,
        log=JsonLineLogger(log_path),
        disk_free=lambda: _STABLE_DISK_FREE,
        progress=progress,
    )

    advance_minutes(clock, supervisor, to_minute=11)

    entries = [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    skips = [entry for entry in entries if entry.get("event") == "supervisor.lease_renew_skipped"]
    assert len(skips) == 1
    assert skips[0]["run_id"] == run_id
    assert skips[0]["evidence_age_s"] == 660.0
