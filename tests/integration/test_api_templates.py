"""作业模板端点：CRUD、验证策略的生成与校验、引用冲突（docs/03 job_templates 字段表）。"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from core.api import registry_store
from core.api.app import ApiApp
from core.api.store import TOKEN_KEY, put_settings
from core.api.wire import ApiRequest, ApiResponse
from core.clock import VirtualClock
from storage import migrate, open_database

NOW = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
TOKEN = "secret-token"
MINIMAL = {"name": "日常", "plugin_id": "fake", "environment_id": "env-1"}
POLICY: Mapping[str, Any] = {
    "id": "policy-1",
    "verifier_plugin_id": "fake",
    "required_evidence": ["log"],
    "params": {},
}


@pytest.fixture
def app(tmp_path: Path) -> Iterator[ApiApp]:
    database = tmp_path / "state.db"
    connection = open_database(database)
    try:
        migrate(connection)
        put_settings(connection, {TOKEN_KEY: TOKEN}, at=NOW)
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


def error_message_of(response: ApiResponse) -> str:
    error = body_of(response)["error"]
    assert isinstance(error, dict)
    return str(error["message"])


def test_template_name_over_limit_returns_bad_request(app: ApiApp) -> None:
    """模板名超 200 字符：400 E_BAD_REQUEST，消息含字段与上限；不落库不截断。"""
    response = call(
        app, "POST", "/api/v1/job-templates", CallOptions(body={**MINIMAL, "name": "名" * 500})
    )
    assert response.status == 400
    assert error_code_of(response) == "E_BAD_REQUEST"
    message = error_message_of(response)
    assert "name" in message
    assert "200" in message
    assert body_of(call(app, "GET", "/api/v1/job-templates"))["job_templates"] == []


def test_create_defaults_and_payload_roundtrip(app: ApiApp) -> None:
    full = {
        **MINIMAL,
        "config": {"stage": "1-7", "times": 2},
        "verification_policy": dict(POLICY),
        "recovery_policy": {"max_attempts": 3},
    }
    response = call(app, "POST", "/api/v1/job-templates", CallOptions(body=full))
    assert response.status == 201
    template = body_of(response)["job_template"]
    assert template["config"] == {"stage": "1-7", "times": 2}
    assert template["verification_policy"] == POLICY
    assert template["config_schema_version"] == "1"
    assert template["enabled"] is True
    minimal = call(app, "POST", "/api/v1/job-templates", CallOptions(body=MINIMAL))
    assert body_of(minimal)["job_template"]["config"] == {}


def test_create_without_policy_generates_policy_with_uuid_id(app: ApiApp) -> None:
    first = call(app, "POST", "/api/v1/job-templates", CallOptions(body=MINIMAL))
    second = call(app, "POST", "/api/v1/job-templates", CallOptions(body=MINIMAL))
    policy_a = body_of(first)["job_template"]["verification_policy"]
    policy_b = body_of(second)["job_template"]["verification_policy"]
    assert UUID(str(policy_a["id"]))
    assert UUID(str(policy_b["id"]))
    assert policy_a["id"] != policy_b["id"]
    assert policy_a["verifier_plugin_id"] == "fake"
    assert policy_a["required_evidence"] == []
    assert policy_a["params"] == {}


def test_create_rejects_policy_with_missing_or_mistyped_fields(app: ApiApp) -> None:
    bad_policies = [
        {"verifier_plugin_id": "fake", "required_evidence": ["log"], "params": {}},
        {"id": "", "verifier_plugin_id": "fake", "required_evidence": ["log"], "params": {}},
        {"id": 7, "verifier_plugin_id": "fake", "required_evidence": ["log"], "params": {}},
        {"id": "p1", "required_evidence": ["log"], "params": {}},
        {"id": "p1", "verifier_plugin_id": "fake", "required_evidence": [], "params": {}},
        {"id": "p1", "verifier_plugin_id": "fake", "required_evidence": "log", "params": {}},
        {"id": "p1", "verifier_plugin_id": "fake", "required_evidence": ["bogus"], "params": {}},
        {"id": "p1", "verifier_plugin_id": "fake", "required_evidence": ["log"], "params": []},
        {"id": "p1", "policy_id": "x"},
        ["log"],
    ]
    for policy in bad_policies:
        response = call(
            app,
            "POST",
            "/api/v1/job-templates",
            CallOptions(
                body={**MINIMAL, "verification_policy": policy},
            ),
        )
        assert response.status == 400, f"非法策略被接受：{policy!r}"
        assert error_code_of(response) == "E_BAD_REQUEST"
        assert "verification_policy" in error_message_of(response)


def test_put_validates_policy_and_keeps_omitted_policy(app: ApiApp) -> None:
    created = call(app, "POST", "/api/v1/job-templates", CallOptions(body=MINIMAL))
    template_id = str(body_of(created)["job_template"]["id"])
    updated = call(
        app,
        "PUT",
        f"/api/v1/job-templates/{template_id}",
        CallOptions(body={"verification_policy": POLICY}),
    )
    assert updated.status == 200
    assert body_of(updated)["job_template"]["verification_policy"] == POLICY
    unchanged = call(
        app, "PUT", f"/api/v1/job-templates/{template_id}", CallOptions(body={"enabled": False})
    )
    assert unchanged.status == 200
    assert body_of(unchanged)["job_template"]["verification_policy"] == POLICY
    empty = call(
        app,
        "PUT",
        f"/api/v1/job-templates/{template_id}",
        CallOptions(body={"verification_policy": {}}),
    )
    assert empty.status == 400
    assert "verification_policy" in error_message_of(empty)


def test_template_rejects_unbounded_recovery_budget(app: ApiApp) -> None:
    response = call(
        app,
        "POST",
        "/api/v1/job-templates",
        CallOptions(body={**MINIMAL, "recovery_policy": {"max_attempts": 10**9}}),
    )
    assert response.status == 400
    assert error_code_of(response) == "E_CONFIG"
    assert "recovery_policy" in error_message_of(response)
    assert body_of(call(app, "GET", "/api/v1/job-templates"))["job_templates"] == []


def test_template_rejects_all_zero_backoff(app: ApiApp) -> None:
    response = call(
        app,
        "POST",
        "/api/v1/job-templates",
        CallOptions(
            body={**MINIMAL, "recovery_policy": {"max_attempts": 3, "backoff_seconds": [0, 0]}}
        ),
    )
    assert response.status == 400
    assert error_code_of(response) == "E_CONFIG"
    assert "backoff_seconds" in error_message_of(response)


def test_template_accepts_bounded_recovery_budget(app: ApiApp) -> None:
    recovery = {
        "max_attempts": 20,
        "backoff_seconds": [0, 86400],
        "reset_environment": False,
        "restart_script": True,
    }
    response = call(
        app,
        "POST",
        "/api/v1/job-templates",
        CallOptions(body={**MINIMAL, "recovery_policy": recovery}),
    )
    assert response.status == 201
    assert body_of(response)["job_template"]["recovery_policy"] == recovery


def test_put_rejects_unbounded_recovery_budget_and_keeps_old_value(app: ApiApp) -> None:
    created = call(app, "POST", "/api/v1/job-templates", CallOptions(body=MINIMAL))
    template_id = str(body_of(created)["job_template"]["id"])
    updated = call(
        app,
        "PUT",
        f"/api/v1/job-templates/{template_id}",
        CallOptions(body={"recovery_policy": {"max_attempts": 10**9}}),
    )
    assert updated.status == 400
    assert error_code_of(updated) == "E_CONFIG"
    kept = call(app, "GET", f"/api/v1/job-templates/{template_id}")
    assert body_of(kept)["job_template"]["recovery_policy"] == {}


def test_read_template_with_historical_empty_policy_keeps_shape(tmp_path: Path) -> None:
    database = tmp_path / "state.db"
    connection = open_database(database)
    try:
        migrate(connection)
        put_settings(connection, {TOKEN_KEY: TOKEN}, at=NOW)
        connection.execute(
            "INSERT INTO job_templates (id, name, plugin_id, environment_id, "
            "config_schema_version, verification_policy, recovery_policy, enabled, "
            "created_at, updated_at) VALUES "
            "('t-hist', '历史', 'fake', 'env-1', '1', '{}', '{}', 1, ?, ?)",
            (NOW.isoformat(), NOW.isoformat()),
        )
    finally:
        connection.close()
    app = ApiApp(database, clock=VirtualClock(NOW))
    detail = call(app, "GET", "/api/v1/job-templates/t-hist")
    assert detail.status == 200
    assert body_of(detail)["job_template"]["verification_policy"] == {}
    listed = call(app, "GET", "/api/v1/job-templates")
    rows = body_of(listed)["job_templates"]
    assert [row["verification_policy"] for row in rows] == [{}]


def test_create_rejects_bad_payload_shape(app: ApiApp) -> None:
    response = call(
        app, "POST", "/api/v1/job-templates", CallOptions(body={**MINIMAL, "config": [1]})
    )
    assert response.status == 400
    assert error_code_of(response) == "E_BAD_REQUEST"
    assert call(app, "POST", "/api/v1/job-templates", CallOptions(body={"name": "x"})).status == 400


def test_template_config_validated_against_plugin_schema(tmp_path: Path) -> None:
    """config 按 plugin_id 对应的插件 schema 校验：不过 400 E_CONFIG 且不落库。"""
    database = tmp_path / "state.db"
    connection = open_database(database)
    try:
        migrate(connection)
        put_settings(connection, {TOKEN_KEY: TOKEN}, at=NOW)
        schema = {
            "type": "object",
            "required": ["scenario"],
            "properties": {"scenario": {"type": "string"}},
        }
        connection.execute(
            "INSERT INTO plugins (id, name, version, api_version, capabilities, "
            "config_schema, error_map, requirements, enabled, installed_at) VALUES "
            "(?, 'Fake', '1.0.0', 1, '[]', ?, '{}', '{}', 1, ?)",
            ("fake", json.dumps(schema), NOW.isoformat()),
        )
    finally:
        connection.close()
    template_app = ApiApp(database, clock=VirtualClock(NOW))
    bad = call(
        template_app, "POST", "/api/v1/job-templates", CallOptions(body={**MINIMAL, "config": {}})
    )
    assert bad.status == 400
    assert error_code_of(bad) == "E_CONFIG"
    assert "scenario" in error_message_of(bad)
    assert call(template_app, "GET", "/api/v1/job-templates").payload == {"job_templates": []}
    good = call(
        template_app,
        "POST",
        "/api/v1/job-templates",
        CallOptions(body={**MINIMAL, "config": {"scenario": "instant"}}),
    )
    assert good.status == 201
    template_id = str(body_of(good)["job_template"]["id"])
    bad_put = call(
        template_app,
        "PUT",
        f"/api/v1/job-templates/{template_id}",
        CallOptions(body={"config": {"scenario": 7}}),
    )
    assert bad_put.status == 400
    assert error_code_of(bad_put) == "E_CONFIG"
    kept = call(template_app, "GET", f"/api/v1/job-templates/{template_id}")
    assert body_of(kept)["job_template"]["config"] == {"scenario": "instant"}


def test_put_merges_and_enforces_if_match(app: ApiApp) -> None:
    created = call(app, "POST", "/api/v1/job-templates", CallOptions(body=MINIMAL))
    template_id = str(body_of(created)["job_template"]["id"])
    detail = call(app, "GET", f"/api/v1/job-templates/{template_id}")
    assert detail.etag is not None
    updated = call(
        app,
        "PUT",
        f"/api/v1/job-templates/{template_id}",
        CallOptions(
            body={"config": {"stage": "1-7"}},
            extra_headers={"if-match": detail.etag},
        ),
    )
    assert updated.status == 200
    assert body_of(updated)["job_template"]["config"] == {"stage": "1-7"}
    assert updated.etag != detail.etag
    stale = call(
        app,
        "PUT",
        f"/api/v1/job-templates/{template_id}",
        CallOptions(
            body={"config": {}},
            extra_headers={"if-match": detail.etag},
        ),
    )
    assert stale.status == 409
    assert error_code_of(stale) == "E_CONFLICT"


def test_delete_template(app: ApiApp) -> None:
    created = call(app, "POST", "/api/v1/job-templates", CallOptions(body=MINIMAL))
    template_id = str(body_of(created)["job_template"]["id"])
    assert call(app, "DELETE", f"/api/v1/job-templates/{template_id}").status == 204
    assert call(app, "GET", f"/api/v1/job-templates/{template_id}").status == 404


def test_delete_rejects_template_referenced_by_schedule(app: ApiApp) -> None:
    created = call(app, "POST", "/api/v1/job-templates", CallOptions(body=MINIMAL))
    template_id = str(body_of(created)["job_template"]["id"])
    schedule = call(
        app,
        "POST",
        "/api/v1/schedules",
        CallOptions(
            body={
                "name": "每日",
                "kind": "cron",
                "expr": "0 4 * * *",
                "job_template_id": template_id,
            },
        ),
    )
    assert schedule.status == 201
    response = call(app, "DELETE", f"/api/v1/job-templates/{template_id}")
    assert response.status == 409
    assert error_code_of(response) == "E_CONFLICT"


PACKAGE_OK_SCHEMA = {
    "type": "object",
    "required": ["stage"],
    "properties": {"stage": {"type": "string"}, "secret_ok": {"type": "string", "writeOnly": True}},
}
# 包外 schema 带 writeOnly 键：读到就会遮蔽 canary_outside；必填键读到就会拒缺键 config
OUTSIDE_SCHEMA = {
    "type": "object",
    "required": ["outside_key"],
    "properties": {"canary_outside": {"type": "string", "writeOnly": True}},
}


@pytest.fixture
def data_app(tmp_path: Path) -> Iterator[ApiApp]:
    """库放 data/ 下，让插件根落在 tmp_path/plugins（docs/07-行为-宿主与运维.md 路径布局）。"""
    database = tmp_path / "data" / "state.db"
    connection = open_database(database)
    try:
        migrate(connection)
        put_settings(connection, {TOKEN_KEY: TOKEN}, at=NOW)
    finally:
        connection.close()
    yield ApiApp(database, clock=VirtualClock(NOW))


def plant_schemas(tmp_path: Path) -> None:
    """P/plugins/ok 放合法包内 schema；P/ 与 P/plugins/a/b 各放带必填键的痕迹 schema。"""
    package = tmp_path / "plugins" / "ok"
    package.mkdir(parents=True)
    (package / "config.schema.json").write_text(json.dumps(PACKAGE_OK_SCHEMA), encoding="utf-8")
    (tmp_path / "config.schema.json").write_text(json.dumps(OUTSIDE_SCHEMA), encoding="utf-8")
    nested = tmp_path / "plugins" / "a" / "b"
    nested.mkdir(parents=True)
    (nested / "config.schema.json").write_text(
        json.dumps({"type": "object", "required": ["nested_key"]}), encoding="utf-8"
    )


def stored_config(database: Path, template_id: str) -> dict[str, Any]:
    """直查 job_templates.config 列：除应答外，库内容也不得带包外 schema 的痕迹。"""
    connection = open_database(database)
    try:
        row = connection.execute(
            "SELECT config FROM job_templates WHERE id = ?", (template_id,)
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    return json.loads(str(row[0]))


def test_create_with_parent_ref_plugin_id_ignores_outside_schema(
    data_app: ApiApp, tmp_path: Path
) -> None:
    """plugin_id 为 `..`：包外 schema 不参与校验与遮蔽，模板照常 201 落库、读取无 500。"""
    plant_schemas(tmp_path)
    body = {**MINIMAL, "plugin_id": "..", "config": {"canary_outside": "OUT"}}
    created = call(data_app, "POST", "/api/v1/job-templates", CallOptions(body=body))
    assert created.status == 201
    template = body_of(created)["job_template"]
    assert template["config"] == {"canary_outside": "OUT"}, "包外 schema 的 writeOnly 不得参与遮蔽"
    template_id = str(template["id"])
    detail = call(data_app, "GET", f"/api/v1/job-templates/{template_id}")
    assert detail.status == 200
    assert body_of(detail)["job_template"]["config"] == {"canary_outside": "OUT"}
    assert stored_config(tmp_path / "data" / "state.db", template_id) == {"canary_outside": "OUT"}


@pytest.mark.parametrize("plugin_id", ["..", "a/b"], ids=["parent-ref", "multi-segment"])
def test_put_with_illegal_plugin_id_skips_package_schema(
    data_app: ApiApp, tmp_path: Path, plugin_id: str
) -> None:
    """plugin_id 为 `..`/`a/b`：非法 id 不按包外或嵌套目录 schema 校验，更新照常 200。"""
    plant_schemas(tmp_path)
    created = call(data_app, "POST", "/api/v1/job-templates", CallOptions(body=MINIMAL))
    template_id = str(body_of(created)["job_template"]["id"])
    config = {"canary_outside": "OUT"} if plugin_id == ".." else {}
    updated = call(
        data_app,
        "PUT",
        f"/api/v1/job-templates/{template_id}",
        CallOptions(body={"plugin_id": plugin_id, "config": config}),
    )
    assert updated.status == 200
    assert body_of(updated)["job_template"]["config"] == config


def test_config_schema_only_reads_single_segment_package_dirs(tmp_path: Path) -> None:
    """config_schema：合法 id 返回包内 schema；`..`、`./x`、`a/b`、盘符限定名按缺失返回 None。"""
    plant_schemas(tmp_path)
    connection = open_database(tmp_path / "data" / "state.db")
    try:
        migrate(connection)
        root = tmp_path / "plugins"
        assert registry_store.config_schema(connection, "ok", root) == PACKAGE_OK_SCHEMA
        for illegal in ("..", ".", "./x", "a/b", "", "C:pkg"):
            assert registry_store.config_schema(connection, illegal, root) is None, (
                f"非法 plugin_id {illegal!r} 读到了 schema"
            )
    finally:
        connection.close()


def test_create_validates_against_legal_package_schema(data_app: ApiApp, tmp_path: Path) -> None:
    """合法单段 id 行为不变：config 按包内 schema 校验，凭据键按包内 schema 遮蔽。"""
    plant_schemas(tmp_path)
    bad_body = {**MINIMAL, "plugin_id": "ok", "config": {}}
    bad = call(data_app, "POST", "/api/v1/job-templates", CallOptions(body=bad_body))
    assert bad.status == 400
    assert error_code_of(bad) == "E_CONFIG"
    assert error_message_of(bad).startswith("配置校验失败")
    good_body = {**MINIMAL, "plugin_id": "ok", "config": {"stage": "1-7", "secret_ok": "S"}}
    good = call(data_app, "POST", "/api/v1/job-templates", CallOptions(body=good_body))
    assert good.status == 201
    assert body_of(good)["job_template"]["config"] == {"stage": "1-7", "secret_ok": None}
