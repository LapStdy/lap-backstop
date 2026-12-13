"""插件注册落库：装配期写入 plugins 表，配置与 schema 端点读到数据。

库来自 serve 主路径的真实装配（临时库），插件来自仓库插件目录的临时副本；
端点经真 HTTP 访问，与部署形态一致（docs/03-数据模型与接口.md plugins 一节）。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from core.api.store import TOKEN_KEY
from core.hostops import serve as serve_module
from storage import open_database
from tests.integration.test_serve_api import TOKEN, configure, serve_options

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ID = "fake"
UNKNOWN_ID = "missing"
# installed_at 取固定哨兵：重复装配覆写它与配置，都会在整行比对里暴露。
SENTINEL_INSTALLED_AT = "2020-01-01T00:00:00+00:00"
# 升级后的插件版本与 error_map：都取自包内 manifest，登记行原样落库。
UPGRADED_VERSION = "2.0.0"
ERROR_MAP = {
    "E_PLUGIN_CRASH": {
        "category": "script",
        "retryable": True,
        "recovery": "restart_script",
        "message": "插件进程异常退出",
    }
}

Visitor = Callable[[str, int], None]


def copy_fake_plugin(tmp_path: Path) -> Path:
    """把 fake 插件复制到临时插件根：装配只发现这一个插件，不碰仓库里的其余插件。"""
    plugins_root = tmp_path / "plugins"
    shutil.copytree(REPO_ROOT / "plugins" / PLUGIN_ID, plugins_root / PLUGIN_ID)
    return plugins_root


def manifest_of(plugins_root: Path) -> dict[str, Any]:
    data = json.loads((plugins_root / PLUGIN_ID / "plugin.json").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def package_schema(plugins_root: Path) -> dict[str, Any]:
    data = json.loads((plugins_root / PLUGIN_ID / "config.schema.json").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def http_json(method: str, url: str, body: object | None = None) -> tuple[int, dict[str, Any]]:
    """带令牌发一次请求；4xx 与 2xx 一样读出 JSON 应答。"""
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8"))


def serve_once(data_root: Path, plugins_root: Path, visit: Visitor | None = None) -> int:
    """跑一次有界 serve 装配；HTTP 开始监听时交给 visit，返回进程退出码。"""
    return serve_module.run_serve(
        data_root, serve_options(plugins_root=plugins_root, on_api_listening=visit)
    )


def plugin_rows(data_root: Path) -> list[dict[str, Any]]:
    """直读 plugins 表：端点读到的内容与表里的行对照。"""
    reader = sqlite3.connect(data_root / "backstop.sqlite")
    reader.row_factory = sqlite3.Row
    try:
        rows = reader.execute("SELECT * FROM plugins ORDER BY id").fetchall()
    finally:
        reader.close()
    return [dict(row) for row in rows]


def set_installed_at(data_root: Path, value: str) -> None:
    connection = open_database(data_root / "backstop.sqlite")
    try:
        connection.execute("UPDATE plugins SET installed_at = ?", (value,))
        connection.commit()
    finally:
        connection.close()


def write_manifest(plugins_root: Path, manifest: dict[str, Any]) -> None:
    (plugins_root / PLUGIN_ID / "plugin.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )


def upgrade_fake_plugin(plugins_root: Path) -> dict[str, Any]:
    """把临时插件包升到 2.0.0：manifest 版本与包内 schema 一起换新，返回新 schema。"""
    manifest = manifest_of(plugins_root)
    manifest["version"] = UPGRADED_VERSION
    write_manifest(plugins_root, manifest)
    schema = package_schema(plugins_root)
    schema["properties"]["upgraded_field"] = {"type": "boolean", "default": True}
    (plugins_root / PLUGIN_ID / "config.schema.json").write_text(
        json.dumps(schema), encoding="utf-8"
    )
    return schema


def seed_disabled_row(data_root: Path) -> None:
    """种一条已停用的登记行：装配既不能删掉它，也不能把 enabled 改回 1。"""
    connection = open_database(data_root / "backstop.sqlite")
    try:
        connection.execute(
            "INSERT INTO plugins (id, name, version, api_version, capabilities, config_schema, "
            "error_map, requirements, enabled, installed_at) "
            "VALUES (?, '停用插件', '0.9.0', 1, '[]', '{}', '{}', '{}', 0, ?)",
            (PLUGIN_ID, SENTINEL_INSTALLED_AT),
        )
        connection.commit()
    finally:
        connection.close()


def test_assembly_registers_plugin(tmp_path: Path) -> None:
    plugins_root = copy_fake_plugin(tmp_path)
    data_root = tmp_path / "data"
    configure(data_root, {TOKEN_KEY: TOKEN, "api.host": "127.0.0.1", "api.port": 0})
    seen: dict[str, tuple[int, dict[str, Any]]] = {}

    def visit(host: str, port: int) -> None:
        base = f"http://{host}:{port}/api/v1/plugins/{PLUGIN_ID}"
        seen["config"] = http_json("GET", f"{base}/config")
        seen["schema"] = http_json("GET", f"{base}/schema")

    assert serve_once(data_root, plugins_root, visit) == 0

    manifest = manifest_of(plugins_root)
    rows = plugin_rows(data_root)
    assert [row["id"] for row in rows] == [PLUGIN_ID]
    row = rows[0]
    assert row["name"] == manifest["name"]
    assert row["version"] == manifest["version"]
    assert row["api_version"] == manifest["api_version"]
    assert json.loads(str(row["capabilities"])) == manifest["capabilities"]
    assert json.loads(str(row["config_schema"])) == package_schema(plugins_root)
    assert json.loads(str(row["requirements"]))["contract"] == manifest["requires"]["contract"]
    assert row["enabled"] == 1
    assert datetime.fromisoformat(str(row["installed_at"])).tzinfo is not None
    assert (row["config"], row["config_revision"]) == ("{}", 0)

    assert seen["config"] == (200, {"config": {}, "revision": 0})
    assert seen["schema"] == (200, {"schema": package_schema(plugins_root)})


def test_repeated_assembly_keeps_config(tmp_path: Path) -> None:
    plugins_root = copy_fake_plugin(tmp_path)
    data_root = tmp_path / "data"
    configure(data_root, {TOKEN_KEY: TOKEN, "api.host": "127.0.0.1", "api.port": 0})

    def save(host: str, port: int) -> None:
        base = f"http://{host}:{port}/api/v1/plugins/{PLUGIN_ID}/config"
        assert http_json("PUT", base, {"scenario": "slow"}) == (
            200,
            {"config": {"scenario": "slow"}, "revision": 1},
        )

    assert serve_once(data_root, plugins_root, save) == 0
    set_installed_at(data_root, SENTINEL_INSTALLED_AT)
    before = plugin_rows(data_root)
    assert len(before) == 1
    assert before[0]["installed_at"] == SENTINEL_INSTALLED_AT
    assert (before[0]["config"], before[0]["config_revision"]) == (
        '{"scenario": "slow"}',
        1,
    )

    assert serve_once(data_root, plugins_root) == 0

    assert plugin_rows(data_root) == before


def test_config_roundtrip_after_registration(tmp_path: Path) -> None:
    plugins_root = copy_fake_plugin(tmp_path)
    data_root = tmp_path / "data"
    configure(data_root, {TOKEN_KEY: TOKEN, "api.host": "127.0.0.1", "api.port": 0})
    seen: dict[str, tuple[int, dict[str, Any]]] = {}

    def roundtrip(host: str, port: int) -> None:
        base = f"http://{host}:{port}/api/v1/plugins/{PLUGIN_ID}/config"
        seen["first"] = http_json("PUT", base, {"scenario": "slow"})
        seen["second"] = http_json("PUT", base, {"scenario": "instant", "policy_id": "p-2"})
        seen["read"] = http_json("GET", base)

    assert serve_once(data_root, plugins_root, roundtrip) == 0

    payload = {"scenario": "instant", "policy_id": "p-2"}
    assert seen["first"] == (200, {"config": {"scenario": "slow"}, "revision": 1})
    assert seen["second"] == (200, {"config": payload, "revision": 2})
    assert seen["read"] == (200, {"config": payload, "revision": 2})
    row = plugin_rows(data_root)[0]
    assert json.loads(str(row["config"])) == payload
    assert row["config_revision"] == 2


def test_unknown_plugin_still_404(tmp_path: Path) -> None:
    plugins_root = copy_fake_plugin(tmp_path)
    data_root = tmp_path / "data"
    configure(data_root, {TOKEN_KEY: TOKEN, "api.host": "127.0.0.1", "api.port": 0})
    seen: dict[str, tuple[int, dict[str, Any]]] = {}

    def unknown(host: str, port: int) -> None:
        base = f"http://{host}:{port}/api/v1/plugins/{UNKNOWN_ID}"
        seen["config"] = http_json("GET", f"{base}/config")
        seen["schema"] = http_json("GET", f"{base}/schema")

    assert serve_once(data_root, plugins_root, unknown) == 0
    assert seen["config"][0] == 404
    assert seen["config"][1]["error"]["code"] == "E_NOT_FOUND"
    assert seen["schema"][0] == 404
    assert seen["schema"][1]["error"]["code"] == "E_NOT_FOUND"


def test_upgrade_refreshes_manifest_columns(tmp_path: Path) -> None:
    plugins_root = copy_fake_plugin(tmp_path)
    data_root = tmp_path / "data"
    configure(data_root, {TOKEN_KEY: TOKEN, "api.host": "127.0.0.1", "api.port": 0})
    seen: dict[str, tuple[int, dict[str, Any]]] = {}

    def save(host: str, port: int) -> None:
        base = f"http://{host}:{port}/api/v1/plugins/{PLUGIN_ID}/config"
        assert http_json("PUT", base, {"scenario": "slow"}) == (
            200,
            {"config": {"scenario": "slow"}, "revision": 1},
        )

    assert serve_once(data_root, plugins_root, save) == 0
    set_installed_at(data_root, SENTINEL_INSTALLED_AT)
    upgraded_schema = upgrade_fake_plugin(plugins_root)

    def read_schema(host: str, port: int) -> None:
        url = f"http://{host}:{port}/api/v1/plugins/{PLUGIN_ID}/schema"
        seen["schema"] = http_json("GET", url)

    assert serve_once(data_root, plugins_root, read_schema) == 0

    row = plugin_rows(data_root)[0]
    assert row["version"] == UPGRADED_VERSION
    assert json.loads(str(row["config_schema"])) == upgraded_schema
    assert seen["schema"] == (200, {"schema": upgraded_schema})
    assert (row["config"], row["config_revision"]) == ('{"scenario": "slow"}', 1)
    assert row["installed_at"] == SENTINEL_INSTALLED_AT


def test_assembly_keeps_disabled_row(tmp_path: Path) -> None:
    plugins_root = copy_fake_plugin(tmp_path)
    data_root = tmp_path / "data"
    configure(data_root, {TOKEN_KEY: TOKEN, "api.host": "127.0.0.1", "api.port": 0})
    seed_disabled_row(data_root)

    assert serve_once(data_root, plugins_root) == 0

    rows = plugin_rows(data_root)
    assert [row["id"] for row in rows] == [PLUGIN_ID]
    assert rows[0]["enabled"] == 0


def test_assembly_registers_error_map(tmp_path: Path) -> None:
    plugins_root = copy_fake_plugin(tmp_path)
    manifest = manifest_of(plugins_root)
    manifest["error_map"] = ERROR_MAP
    write_manifest(plugins_root, manifest)
    data_root = tmp_path / "data"
    configure(data_root, {TOKEN_KEY: TOKEN, "api.host": "127.0.0.1", "api.port": 0})

    assert serve_once(data_root, plugins_root) == 0

    row = plugin_rows(data_root)[0]
    assert json.loads(str(row["error_map"])) == ERROR_MAP
