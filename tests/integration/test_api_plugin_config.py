"""插件配置端点：schema、当前配置读改、修订号与变更账（docs/04-契约-接口.md HTTP API）。"""

from __future__ import annotations

import json
import sqlite3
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

NOW = datetime(2026, 10, 27, 9, 0, tzinfo=UTC)
TOKEN = "secret-token"
PLUGIN_ID = "maa"
SCHEMA = {
    "type": "object",
    "properties": {"path": {"type": "string"}},
    "required": ["path"],
}


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Path]:
    # 库放在 data/ 下：data_root 的父目录才是插件根（docs/07-行为-宿主与运维.md 路径布局），包级
    # schema 用例要在 tmp_path/plugins 放包文件。
    path = tmp_path / "data" / "state.db"
    path.parent.mkdir(parents=True)
    connection = open_database(path)
    try:
        migrate(connection)
        put_settings(connection, {TOKEN_KEY: TOKEN}, at=NOW)
        connection.execute(
            "INSERT INTO plugins (id, name, version, api_version, capabilities, "
            "config_schema, error_map, requirements, enabled, installed_at) VALUES "
            "(?, 'MAA', '6.20.1', 1, '[]', ?, '{}', '{}', 1, ?)",
            (PLUGIN_ID, json.dumps(SCHEMA), NOW.isoformat()),
        )
    finally:
        connection.close()
    yield path


@pytest.fixture
def app(database: Path) -> ApiApp:
    return ApiApp(database, clock=VirtualClock(NOW))


@dataclass(frozen=True, slots=True)
class CallOptions:
    """call 的可选请求要素：JSON 体、请求头与令牌；token 为 None 时不带鉴权头。"""

    body: object | None = None
    headers: dict[str, str] | None = None
    token: str | None = TOKEN


_DEFAULT_CALL_OPTIONS = CallOptions()


def call(
    app: ApiApp, method: str, path: str, options: CallOptions = _DEFAULT_CALL_OPTIONS
) -> ApiResponse:
    merged = {"authorization": f"Bearer {options.token}"} if options.token is not None else {}
    merged.update(options.headers or {})
    raw = b"" if options.body is None else json.dumps(options.body).encode("utf-8")
    return app.handle(ApiRequest(method, path, {}, merged, raw))


def body_of(response: ApiResponse) -> dict[str, Any]:
    assert isinstance(response.payload, dict)
    return response.payload


def config_path(plugin_id: str = PLUGIN_ID) -> str:
    return f"/api/v1/plugins/{plugin_id}/config"


def schema_path(plugin_id: str = PLUGIN_ID) -> str:
    return f"/api/v1/plugins/{plugin_id}/schema"


def revisions(database: Path) -> list[tuple[str, int, str, dict[str, Any]]]:
    connection = open_database(database)
    try:
        rows = connection.execute(
            "SELECT plugin_id, revision, result, diff FROM config_revisions ORDER BY revision"
        ).fetchall()
    finally:
        connection.close()
    return [(str(r[0]), int(r[1]), str(r[2]), json.loads(str(r[3]))) for r in rows]


def test_schema_returns_declared_config_schema(app: ApiApp) -> None:
    response = call(app, "GET", schema_path())
    assert response.status == 200
    assert body_of(response) == {"schema": SCHEMA}


def test_schema_of_unknown_plugin_is_not_found(app: ApiApp) -> None:
    response = call(app, "GET", schema_path("missing"))
    assert response.status == 404
    assert body_of(response)["error"]["code"] == "E_NOT_FOUND"


def test_config_starts_empty_at_revision_zero(app: ApiApp) -> None:
    response = call(app, "GET", config_path())
    assert response.status == 200
    assert body_of(response) == {"config": {}, "revision": 0}
    assert response.etag is not None


def test_put_saves_payload_and_bumps_revision(app: ApiApp, database: Path) -> None:
    payload = {"path": "D:/MAA", "unknown": {"keep": True}}
    response = call(app, "PUT", config_path(), CallOptions(body=payload))
    assert response.status == 200
    assert body_of(response) == {"config": payload, "revision": 1}
    assert response.etag is not None
    assert call(app, "GET", config_path()).payload == {"config": payload, "revision": 1}
    assert revisions(database) == [
        (
            PLUGIN_ID,
            1,
            "applied",
            {"added": {"path": "D:/MAA", "unknown": {"keep": True}}, "removed": {}, "changed": {}},
        )
    ]


