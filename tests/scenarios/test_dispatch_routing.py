"""场景：多插件接入时的派发路由——降级让位、全降级停派、恢复后重新参与。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from contracts import Logger, RunState
from core.clock import VirtualClock
from core.jobs.run_service import JobRunService
from core.plugins.registry import PluginCapabilities, PluginRegistry
from core.supervisor import Supervisor
from core.supervisor_routing import ALL_DEGRADED_CODE, ROUTE_ALL_DEGRADED_EVENT, ROUTE_SKIPPED_EVENT
from plugins.fake.plugin import FakeEnvironmentProvider, FakeScriptAdapter, FakeVerifier
from storage import migrate, open_database
from storage.repositories.job_runs import NewRun
from storage.repositories.leases import LeaseRow
from tests.supervisor_support import tick_and_settle

T0 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
STABLE_DISK_FREE = 100 * 1024**3
REASON_A = "连续 3 次失败（启动超时）"
REASON_B = "连续 3 次失败（调用中退出）"
DISPATCH_SKIPPED_BUSY_EVENT = "dispatch.candidate_skipped_busy"


class _RecordingLog:
    """记录结构化日志调用；断言派发让位候选的 info 留痕。"""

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


def _insert_template(
    connection: sqlite3.Connection,
    *,
    suffix: str,
    plugin_id: str,
    environment_id: str | None = None,
) -> None:
    connection.execute(
        "INSERT INTO job_templates (id, name, plugin_id, environment_id, config, "
        "config_schema_version, verification_policy, recovery_policy, enabled, "
        "created_at, updated_at) VALUES (?, '日常', ?, ?, ?, '1', ?, '{}', 1, ?, ?)",
        (
            f"template-{suffix}",
            plugin_id,
            f"env-{suffix}" if environment_id is None else environment_id,
            json.dumps({"scenario": "instant"}),
            json.dumps(
                {
                    "id": f"policy-{suffix}",
                    "verifier_plugin_id": plugin_id,
                    "required_evidence": ["log"],
                    "params": {},
                }
            ),
            T0.isoformat(),
            T0.isoformat(),
        ),
    )


def _two_plugin_registry(reasons: dict[str, str]) -> PluginRegistry:
    registry = PluginRegistry(degradation=reasons.get)
    for suffix in ("a", "b"):
        registry.register(
            PluginCapabilities(
                plugin_id=f"fake-{suffix}",
                environment=FakeEnvironmentProvider(),
                script=FakeScriptAdapter(),
                verifier=FakeVerifier(),
            )
        )
    return registry


def _enqueue_run(runs: JobRunService, *, suffix: str, created_at: datetime = T0) -> str:
    record, _ = runs.create_scheduled(
        NewRun(
            template_id=f"template-{suffix}",
            schedule_id=None,
            scheduled_at=None,
            created_at=created_at,
            idempotency_key=f"run-key-{suffix}",
            priority=0,
            deadline_at=None,
        )
    )
    runs.enqueue(record.id)
    return record.id


def _waiting_run_holding_lease(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, dict[str, str]],
    *,
    suffix: str,
    scheduled_at: datetime,
) -> str:
    """造一个到点前 waiting 且持有环境租约的运行：派发一轮进入预热等待。"""
    connection, clock, runs, reasons = env
    _insert_template(connection, suffix=suffix, plugin_id=f"fake-{suffix}")
    record, _ = runs.create_scheduled(
        NewRun(
            template_id=f"template-{suffix}",
            schedule_id=None,
            scheduled_at=scheduled_at,
            created_at=T0,
            idempotency_key=f"run-key-{suffix}",
            priority=0,
            deadline_at=None,
        )
    )
    runs.enqueue(record.id)
    tick_and_settle(_supervisor(connection, clock, reasons))
    return record.id


def _global_events(connection: sqlite3.Connection) -> list[tuple[str, dict[str, object]]]:
    rows = connection.execute("SELECT payload FROM events_global ORDER BY seq").fetchall()
    events: list[tuple[str, dict[str, object]]] = []
    for (payload,) in rows:
        fields = json.loads(payload)
        if isinstance(fields, dict) and "event" in fields:
            events.append((str(fields["event"]), fields))
    return events


@pytest.fixture
def env(
    tmp_path: Path,
) -> Iterator[tuple[sqlite3.Connection, VirtualClock, JobRunService, dict[str, str]]]:
    connection = open_database(tmp_path / "state.db")
    migrate(connection)
    clock = VirtualClock(T0)
    reasons: dict[str, str] = {}
    try:
        yield connection, clock, JobRunService(connection, clock), reasons
    finally:
        connection.close()


def _supervisor(
    connection: sqlite3.Connection,
    clock: VirtualClock,
    reasons: dict[str, str],
    *,
    log: Logger | None = None,
) -> Supervisor:
    return Supervisor(
        connection,
        clock,
        _two_plugin_registry(reasons),
        data_root=Path(connection.execute("PRAGMA database_list").fetchone()[2]).parent,
        disk_free=lambda: STABLE_DISK_FREE,
        log=log,
    )


def test_dispatch_routes_to_available_plugin_and_records_skip(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, dict[str, str]],
) -> None:
    """两插件其一降级：本轮派发未降级插件的运行，事件记录跳过原因。"""
    connection, clock, runs, reasons = env
    _insert_template(connection, suffix="a", plugin_id="fake-a")
    _insert_template(connection, suffix="b", plugin_id="fake-b")
    run_a = _enqueue_run(runs, suffix="a")
    run_b = _enqueue_run(runs, suffix="b")
    reasons["fake-a"] = REASON_A

    tick_and_settle(_supervisor(connection, clock, reasons))

    assert runs.get(run_b).state is RunState.SUCCEEDED
    assert runs.get(run_a).state is RunState.QUEUED
    skips = [fields for name, fields in _global_events(connection) if name == ROUTE_SKIPPED_EVENT]
    assert len(skips) == 1
    payload = skips[0]["payload"]
    assert isinstance(payload, dict)
    plugins = payload["plugins"]
    assert isinstance(plugins, list) and len(plugins) == 1
    assert plugins[0]["plugin_id"] == "fake-a"
    assert plugins[0]["run_id"] == run_a
    assert plugins[0]["reason"] == REASON_A
    assert payload["chosen_run_id"] == run_b
    assert payload["chosen_plugin_id"] == "fake-b"


def test_dispatch_without_any_available_plugin_records_all_degraded(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, dict[str, str]],
) -> None:
    """两插件全部降级：本轮不派发，事件带约定错误码与两条降级原因。"""
    connection, clock, runs, reasons = env
    _insert_template(connection, suffix="a", plugin_id="fake-a")
    _insert_template(connection, suffix="b", plugin_id="fake-b")
    run_a = _enqueue_run(runs, suffix="a")
    run_b = _enqueue_run(runs, suffix="b")
    reasons.update({"fake-a": REASON_A, "fake-b": REASON_B})

    tick_and_settle(_supervisor(connection, clock, reasons))

    assert runs.get(run_a).state is RunState.QUEUED
    assert runs.get(run_b).state is RunState.QUEUED
    blocks = [
        fields for name, fields in _global_events(connection) if name == ROUTE_ALL_DEGRADED_EVENT
    ]
    assert len(blocks) == 1
    payload = blocks[0]["payload"]
    assert isinstance(payload, dict)
    assert payload["error_code"] == ALL_DEGRADED_CODE
    plugins = payload["plugins"]
    assert isinstance(plugins, list)
    assert {item["plugin_id"]: item["reason"] for item in plugins} == {
        "fake-a": REASON_A,
        "fake-b": REASON_B,
    }


def test_recovered_plugin_rejoins_candidates_on_next_request(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, dict[str, str]],
) -> None:
    """插件在两次请求之间恢复：第二次派发重新参与候选，不被缓存挡住。"""
    connection, clock, runs, reasons = env
    _insert_template(connection, suffix="a", plugin_id="fake-a")
    _insert_template(connection, suffix="b", plugin_id="fake-b")
    run_a = _enqueue_run(runs, suffix="a")
    run_b = _enqueue_run(runs, suffix="b")
    supervisor = _supervisor(connection, clock, reasons)
    reasons["fake-a"] = REASON_A

    tick_and_settle(supervisor)
    assert runs.get(run_a).state is RunState.QUEUED

    reasons.pop("fake-a")
    tick_and_settle(supervisor)
    assert runs.get(run_a).state is RunState.SUCCEEDED
    assert runs.get(run_b).state is RunState.SUCCEEDED


def test_single_available_plugin_dispatches_without_route_events(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, dict[str, str]],
) -> None:
    """单插件未降级：行为与现状一致，不产生路由事件。"""
    connection, clock, runs, reasons = env
    _insert_template(connection, suffix="a", plugin_id="fake-a")
    run_a = _enqueue_run(runs, suffix="a")

    tick_and_settle(_supervisor(connection, clock, reasons))

    assert runs.get(run_a).state is RunState.SUCCEEDED
    assert _global_events(connection) == []


def _skipped_busy_entries(log: _RecordingLog) -> list[Mapping[str, Any]]:
    return [
        fields
        for level, fields in log.entries
        if level == "info" and fields.get("event") == DISPATCH_SKIPPED_BUSY_EVENT
    ]


def test_busy_candidate_does_not_block_other_dispatch(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, dict[str, str]],
) -> None:
    """同环境排队候选认租必失败：本轮让位，其它环境的排队运行照常派发。"""
    connection, clock, runs, reasons = env
    run_a = _waiting_run_holding_lease(env, suffix="a", scheduled_at=T0 + timedelta(minutes=10))
    _insert_template(connection, suffix="b", plugin_id="fake-b", environment_id="env-a")
    run_b = _enqueue_run(runs, suffix="b", created_at=T0 + timedelta(seconds=1))
    # 环境不同即可派发；插件复用已注册的 fake-b，注册表没有 fake-c。
    _insert_template(connection, suffix="c", plugin_id="fake-b", environment_id="env-c")
    run_c = _enqueue_run(runs, suffix="c", created_at=T0 + timedelta(seconds=2))

    tick_and_settle(_supervisor(connection, clock, reasons))

    assert runs.get(run_c).state is RunState.SUCCEEDED
    assert runs.get(run_b).state is RunState.QUEUED
    assert runs.get(run_a).state is RunState.WAITING


def test_skipped_busy_candidate_logs_once_and_keeps_state(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, dict[str, str]],
) -> None:
    """被让位的排队候选保持 queued、不落租约行，本轮恰记一条让位日志。"""
    connection, clock, runs, reasons = env
    log = _RecordingLog()
    _waiting_run_holding_lease(env, suffix="a", scheduled_at=T0 + timedelta(minutes=10))
    _insert_template(connection, suffix="b", plugin_id="fake-b", environment_id="env-a")
    run_b = _enqueue_run(runs, suffix="b", created_at=T0 + timedelta(seconds=1))

    tick_and_settle(_supervisor(connection, clock, reasons, log=log))

    assert runs.get(run_b).state is RunState.QUEUED
    leases = connection.execute(
        "SELECT id FROM resource_leases WHERE run_id = ?", (run_b,)
    ).fetchall()
    assert leases == []
    skips = _skipped_busy_entries(log)
    assert len(skips) == 1
    assert skips[0]["run_id"] == run_b
    assert skips[0]["environment_id"] == "env-a"


def test_due_waiting_dispatches_when_queued_busy_exists(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, dict[str, str]],
) -> None:
    """到点 waiting 且持租的运行优先推进：同环境排队候选本轮让位。"""
    connection, clock, runs, reasons = env
    run_a = _waiting_run_holding_lease(env, suffix="a", scheduled_at=T0 + timedelta(minutes=5))
    clock.advance(timedelta(minutes=9))
    _insert_template(connection, suffix="b", plugin_id="fake-b", environment_id="env-a")
    run_b = _enqueue_run(runs, suffix="b", created_at=T0 + timedelta(seconds=1))

    tick_and_settle(_supervisor(connection, clock, reasons))

    assert runs.get(run_a).state is RunState.SUCCEEDED
    assert runs.get(run_b).state is RunState.QUEUED


class _BrokenLeaseView:
    """预检故障注入：租约查询按数据库故障抛错。"""

    def active(self) -> tuple[LeaseRow, ...]:
        raise sqlite3.OperationalError("预检故障注入")


def test_dispatch_lease_check_failure_falls_back_to_existing_behavior(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """租约预检查询故障：不排除候选，照旧派发并按执行器认租失败收尾。"""
    connection, clock, runs, reasons = env
    log = _RecordingLog()
    _waiting_run_holding_lease(env, suffix="a", scheduled_at=T0 + timedelta(minutes=10))
    _insert_template(connection, suffix="b", plugin_id="fake-b", environment_id="env-a")
    run_b = _enqueue_run(runs, suffix="b", created_at=T0 + timedelta(seconds=1))
    supervisor = _supervisor(connection, clock, reasons, log=log)
    monkeypatch.setattr(supervisor, "_leases", _BrokenLeaseView())

    tick_and_settle(supervisor)

    assert runs.get(run_b).state is RunState.QUEUED
    assert _skipped_busy_entries(log) == []
    busy = [
        fields
        for level, fields in log.entries
        if level == "info" and fields.get("event") == "supervisor.resource_busy"
    ]
    assert len(busy) == 1
    assert busy[0]["run_id"] == run_b
