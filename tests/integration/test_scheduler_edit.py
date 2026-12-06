"""调度编辑语义：PUT 改发生点字段让 next_run_at 失效重算，扫描写前让位（docs/09）。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.api.app import ApiApp
from core.api.store import TOKEN_KEY, put_settings
from core.api.wire import ApiRequest, ApiResponse
from core.clock import VirtualClock
from core.jobs.run_service import JobRunService
from core.scheduler.scan import ScheduleScanner
from storage import migrate, open_database
from storage.repositories.schedules import (
    RowDecodeFailure,
    ScheduleRepository,
    ScheduleRow,
)

T0 = datetime(2026, 10, 23, 0, 0, tzinfo=UTC)
TOKEN = "card129-token"
TEMPLATE_ID = "template-1"

Env = tuple[ApiApp, sqlite3.Connection, VirtualClock, ScheduleScanner, ScheduleRepository]


class _FrozenRows(ScheduleRepository):
    """tick 读入冻结快照的替身：读行用编辑前捕获的旧快照，其余查询走同一连接。"""

    def __init__(self, connection: sqlite3.Connection, rows: tuple[ScheduleRow, ...]) -> None:
        super().__init__(connection)
        self._rows = rows

    def enabled_with_failures(
        self,
    ) -> tuple[tuple[ScheduleRow, ...], tuple[RowDecodeFailure, ...]]:
        return self._rows, ()


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    """同一文件库上的 API 应用与扫描器：API 每请求自开连接，扫描器持长连接。"""
    database = tmp_path / "state.db"
    clock = VirtualClock(T0)
    connection = open_database(database)
    try:
        migrate(connection)
        put_settings(connection, {TOKEN_KEY: TOKEN}, at=T0)
        connection.execute(
            "INSERT INTO job_templates (id, name, plugin_id, environment_id, "
            "config_schema_version, verification_policy, recovery_policy, enabled, "
            "created_at, updated_at) VALUES (?, '日常', 'fake', 'env-1', '1', '{}', "
            "'{}', 1, ?, ?)",
            (TEMPLATE_ID, T0.isoformat(), T0.isoformat()),
        )
        connection.commit()
        yield (
            ApiApp(database, clock=clock),
            connection,
            clock,
            ScheduleScanner(connection, clock, JobRunService(connection, clock)),
            ScheduleRepository(connection),
        )
    finally:
        connection.close()


def call(
    app: ApiApp,
    method: str,
    path: str,
    body: dict[str, object] | None = None,
) -> ApiResponse:
    """进程内直调 API 应用。"""
    headers = {"authorization": f"Bearer {TOKEN}"}
    payload = b"" if body is None else json.dumps(body).encode("utf-8")
    return app.handle(ApiRequest(method, path, {}, headers, payload))


def body_of(response: ApiResponse) -> dict[str, Any]:
    assert isinstance(response.payload, dict)
    return response.payload


def create_interval_schedule(app: ApiApp, *, expr: int, preheat_minutes: int = 0) -> str:
    """经 API 新建 interval 调度并返回 id；created_at 落在当前虚拟时刻。"""
    response = call(
        app,
        "POST",
        "/api/v1/schedules",
        {
            "name": "每小时",
            "kind": "interval",
            "expr": expr,
            "job_template_id": TEMPLATE_ID,
            "timezone": "UTC",
            "preheat_minutes": preheat_minutes,
        },
    )
    assert response.status == 201
    schedule = body_of(response)["schedule"]
    assert isinstance(schedule, dict)
    return str(schedule["id"])


def read_next_run(connection: sqlite3.Connection, schedule_id: str) -> datetime | None:
    row = connection.execute(
        "SELECT next_run_at FROM schedules WHERE id = ?",
        (schedule_id,),
    ).fetchone()
    assert row is not None
    value = row[0]
    return None if value is None else datetime.fromisoformat(str(value))


def run_count(connection: sqlite3.Connection) -> int:
    row = connection.execute("SELECT count(*) FROM job_runs").fetchone()
    assert row is not None
    return int(row[0])


def test_put_interval_recomputes_next_run(env: Env) -> None:
    """改 expr 后 next_run_at 失效：应答为空，下一轮扫描按新节奏从编辑时刻算。"""
    app, connection, _clock, scanner, _repository = env
    schedule_id = create_interval_schedule(app, expr=60)
    scanner.tick(T0)
    assert read_next_run(connection, schedule_id) == T0 + timedelta(hours=1)
    updated = call(app, "PUT", f"/api/v1/schedules/{schedule_id}", {"expr": 5})
    assert updated.status == 200
    assert body_of(updated)["schedule"]["next_run_at"] is None
    scanner.tick(T0 + timedelta(seconds=1))
    assert read_next_run(connection, schedule_id) == T0 + timedelta(minutes=5)
    created = scanner.tick(T0 + timedelta(minutes=5))
    assert len(created) == 1
    assert created[0].scheduled_at == T0 + timedelta(minutes=5)


def test_put_at_kind_recomputes_next_run(env: Env) -> None:
    """改成 at 后 next_run_at 失效重算：一次性点不丢，到点建 run。"""
    app, connection, _clock, scanner, _repository = env
    schedule_id = create_interval_schedule(app, expr=60)
    scanner.tick(T0)
    assert read_next_run(connection, schedule_id) == T0 + timedelta(hours=1)
    at_point = T0 + timedelta(minutes=30)
    updated = call(
        app,
        "PUT",
        f"/api/v1/schedules/{schedule_id}",
        {"kind": "at", "at": at_point.isoformat()},
    )
    assert updated.status == 200
    scanner.tick(T0 + timedelta(seconds=1))
    assert read_next_run(connection, schedule_id) == at_point
    created = scanner.tick(at_point)
    assert len(created) == 1
    assert created[0].scheduled_at == at_point


def test_put_keeps_expired_at_when_untouched(env: Env) -> None:
    """已过期的 at 行仍可改名：拒绝口径只针对保存请求新写入的过去时刻。"""
    app, _connection, clock, _scanner, _repository = env
    schedule_id = create_interval_schedule(app, expr=60)
    at_point = T0 + timedelta(minutes=30)
    updated = call(
        app,
        "PUT",
        f"/api/v1/schedules/{schedule_id}",
        {"kind": "at", "at": at_point.isoformat()},
    )
    assert updated.status == 200
    clock.jump_to(at_point + timedelta(hours=1))
    renamed = call(app, "PUT", f"/api/v1/schedules/{schedule_id}", {"name": "改名"})
    assert renamed.status == 200
    assert body_of(renamed)["schedule"]["at"] == at_point.isoformat()
    displaced = call(
        app,
        "PUT",
        f"/api/v1/schedules/{schedule_id}",
        {"at": (at_point - timedelta(hours=2)).isoformat()},
    )
    assert displaced.status == 400
    assert body_of(displaced)["error"]["code"] == "E_CONFIG"


def test_put_allows_unchanged_unreachable_cron(env: Env) -> None:
    """既有不可达 cron 行仍可改名或停用：拒绝只针对本次保存新写入的表达式。"""
    app, connection, _clock, _scanner, _repository = env
    created = call(
        app,
        "POST",
        "/api/v1/schedules",
        {
            "name": "历史行",
            "kind": "cron",
            "expr": "0 4 * * *",
            "job_template_id": TEMPLATE_ID,
            "timezone": "UTC",
        },
    )
    assert created.status == 201
    schedule_id = str(body_of(created)["schedule"]["id"])
    connection.execute("UPDATE schedules SET expr = '0 0 30 2 *' WHERE id = ?", (schedule_id,))
    connection.commit()
    disabled = call(app, "PUT", f"/api/v1/schedules/{schedule_id}", {"enabled": False})
    assert disabled.status == 200
    assert body_of(disabled)["schedule"]["enabled"] is False
    renamed = call(app, "PUT", f"/api/v1/schedules/{schedule_id}", {"name": "改名"})
    assert renamed.status == 200
    rewritten = call(app, "PUT", f"/api/v1/schedules/{schedule_id}", {"expr": "0 0 31 4 *"})
    assert rewritten.status == 400
    assert body_of(rewritten)["error"]["code"] == "E_CONFIG"


def test_create_at_replay_survives_passed_time(env: Env) -> None:
    """带幂等键的 at 新建重放不按当前时刻重判：首次保存已定案，重放返回原行。"""
    app, _connection, clock, _scanner, _repository = env
    at_point = T0 + timedelta(minutes=30)
    body = {
        "name": "定点跑",
        "kind": "at",
        "at": at_point.isoformat(),
        "job_template_id": TEMPLATE_ID,
        "timezone": "UTC",
    }
    payload = json.dumps(body).encode("utf-8")
    headers = {"authorization": f"Bearer {TOKEN}", "idempotency-key": "at-once"}
    first = app.handle(ApiRequest("POST", "/api/v1/schedules", {}, headers, payload))
    assert first.status == 201
    clock.jump_to(at_point + timedelta(hours=1))
    replay = app.handle(ApiRequest("POST", "/api/v1/schedules", {}, headers, payload))
    assert replay.status == 200
    assert body_of(replay)["schedule"]["id"] == body_of(first)["schedule"]["id"]


def test_put_name_only_keeps_next_run(env: Env) -> None:
    """不改发生点字段的编辑不动 next_run_at。"""
    app, connection, _clock, scanner, _repository = env
    schedule_id = create_interval_schedule(app, expr=60)
    scanner.tick(T0)
    updated = call(app, "PUT", f"/api/v1/schedules/{schedule_id}", {"name": "改名"})
    assert updated.status == 200
    assert body_of(updated)["schedule"]["next_run_at"] == (T0 + timedelta(hours=1)).isoformat()
    scanner.tick(T0 + timedelta(seconds=1))
    assert read_next_run(connection, schedule_id) == T0 + timedelta(hours=1)


def test_stale_scan_yields_to_edit(env: Env) -> None:
    """扫描读入旧快照后编辑落库：本轮让位不建旧配置的 run，下一轮按新配置算。"""
    app, connection, clock, scanner, repository = env
    schedule_id = create_interval_schedule(app, expr=60, preheat_minutes=30)
    scanner.tick(T0)
    assert read_next_run(connection, schedule_id) == T0 + timedelta(hours=1)
    stale_rows = repository.enabled()
    clock.jump_to(T0 + timedelta(minutes=40))
    updated = call(app, "PUT", f"/api/v1/schedules/{schedule_id}", {"expr": 40})
    assert updated.status == 200
    scanner._schedules = _FrozenRows(connection, stale_rows)
    assert scanner.tick(T0 + timedelta(minutes=40)) == ()
    assert run_count(connection) == 0
    assert read_next_run(connection, schedule_id) is None
    scanner._schedules = repository
    scanner.tick(T0 + timedelta(minutes=40, seconds=1))
    assert read_next_run(connection, schedule_id) == T0 + timedelta(minutes=80)
