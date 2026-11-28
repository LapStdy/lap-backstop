"""导出端点：配置、模板、调度与运行摘要的 zip（docs/04-契约-接口.md GET /export）。

zip 在内存组装，不往数据目录写临时文件；条目内容与 JSON 文件导出共用
同一收集器，口径不会漂移。凭据键不入包：settings 由收集器统一过滤，
模板 config 按行 plugin_id 的 schema 判定后整键剔除（docs/04-契约-接口.md 资源与导出）。
"""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path

from contracts import Clock
from core.api import catalog_store, registry_store, run_store
from core.api.catalog_store import TemplateJson
from core.api.ctx import RequestCtx, plugins_root
from core.api.wire import ApiResponse, BinaryBody
from storage.db.backup import TIMESTAMP_FORMAT
from storage.repositories.config_export import collect_export_data
from storage.repositories.credentials import strip_keys
from storage.repositories.iso_time import format_at


@dataclass(frozen=True, slots=True)
class ExportBundle:
    """一次导出的成品：zip 字节与下载文件名。"""

    filename: str
    body: bytes


def get_export(ctx: RequestCtx) -> ApiResponse:
    """导出 zip：settings、plugins、job_templates、schedules、runs 摘要。

    Raises:
        sqlite3.Error: 导出过程中的数据库读失败，由应用层按 500 与
            可读 message 应答。
    """
    bundle = build_export(ctx.connection, clock=ctx.clock, plugins_root=plugins_root(ctx))
    return ApiResponse(
        status=200,
        payload=None,
        binary=BinaryBody(
            content_type="application/zip", data=bundle.body, filename=bundle.filename
        ),
    )


def build_export(
    connection: sqlite3.Connection, *, clock: Clock, plugins_root: Path
) -> ExportBundle:
    """组装导出 zip：五个 JSON 条目，键名与对应端点应答一致。

    模板 config 的凭据键整键剔除：schema 按行 plugin_id 解析（包内文件为准，
    登记行兜底，两处都没有按名字规则判定）。
    """
    created_at = clock.utc_now().astimezone(UTC)
    values, plugins = collect_export_data(connection)
    templates = [
        _stripped_row(row, connection, plugins_root)
        for row in catalog_store.template_rows(connection)
    ]
    entries: dict[str, dict[str, object]] = {
        "settings.json": {"created_at": format_at(created_at), "values": values},
        "plugins.json": {"created_at": format_at(created_at), "plugins": plugins},
        "job-templates.json": {
            "created_at": format_at(created_at),
            "job_templates": templates,
        },
        "schedules.json": {
            "created_at": format_at(created_at),
            "schedules": catalog_store.schedule_rows(connection),
        },
        "runs.json": {
            "created_at": format_at(created_at),
            "runs": run_store.run_summary_rows(connection),
        },
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, payload in entries.items():
            archive.writestr(name, _dump(payload))
    stamp = created_at.strftime(TIMESTAMP_FORMAT)
    return ExportBundle(
        filename=f"lap-backstop-export-{stamp}.zip",
        body=buffer.getvalue(),
    )


def _stripped_row(
    row: TemplateJson, connection: sqlite3.Connection, plugins_root: Path
) -> dict[str, object]:
    """模板行的导出形态：config 命中凭据的键整键剔除，其余字段原样。"""
    schema = registry_store.config_schema(connection, row["plugin_id"], plugins_root)
    return {**row, "config": strip_keys(row["config"], schema)}


def _dump(payload: Mapping[str, object]) -> str:
    """条目 JSON 编码；键排序与端点应答同一口径。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


__all__ = ["ExportBundle", "build_export", "get_export"]
