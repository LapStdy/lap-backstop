"""插件登记仓储：把 manifest 元数据写进 plugins 表。

配置列 config 与 config_revision 由迁移给默认值，登记只写 manifest 元数据；
已存在的行原样保留，重复登记不覆盖配置、修订号与首次登记时刻。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from storage.repositories.iso_time import format_at
from storage.repositories.json_columns import dump_json


@dataclass(frozen=True, slots=True)
class PluginManifestRow:
    """一条待登记的插件 manifest：JSON 列按对象给出，落库时统一序列化。"""

    id: str
    name: str
    version: str
    api_version: int
    capabilities: tuple[str, ...]
    config_schema: Mapping[str, object]
    error_map: Mapping[str, object]
    requirements: Mapping[str, object]


class PluginManifestRepository:
    """plugins 表的 manifest 元数据写入；配置列的读写归 PluginConfigRepository。"""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def register(self, row: PluginManifestRow, *, at: datetime) -> None:
        """登记插件；行已存在时不做任何改动。

        Raises:
            sqlite3.Error: 写库失败，由调用方决定启动是否继续。
        """
        self._connection.execute(
            "INSERT INTO plugins (id, name, version, api_version, capabilities, config_schema, "
            "error_map, requirements, enabled, installed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?) "
            "ON CONFLICT (id) DO NOTHING",
            (
                row.id,
                row.name,
                row.version,
                row.api_version,
                json.dumps(list(row.capabilities), ensure_ascii=False),
                dump_json(row.config_schema),
                dump_json(row.error_map),
                dump_json(row.requirements),
                format_at(at),
            ),
        )


__all__ = ["PluginManifestRepository", "PluginManifestRow"]