def test_second_put_records_change_diff(app: ApiApp, database: Path) -> None:
    call(app, "PUT", config_path(), CallOptions(body={"path": "D:/MAA"}))
    response = call(app, "PUT", config_path(), CallOptions(body={"path": "D:/MAA2"}))
    assert body_of(response) == {"config": {"path": "D:/MAA2"}, "revision": 2}
    assert revisions(database)[1] == (
        PLUGIN_ID,
        2,
        "applied",
        {"added": {}, "removed": {}, "changed": {"path": {"from": "D:/MAA", "to": "D:/MAA2"}}},
    )


def test_put_with_stale_if_match_is_conflict(app: ApiApp) -> None:
    call(app, "PUT", config_path(), CallOptions(body={"path": "D:/MAA"}))
    response = call(
        app,
        "PUT",
        config_path(),
        CallOptions(body={"path": "D:/other"}, headers={"if-match": '"stale"'}),
    )
    assert response.status == 409
    assert body_of(response)["error"]["code"] == "E_CONFLICT"


def test_put_with_matching_if_match_succeeds(app: ApiApp) -> None:
    current = call(app, "GET", config_path())
    assert current.etag is not None
    response = call(
        app,
        "PUT",
        config_path(),
        CallOptions(
            body={"path": "D:/MAA3"},
            headers={"if-match": current.etag},
        ),
    )
    assert response.status == 200
    assert body_of(response) == {"config": {"path": "D:/MAA3"}, "revision": 1}


def test_put_rejects_non_object_body(app: ApiApp) -> None:
    response = call(app, "PUT", config_path(), CallOptions(body=["not", "object"]))
    assert response.status == 400
    assert body_of(response)["error"]["code"] == "E_BAD_REQUEST"


def test_put_of_unknown_plugin_is_not_found(app: ApiApp) -> None:
    response = call(app, "PUT", config_path("missing"), CallOptions(body={}))
    assert response.status == 404
    assert body_of(response)["error"]["code"] == "E_NOT_FOUND"


def insert_plugin(database: Path, plugin_id: str, schema: dict[str, Any]) -> None:
    connection: sqlite3.Connection = open_database(database)
    try:
        connection.execute(
            "INSERT INTO plugins (id, name, version, api_version, capabilities, "
            "config_schema, error_map, requirements, enabled, installed_at) VALUES "
            "(?, 'P', '1.0.0', 1, '[]', ?, '{}', '{}', 1, ?)",
            (plugin_id, json.dumps(schema), NOW.isoformat()),
        )
    finally:
        connection.close()


def test_put_config_rejects_schema_violation(app: ApiApp, database: Path) -> None:
    response = call(app, "PUT", config_path(), CallOptions(body={"path": 123}))
    assert response.status == 400
    assert body_of(response)["error"]["code"] == "E_CONFIG"
    assert "path" in body_of(response)["error"]["message"]
    # 校验失败不落库：回读仍是旧配置，变更账也没有新行。
    assert call(app, "GET", config_path()).payload == {"config": {}, "revision": 0}
    assert revisions(database) == []


def test_put_config_accepts_valid_config(app: ApiApp) -> None:
    payload = {"path": "D:/MAA"}
    response = call(app, "PUT", config_path(), CallOptions(body=payload))
    assert response.status == 200
    assert body_of(response) == {"config": payload, "revision": 1}
    assert call(app, "GET", config_path()).payload == {"config": payload, "revision": 1}


def test_put_config_prefers_package_schema_over_registry_row(app: ApiApp, tmp_path: Path) -> None:
    # schema 真源在插件包内：包文件与登记行同存时以包文件为准。
    package_dir = tmp_path / "plugins" / PLUGIN_ID
    package_dir.mkdir(parents=True)
    (package_dir / "config.schema.json").write_text(
        json.dumps({"type": "object", "properties": {"path": {"type": "integer"}}}),
        encoding="utf-8",
    )
    rejected = call(app, "PUT", config_path(), CallOptions(body={"path": "D:/MAA"}))
    assert rejected.status == 400
    assert body_of(rejected)["error"]["code"] == "E_CONFIG"
    accepted = call(app, "PUT", config_path(), CallOptions(body={"path": 1}))
    assert accepted.status == 200
    assert body_of(accepted) == {"config": {"path": 1}, "revision": 1}


