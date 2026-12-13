"""环境与插件数据访问：只读列表与详情。

行由内核在 serve 装配期按 manifest 与环境服务写入；本层只读并映射成 JSON 结构。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TypedDict

from storage.repositories.sql import optional_str


class EnvironmentJson(TypedDict):
    """environments 一行的应答形态（docs/03 字段表）。"""

    id: str
    provider_id: str
    name: str
    state: str
    last_probe_at: str | None
    warm_until: str | None
    detail: Mapping[str, Any]


class PluginJson(TypedDict):
    """plugins 一行的应答形态（docs/03 字段表）。"""

    id: str
    name: str
    version: str
    api_version: int
    capabilities: list[Any]
    config_schema: Mapping[str, Any]
    error_map: Mapping[str, Any]
    requirements: Mapping[str, Any]
    enabled: bool
    installed_at: str


_ENVIRONMENT_QUERY = (
    "SELECT id, provider_id, name, state, last_probe_at, warm_until, detail FROM environments"
)


def environment_rows(connection: sqlite3.Connection) -> list[EnvironmentJson]:
    """环境列表；状态语义由 core/environments 维护，这里只读。"""
    rows = connection.execute(f"{_ENVIRONMENT_QUERY} ORDER BY id").fetchall()
    return [_environment_json(row) for row in rows]


def environment_row(connection: sqlite3.Connection, environment_id: str) -> EnvironmentJson | None:
    """按 id 取环境；不存在返回 None。"""
    row = connection.execute(
        f"{_ENVIRONMENT_QUERY} WHERE id = ?",
        (environment_id,),
    ).fetchone()
    return None if row is None else _environment_json(row)


def _environment_json(row: sqlite3.Row) -> EnvironmentJson:
    return {
        "id": str(row["id"]),
        "provider_id": str(row["provider_id"]),
        "name": str(row["name"]),
        "state": str(row["state"]),
        "last_probe_at": optional_str(row["last_probe_at"]),
        "warm_until": optional_str(row["warm_until"]),
        "detail": json.loads(str(row["detail"])),
    }


def plugin_rows(connection: sqlite3.Connection) -> list[PluginJson]:
    """插件列表，按 id 排序；manifest 由内核加载时写入这张表。"""
    rows = connection.execute(f"{_PLUGIN_QUERY} ORDER BY id").fetchall()
    return [_plugin_json(row) for row in rows]


_PLUGIN_QUERY = (
    "SELECT id, name, version, api_version, capabilities, config_schema, "
    "error_map, requirements, enabled, installed_at FROM plugins"
)


def plugin_row(connection: sqlite3.Connection, plugin_id: str) -> PluginJson | None:
    """按 id 取插件；不存在返回 None。"""
    row = connection.execute(f"{_PLUGIN_QUERY} WHERE id = ?", (plugin_id,)).fetchone()
    return None if row is None else _plugin_json(row)


def config_schema(
    connection: sqlite3.Connection,
    plugin_id: str,
    plugins_root: Path,
) -> Mapping[str, Any] | None:
    """插件配置 schema：包内 config.schema.json 为准，缺失时回退登记行。

    登记行由内核装配期按 manifest 写入，内容同样取自包内 schema 文件；包文件是
    常态来源，登记行只是插件不在包目录时的兜底。plugin_id 不是单段目录名、包文件
    读不到或 JSON 损坏都按缺失处理，两处都没有返回 None，调用方跳过校验、保持旧行为。
    """
    package = _package_schema(plugins_root, plugin_id)
    if package is not None:
        return package
    row = plugin_row(connection, plugin_id)
    return None if row is None else row["config_schema"]


# 盘符限定符（如 C:x）在路径拼接时会脱离插件根，与分隔符一并挡在包目录名之外
_DIR_NAME_MARKERS = ("/", "\\", "\0", ":")


def _is_package_dir_name(plugin_id: str) -> bool:
    """plugin_id 是否够格当包目录名：单段、非空、不是 `.`/`..`。

    plugin_id 来自请求体与 URL 路径，未经 manifest 校验；多段、含 `..` 或
    盘符的值拼出的读取路径会越出插件根或落进非包目录。首尾空白先剥掉再判，
    防 Windows 把 `.. ` 归一成 `..`；不合法一律按「包内 schema 缺失」处理，
    走登记行兜底。
    """
    name = plugin_id.strip()
    if not name or name in (".", ".."):
        return False
    return not any(marker in name for marker in _DIR_NAME_MARKERS)


def _package_schema(plugins_root: Path, plugin_id: str) -> Mapping[str, Any] | None:
    """读包内 schema 文件；非法目录名与损坏 JSON 都按 schema 缺失处理，保存不因宿主文件故障中断。"""
    if not _is_package_dir_name(plugin_id):
        return None
    path = plugins_root / plugin_id / "config.schema.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, Mapping) else None


def _plugin_json(row: sqlite3.Row) -> PluginJson:
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "version": str(row["version"]),
        "api_version": int(row["api_version"]),
        "capabilities": json.loads(str(row["capabilities"])),
        "config_schema": json.loads(str(row["config_schema"])),
        "error_map": json.loads(str(row["error_map"])),
        "requirements": json.loads(str(row["requirements"])),
        "enabled": bool(row["enabled"]),
        "installed_at": str(row["installed_at"]),
    }


__all__ = [
    "EnvironmentJson",
    "PluginJson",
    "environment_row",
    "environment_rows",
    "plugin_row",
    "plugin_rows",
]
