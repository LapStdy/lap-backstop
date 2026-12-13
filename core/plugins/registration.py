"""装配期插件登记：把已发现插件的 manifest 元数据幂等写入 plugins 表。

插件模块只在 worker 子进程里导入（ADR 0010），内核进程只读 manifest；登记行是
配置与 schema 端点的数据来源（docs/03-数据模型与接口.md plugins 一节）。manifest
不合法或契约版本不覆盖内核的插件不登记，与插件宿主的拒绝口径一致。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from contracts import Logger
from contracts.manifest import ErrorMapEntry, Manifest, Requires
from core.plugins.errors import PluginContractError
from core.plugins.loader import load_manifest
from core.plugins.rpc_host import installed_plugin_ids
from storage.repositories.plugins import PluginManifestRepository, PluginManifestRow

REGISTER_SKIPPED_EVENT = "plugin.register_skipped"


def register_discovered_plugins(
    connection: sqlite3.Connection,
    plugins_root: Path,
    *,
    at: datetime,
    log: Logger | None = None,
) -> None:
    """登记插件目录里发现的每个插件；manifest 不合法的插件跳过。

    Raises:
        sqlite3.Error: 写库失败，由调用方决定启动是否继续。
    """
    repository = PluginManifestRepository(connection)
    for plugin_id in installed_plugin_ids(plugins_root):
        manifest = _discovered_manifest(plugins_root, plugin_id, log)
        if manifest is not None:
            repository.register(_manifest_row(plugins_root, manifest), at=at)


def _discovered_manifest(plugins_root: Path, plugin_id: str, log: Logger | None) -> Manifest | None:
    """读 manifest；校验失败按该插件不登记处理，不影响其余插件与内核启动。"""
    try:
        return load_manifest(plugins_root, plugin_id)
    except PluginContractError as error:
        if log is not None:
            log.warn({"event": REGISTER_SKIPPED_EVENT, "plugin_id": plugin_id, "error": str(error)})
        return None


def _manifest_row(plugins_root: Path, manifest: Manifest) -> PluginManifestRow:
    return PluginManifestRow(
        id=manifest.id,
        name=manifest.name,
        version=manifest.version,
        api_version=manifest.api_version,
        capabilities=tuple(capability.value for capability in manifest.capabilities),
        config_schema=_config_schema(plugins_root, manifest),
        error_map={code: _error_entry(entry) for code, entry in manifest.error_map.items()},
        requirements=_requirements(manifest.requires),
    )


def _config_schema(plugins_root: Path, manifest: Manifest) -> Mapping[str, object]:
    """读 manifest 声明的包内 schema 文件；文件缺失或损坏时登记空 schema，端点仍可读。

    config_schema 路径由 manifest 校验保证是包内相对路径（非绝对、不含 ``..``）。
    """
    path = plugins_root / manifest.id / manifest.config_schema
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, Mapping) else {}


def _error_entry(entry: ErrorMapEntry) -> dict[str, object]:
    return {
        "category": entry.category.value,
        "retryable": entry.retryable,
        "recovery": entry.recovery.value,
        "message": entry.message,
    }


def _requirements(requires: Requires) -> dict[str, object]:
    """requirements 列存 manifest 的 requires 原文（docs/05 的列名对照）。"""
    return {
        "contract": requires.contract,
        "platform": requires.platform,
        "python": requires.python,
        "executables": [
            {"name": executable.name, "min_version": executable.min_version}
            for executable in requires.executables
        ],
    }


__all__ = ["REGISTER_SKIPPED_EVENT", "register_discovered_plugins"]
