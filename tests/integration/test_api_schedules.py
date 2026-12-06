"""调度端点：新建、默认值、幂等键创建与列表/详情（docs/03 schedules 字段表）。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from core.api.app import ApiApp
from core.api.store import TOKEN_KEY, put_settings
from core.api.wire import ApiRequest, ApiResponse
from core.clock import VirtualClock
from storage import migrate, open_database

NOW = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
TOKEN = "secret-token"
TEMPLATE_ID = "template-1"


@pytest.fixture
def app(tmp_path: Path) -> Iterator[ApiApp]:
    database = tmp_path / "state.db"
    connection = open_database(database)
    try:
        migrate(connection)
        put_settings(connection, {TOKEN_KEY: TOKEN}, at=NOW)
        connection.execute(
            "INSERT INTO job_templates (id, name, plugin_id, environment_id, "
            "config_schema_version, verification_policy, recovery_policy, enabled, "
            "created_at, updated_at) VALUES (?, '日常', 'fake', 'env-1', '1', '{}', "
            "'{}', 1, ?, ?)",
            (TEMPLATE_ID, NOW.isoformat(), NOW.isoformat()),
        )
    finally:
        connection.close()
    yield ApiApp(database, clock=VirtualClock(NOW))


@dataclass(frozen=True, slots=True)
class CallOptions:
    """call 的可选请求要素：JSON 体与附加请求头。"""

    body: dict[str, Any] | None = None
    extra_headers: dict[str, str] | None = None


_DEFAULT_CALL_OPTIONS = CallOptions()


def call(
    app: ApiApp, method: str, path: str, options: CallOptions = _DEFAULT_CALL_OPTIONS
) -> ApiResponse:
    headers = {"authorization": f"Bearer {TOKEN}"}
    if options.extra_headers is not None:
        headers.update(options.extra_headers)
    payload = b"" if options.body is None else json.dumps(options.body).encode("utf-8")
    return app.handle(ApiRequest(method, path, {}, headers, payload))


def body_of(response: ApiResponse) -> dict[str, Any]:
    assert isinstance(response.payload, dict)
    return response.payload


def error_code_of(response: ApiResponse) -> str:
    error = body_of(response)["error"]
    assert isinstance(error, dict)
    return str(error["code"])


MINIMAL = {"name": "每日日常", "kind": "cron", "expr": "0 4 * * *", "job_template_id": TEMPLATE_ID}


def test_create_applies_scheduler_defaults(app: ApiApp) -> None:
    response = call(app, "POST", "/api/v1/schedules", CallOptions(body=MINIMAL))
    assert response.status == 201
    assert response.etag is not None
    schedule = body_of(response)["schedule"]
    assert schedule["name"] == "每日日常"
    assert schedule["timezone"] == "Asia/Shanghai"
    assert schedule["catch_up"] == "run_once"
    assert schedule["window_minutes"] == 120
    assert schedule["deadline_minutes"] == 180
    assert schedule["coalesce"] is True
    assert schedule["enabled"] is True
    assert schedule["next_run_at"] is None


def test_create_with_idempotency_key_returns_same_row(app: ApiApp) -> None:
    idem = {"idempotency-key": "key-1"}
    first = call(app, "POST", "/api/v1/schedules", CallOptions(body=MINIMAL, extra_headers=idem))
    second = call(app, "POST", "/api/v1/schedules", CallOptions(body=MINIMAL, extra_headers=idem))
    assert first.status == 201
    assert second.status == 200
    assert body_of(second)["schedule"]["id"] == body_of(first)["schedule"]["id"]
    listing = call(app, "GET", "/api/v1/schedules")
    assert len(body_of(listing)["schedules"]) == 1


def test_create_rejects_unknown_or_missing_fields(app: ApiApp) -> None:
    unknown = call(app, "POST", "/api/v1/schedules", CallOptions(body={**MINIMAL, "colour": "red"}))
    assert unknown.status == 400
    assert error_code_of(unknown) == "E_BAD_REQUEST"
    missing = call(
        app, "POST", "/api/v1/schedules", CallOptions(body={"name": "x", "kind": "cron"})
    )
    assert missing.status == 400


def test_interval_schedule_survives_update(app: ApiApp) -> None:
    """interval 的 expr 请求体给整数、库里存数字文本；更新时读回文本不能被当成坏请求。"""
    body = {**MINIMAL, "kind": "interval", "expr": 30}
    created = call(app, "POST", "/api/v1/schedules", CallOptions(body=body))
    assert created.status == 201
    assert body_of(created)["schedule"]["expr"] == "30"
    schedule_id = str(body_of(created)["schedule"]["id"])
    updated = call(
        app, "PUT", f"/api/v1/schedules/{schedule_id}", CallOptions(body={"name": "改名"})
    )
    assert updated.status == 200
    assert body_of(updated)["schedule"]["expr"] == "30"


def test_create_rejects_window_larger_than_deadline(app: ApiApp) -> None:
    response = call(
        app,
        "POST",
        "/api/v1/schedules",
        CallOptions(
            body={**MINIMAL, "window_minutes": 300, "deadline_minutes": 120},
        ),
    )
    assert response.status == 400
    assert error_code_of(response) == "E_CONFIG"


def test_create_rejects_bad_timezone_kind_and_template(app: ApiApp) -> None:
    bad_timezone = call(
        app,
        "POST",
        "/api/v1/schedules",
        CallOptions(
            body={**MINIMAL, "timezone": "Mars/Olympus"},
        ),
    )
    assert bad_timezone.status == 400
    bad_kind = call(
        app, "POST", "/api/v1/schedules", CallOptions(body={**MINIMAL, "kind": "daily"})
    )
    assert bad_kind.status == 400
    bad_template = call(
        app,
        "POST",
        "/api/v1/schedules",
        CallOptions(
            body={**MINIMAL, "job_template_id": "nope"},
        ),
    )
    assert bad_template.status == 400
    assert "job_template_id" in str(body_of(bad_template)["error"]["message"])


def test_create_rejects_at_field_not_rfc3339_for_any_kind(app: ApiApp) -> None:
    """at 的字段表类型是带时区的 RFC3339 文本；kind 不是 at 时出现，同样按该类型校验。"""
    bad_text = call(
        app, "POST", "/api/v1/schedules", CallOptions(body={**MINIMAL, "at": "not-a-time"})
    )
    assert bad_text.status == 400
    assert error_code_of(bad_text) == "E_BAD_REQUEST"
    bad_type = call(app, "POST", "/api/v1/schedules", CallOptions(body={**MINIMAL, "at": 123}))
    assert bad_type.status == 400
    assert error_code_of(bad_type) == "E_BAD_REQUEST"


def test_create_at_kind_requires_timestamp(app: ApiApp) -> None:
    """kind=at 必填带时区的 RFC3339 文本；合法值落库后原偏移回显。"""
    missing = call(
        app,
        "POST",
        "/api/v1/schedules",
        CallOptions(
            body={"name": "定点跑", "kind": "at", "job_template_id": TEMPLATE_ID},
        ),
    )
    assert missing.status == 400
    body = {**MINIMAL, "kind": "at", "at": "2026-10-27T10:00:00+08:00"}
    created = call(app, "POST", "/api/v1/schedules", CallOptions(body=body))
    assert created.status == 201
    assert body_of(created)["schedule"]["at"] == "2026-10-27T10:00:00+08:00"


def test_create_rejects_unreachable_cron(app: ApiApp) -> None:
    """日历上不可能命中的 cron 保存即拒：否则它每轮扫描重算且永远不触发。"""
    for expression in ("0 0 30 2 *", "0 0 31 4,6,9,11 *"):
        response = call(
            app, "POST", "/api/v1/schedules", CallOptions(body={**MINIMAL, "expr": expression})
        )
        assert response.status == 400
        assert error_code_of(response) == "E_CONFIG"
    listing = call(app, "GET", "/api/v1/schedules")
    assert body_of(listing)["schedules"] == []


def test_create_rejects_malformed_cron(app: ApiApp) -> None:
    """cron 解析失败也不许落库：否则坏表达式每轮扫描只产生一条坏行报告。"""
    response = call(
        app, "POST", "/api/v1/schedules", CallOptions(body={**MINIMAL, "expr": "0 3 * *"})
    )
    assert response.status == 400
    assert error_code_of(response) == "E_CONFIG"


def test_create_rejects_at_not_later_than_now(app: ApiApp) -> None:
    """kind=at 的时刻必须晚于保存时刻；已到或已过的时刻保存后不会再触发。"""
    for moment in ("2026-10-26T08:59:00+00:00", "2026-10-26T09:00:00+00:00"):
        response = call(
            app,
            "POST",
            "/api/v1/schedules",
            CallOptions(body={**MINIMAL, "kind": "at", "at": moment}),
        )
        assert response.status == 400
        assert error_code_of(response) == "E_CONFIG"
    listing = call(app, "GET", "/api/v1/schedules")
    assert body_of(listing)["schedules"] == []


def test_put_rejects_past_at(app: ApiApp) -> None:
    """修改时把发生点改成一个已过去的时刻同样拒绝，原行保持不变。"""
    created = call(app, "POST", "/api/v1/schedules", CallOptions(body=MINIMAL))
    schedule_id = str(body_of(created)["schedule"]["id"])
    response = call(
        app,
        "PUT",
        f"/api/v1/schedules/{schedule_id}",
        CallOptions(body={"kind": "at", "at": "2026-10-26T08:00:00+00:00"}),
    )
    assert response.status == 400
    assert error_code_of(response) == "E_CONFIG"
    detail = call(app, "GET", f"/api/v1/schedules/{schedule_id}")
    assert body_of(detail)["schedule"]["kind"] == "cron"


def test_get_and_list_roundtrip(app: ApiApp) -> None:
    created = call(app, "POST", "/api/v1/schedules", CallOptions(body=MINIMAL))
    schedule_id = body_of(created)["schedule"]["id"]
    detail = call(app, "GET", f"/api/v1/schedules/{schedule_id}")
    assert detail.status == 200
    assert detail.etag == created.etag
    assert body_of(detail)["schedule"]["id"] == schedule_id
    assert call(app, "GET", "/api/v1/schedules/nope").status == 404


def created_schedule(app: ApiApp) -> str:
    response = call(app, "POST", "/api/v1/schedules", CallOptions(body=MINIMAL))
    return str(body_of(response)["schedule"]["id"])


def test_put_merges_and_rotates_etag(app: ApiApp) -> None:
    schedule_id = created_schedule(app)
    detail = call(app, "GET", f"/api/v1/schedules/{schedule_id}")
    response = call(
        app, "PUT", f"/api/v1/schedules/{schedule_id}", CallOptions(body={"name": "改名"})
    )
    assert response.status == 200
    schedule = body_of(response)["schedule"]
    assert schedule["name"] == "改名"
    assert schedule["kind"] == "cron"  # 未提供的字段保留原值
    assert response.etag != detail.etag


def test_put_with_stale_if_match_returns_409(app: ApiApp) -> None:
    schedule_id = created_schedule(app)
    fresh = call(app, "GET", f"/api/v1/schedules/{schedule_id}")
    assert fresh.etag is not None
    first = call(
        app,
        "PUT",
        f"/api/v1/schedules/{schedule_id}",
        CallOptions(
            body={"name": "第一次"},
            extra_headers={"if-match": fresh.etag},
        ),
    )
    assert first.status == 200
    # 旧 ETag 再改必须被拒，重读后的新 ETag 可以改
    stale = call(
        app,
        "PUT",
        f"/api/v1/schedules/{schedule_id}",
        CallOptions(
            body={"name": "第二次"},
            extra_headers={"if-match": fresh.etag},
        ),
    )
    assert stale.status == 409
    assert error_code_of(stale) == "E_CONFLICT"
    assert call(app, "GET", f"/api/v1/schedules/{schedule_id}").status == 200


def test_delete_removes_schedule(app: ApiApp) -> None:
    schedule_id = created_schedule(app)
    removed = call(app, "DELETE", f"/api/v1/schedules/{schedule_id}")
    assert removed.status == 204
    assert removed.payload is None
    assert call(app, "GET", f"/api/v1/schedules/{schedule_id}").status == 404
    assert call(app, "DELETE", f"/api/v1/schedules/{schedule_id}").status == 404


def test_delete_rejects_schedule_with_runs(app: ApiApp, tmp_path: Path) -> None:
    schedule_id = created_schedule(app)
    connection = open_database(tmp_path / "state.db")
    try:
        connection.execute(
            "INSERT INTO job_runs (id, template_id, schedule_id, created_at, "
            "idempotency_key, state) VALUES ('run-1', ?, ?, ?, 'k1', 'succeeded')",
            (TEMPLATE_ID, schedule_id, NOW.isoformat()),
        )
    finally:
        connection.close()
    response = call(app, "DELETE", f"/api/v1/schedules/{schedule_id}")
    assert response.status == 409
    assert error_code_of(response) == "E_CONFLICT"
