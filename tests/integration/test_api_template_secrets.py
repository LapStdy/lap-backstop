"""模板 config 的凭据遮蔽与回写保护：读取置 null、往返不擦库（docs/05 密钥行）。"""

from __future__ import annotations

import json
from collections.abc import Iterator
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
CANARY = "CANARY-126"
CANARY_NESTED = "K2-126"
NEW_SECRET = "NEW-126"
TEMPLATES_PATH = "/api/v1/job-templates"
SECRET_CONFIG: dict[str, Any] = {
    "token": CANARY,
    "stage": "1-7",
    "nested": {"api_key": CANARY_NESTED},
}
TEMPLATE_BODY: dict[str, Any] = {
    "name": "夜间",
    "plugin_id": "fake",
    "environment_id": "env-1",
    "config": SECRET_CONFIG,
}
# 包级 schema 声明的 writeOnly 字段：键名不命中规则，全靠声明命中
PACKAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "custom_field": {"type": "string", "writeOnly": True},
        "visible": {"type": "string"},
    },
}


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Path]:
    # 库放在 data/ 下：data_root 的父目录才是插件根（docs/07-行为-宿主与运维.md 路径布局）
    path = tmp_path / "data" / "state.db"
    path.parent.mkdir(parents=True)
    connection = open_database(path)
    try:
        migrate(connection)
        put_settings(connection, {TOKEN_KEY: TOKEN}, at=NOW)
    finally:
        connection.close()
    yield path


@pytest.fixture
def app(database: Path) -> ApiApp:
    return ApiApp(database, clock=VirtualClock(NOW))


def call(app: ApiApp, method: str, path: str, body: dict[str, Any] | None = None) -> ApiResponse:
    headers = {"authorization": f"Bearer {TOKEN}"}
    raw = b"" if body is None else json.dumps(body).encode("utf-8")
    return app.handle(ApiRequest(method, path, {}, headers, raw))


def template_of(response: ApiResponse) -> dict[str, Any]:
    assert isinstance(response.payload, dict)
    row = response.payload["job_template"]
    assert isinstance(row, dict)
    return row


def stored_config(database: Path, template_id: str) -> dict[str, Any]:
    """直查 job_templates.config 列：遮蔽只发生在出口，库内必须保留原值。"""
    connection = open_database(database)
    try:
        row = connection.execute(
            "SELECT config FROM job_templates WHERE id = ?", (template_id,)
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    return json.loads(str(row[0]))


def write_package_schema(tmp_path: Path) -> None:
    package_dir = tmp_path / "plugins" / "fake"
    package_dir.mkdir(parents=True)
    (package_dir / "config.schema.json").write_text(json.dumps(PACKAGE_SCHEMA), encoding="utf-8")


def test_create_and_read_mask_credential_keys(app: ApiApp, database: Path) -> None:
    created = call(app, "POST", TEMPLATES_PATH, TEMPLATE_BODY)
    assert created.status == 201
    template_id = template_of(created)["id"]

    for response in (created, call(app, "GET", f"{TEMPLATES_PATH}/{template_id}")):
        config = template_of(response)["config"]
        assert config["token"] is None, "凭据键只应回键名，值为 null"
        assert config["nested"]["api_key"] is None
        assert config["stage"] == "1-7", "非凭据键原样回显"
    listing = call(app, "GET", TEMPLATES_PATH)
    assert isinstance(listing.payload, dict)
    rows = listing.payload["job_templates"]
    assert rows[0]["config"]["token"] is None

    stored = stored_config(database, str(template_id))
    assert stored["token"] == CANARY, "库内保留原值，遮蔽只发生在应答"
    assert stored["nested"]["api_key"] == CANARY_NESTED


def test_plain_config_is_echoed_unchanged(app: ApiApp) -> None:
    body = {**TEMPLATE_BODY, "config": {"stage": "1-7", "times": 2}}

    response = call(app, "POST", TEMPLATES_PATH, body)
    assert response.status == 201
    config = template_of(response)["config"]

    assert list(config) == ["stage", "times"], "键序与结构不变"
    assert config == {"stage": "1-7", "times": 2}


def test_put_roundtrip_keeps_stored_secret(app: ApiApp, database: Path) -> None:
    created = call(app, "POST", TEMPLATES_PATH, TEMPLATE_BODY)
    template_id = str(template_of(created)["id"])
    snapshot = template_of(call(app, "GET", f"{TEMPLATES_PATH}/{template_id}"))

    response = call(app, "PUT", f"{TEMPLATES_PATH}/{template_id}", {"config": snapshot["config"]})
    assert response.status == 200
    assert template_of(response)["config"]["token"] is None

    stored = stored_config(database, template_id)
    assert stored["token"] == CANARY, "GET 应答的 null 占位回写不落库"
    assert (
        template_of(call(app, "GET", f"{TEMPLATES_PATH}/{template_id}"))["config"]["token"] is None
    )


def test_put_explicit_new_secret_overwrites(app: ApiApp, database: Path) -> None:
    created = call(app, "POST", TEMPLATES_PATH, TEMPLATE_BODY)
    template_id = str(template_of(created)["id"])

    response = call(
        app, "PUT", f"{TEMPLATES_PATH}/{template_id}", {"config": {"token": NEW_SECRET}}
    )
    assert response.status == 200
    assert stored_config(database, template_id) == {"token": NEW_SECRET}

    # 整份替换语义不变：省略非凭据键即删除，库里不出现 null
    call(
        app,
        "PUT",
        f"{TEMPLATES_PATH}/{template_id}",
        {"config": {"token": NEW_SECRET, "stage": "1-7"}},
    )
    call(app, "PUT", f"{TEMPLATES_PATH}/{template_id}", {"config": {"token": NEW_SECRET}})
    stored = stored_config(database, template_id)
    assert stored == {"token": NEW_SECRET}
    assert "null" not in json.dumps(stored)


def test_package_schema_write_only_is_masked(app: ApiApp, database: Path, tmp_path: Path) -> None:
    write_package_schema(tmp_path)
    body = {
        "name": "夜间",
        "plugin_id": "fake",
        "environment_id": "env-1",
        "config": {"custom_field": CANARY, "visible": "ok"},
    }

    created = call(app, "POST", TEMPLATES_PATH, body)
    assert created.status == 201
    template_id = str(template_of(created)["id"])
    config = template_of(created)["config"]

    assert config["custom_field"] is None, "writeOnly 声明键不回显"
    assert config["visible"] == "ok", "同 schema 未声明键原样回显"
    assert (
        template_of(call(app, "GET", f"{TEMPLATES_PATH}/{template_id}"))["config"]["custom_field"]
        is None
    )