def test_plugin_without_schema_skips_validation(app: ApiApp, database: Path) -> None:
    insert_plugin(database, "loose", {})
    payload = {"anything": [1, 2, 3], "deeper": {"keep": True}}
    response = call(app, "PUT", config_path("loose"), CallOptions(body=payload))
    assert response.status == 200
    assert body_of(response) == {"config": payload, "revision": 1}


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", schema_path(), None),
        ("GET", config_path(), None),
        ("PUT", config_path(), {}),
    ],
)
def test_endpoints_require_token(app: ApiApp, method: str, path: str, body: object) -> None:
    response = call(app, method, path, CallOptions(body=body, token=None))
    assert response.status == 401


def test_migration_adds_config_columns_with_defaults(database: Path) -> None:
    connection: sqlite3.Connection = open_database(database)
    try:
        columns = {
            str(row["name"]): row for row in connection.execute("PRAGMA table_info(plugins)")
        }
        assert columns["config"]["dflt_value"] == "'{}'"
        assert columns["config_revision"]["dflt_value"] == "0"
        row = connection.execute(
            "SELECT config, config_revision FROM plugins WHERE id = ?", (PLUGIN_ID,)
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    assert (row["config"], row["config_revision"]) == ("{}", 0)


VAULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "custom_field": {"type": "string", "writeOnly": True},
    },
}


def stored_plugin_config(database: Path, plugin_id: str) -> dict[str, Any]:
    """直查 plugins.config 列：遮蔽只发生在出口，库内必须保留原值。"""
    connection: sqlite3.Connection = open_database(database)
    try:
        row = connection.execute("SELECT config FROM plugins WHERE id = ?", (plugin_id,)).fetchone()
    finally:
        connection.close()
    assert row is not None
    return json.loads(str(row["config"]))


def test_config_credentials_are_masked_and_restored(app: ApiApp, database: Path) -> None:
    # writeOnly 声明键 + 名字命中键一起覆盖：两条判定通道都要在应答里置 null
    insert_plugin(database, "vault", VAULT_SCHEMA)
    payload = {"path": "D:/MAA", "custom_field": "REAL-126", "token": "NAMED-126"}

    saved = call(app, "PUT", config_path("vault"), CallOptions(body=payload))
    assert saved.status == 200
    assert body_of(saved)["config"]["custom_field"] is None, "writeOnly 声明键不回显"
    assert body_of(saved)["config"]["token"] is None, "名字规则键不回显"
    assert body_of(saved)["config"]["path"] == "D:/MAA", "非凭据键原样"

    snapshot = body_of(call(app, "GET", config_path("vault")))
    roundtrip = call(app, "PUT", config_path("vault"), CallOptions(body=snapshot["config"]))
    assert roundtrip.status == 200

    stored = stored_plugin_config(database, "vault")
    assert stored["custom_field"] == "REAL-126", "null 占位不擦库内真值"
    assert stored["token"] == "NAMED-126"


def test_null_placeholder_does_not_erase_secret(app: ApiApp, database: Path) -> None:
    insert_plugin(database, "vault", VAULT_SCHEMA)
    call(
        app,
        "PUT",
        config_path("vault"),
        CallOptions(body={"path": "D:/MAA", "custom_field": "REAL-126"}),
    )

    response = call(
        app,
        "PUT",
        config_path("vault"),
        CallOptions(body={"path": "D:/V2", "custom_field": None}),
    )
    assert response.status == 200
    assert body_of(response)["config"]["custom_field"] is None

    assert stored_plugin_config(database, "vault")["custom_field"] == "REAL-126", "null 占位不落库"

    # 变更账只记真实改动的键：null 标记不产生「改值」行，修订号照常递增
    assert revisions(database)[-1] == (
        "vault",
        2,
        "applied",
        {"added": {}, "removed": {}, "changed": {"path": {"from": "D:/MAA", "to": "D:/V2"}}},
    )


def test_explicit_new_secret_overwrites(app: ApiApp, database: Path) -> None:
    insert_plugin(database, "vault", VAULT_SCHEMA)
    call(
        app,
        "PUT",
        config_path("vault"),
        CallOptions(body={"path": "D:/MAA", "custom_field": "REAL-126"}),
    )

    overwrite = call(
        app,
        "PUT",
        config_path("vault"),
        CallOptions(body={"path": "D:/MAA", "custom_field": "NEW-126"}),
    )
    assert overwrite.status == 200
    assert body_of(overwrite)["config"]["custom_field"] is None
    assert stored_plugin_config(database, "vault")["custom_field"] == "NEW-126", "显式新值可覆盖"
