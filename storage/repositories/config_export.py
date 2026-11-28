"""配置导出的数据收集：settings 全量键值（不含凭据键）与 plugins 概要。

JSON 文件导出（storage.db.backup_retention）与 HTTP zip 导出（core.api.export_api）
共用这一份收集器，两条路径的内容口径不会漂移；哪些键算凭据由
storage.repositories.credentials 统一判定，命中键不出库门
（docs/04-契约-接口.md 资源与导出：凭据键不入配置导出）。
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict

from storage.repositories.credentials import SECRET_SETTING_KEYS, is_credential_key


class PluginSummaryRow(TypedDict):
    """plugins 表一行的导出概要形态。"""

    id: str
    version: str
    enabled: bool


def collect_export_data(
    connection: sqlite3.Connection,
) -> tuple[dict[str, str], list[PluginSummaryRow]]:
    """收集 settings 全量键值（不含凭据键）与 plugins 概要，均按 key 排序。"""
    values = {
        str(row[0]): str(row[1])
        for row in connection.execute("SELECT key, value FROM settings ORDER BY key")
        if not is_credential_key(str(row[0]))
    }
    plugins: list[PluginSummaryRow] = [
        {"id": str(row[0]), "version": str(row[1]), "enabled": bool(row[2])}
        for row in connection.execute("SELECT id, version, enabled FROM plugins ORDER BY id")
    ]
    return values, plugins


__all__ = ["SECRET_SETTING_KEYS", "PluginSummaryRow", "collect_export_data"]
