"""插件配置端点：schema 与当前配置的读改（docs/04-契约-接口.md HTTP API）。

schema 由插件包内 config.schema.json 提供、plugins 表登记行兜底；config 的
payload 在保存前按该 schema 校验声明的字段，未声明字段原样保存（前向兼容）。
config 里的凭据键在应答里置 null，PUT 的 null 占位按库内当前值还原——
判定与回写投影见 storage.repositories.credentials（docs/05 密钥行）。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from contracts import ContractError, ErrorCode
from core.api import registry_store
from core.api.ctx import RequestCtx, body_object, plugins_root
from core.api.wire import ApiResponse, check_if_match, content_etag
from core.plugins.config_validation import validate_config
from storage.db.transaction import transaction
from storage.repositories.credentials import mask_null, restore_masked
from storage.repositories.plugin_config import PluginConfigRepository, PluginConfigRow


def get_plugin_schema(ctx: RequestCtx) -> ApiResponse:
    """插件配置 JSON Schema；契约以 plugins.config_schema 为准。"""
    row = registry_store.plugin_row(ctx.connection, ctx.params["id"])
    if row is None:
        raise ContractError(ErrorCode.NOT_FOUND, f"插件不存在：{ctx.params['id']}")
    return ApiResponse(status=200, payload={"schema": row["config_schema"]})


def get_plugin_config(ctx: RequestCtx) -> ApiResponse:
    """当前插件配置与修订号；应答带内容 ETag（按库内原值算），凭据键置 null。"""
    row = _require_config(ctx)
    schema = registry_store.config_schema(ctx.connection, ctx.params["id"], plugins_root(ctx))
    return ApiResponse(
        status=200,
        payload=_masked_payload(row, schema),
        etag=content_etag(_payload(row)),
    )


def put_plugin_config(ctx: RequestCtx) -> ApiResponse:
    """整份覆盖当前配置；带 If-Match 时校验修订版本，成功返回新修订号。

    GET 应答里凭据键是 null 占位：保存前按库内当前配置把占位还原成旧值，
    显式新值照常覆盖；校验对象是还原后的完整 config（docs/05 密钥行）。

    Raises:
        ContractError: 插件不存在（E_NOT_FOUND）、If-Match 不符（E_CONFLICT）、
            请求体不是 JSON 对象（E_BAD_REQUEST）、未通过插件 schema（E_CONFIG）。
    """
    current = _require_config(ctx)
    check_if_match(ctx.headers.get("if-match"), content_etag(_payload(current)))
    config = body_object(ctx)
    schema = registry_store.config_schema(ctx.connection, ctx.params["id"], plugins_root(ctx))
    config = restore_masked(config, current.config, schema)
    reject_schema_violation(ctx, ctx.params["id"], config)
    with transaction(ctx.connection):
        saved = PluginConfigRepository(ctx.connection).save(
            ctx.params["id"], config, at=ctx.clock.utc_now()
        )
    if saved is None:
        raise ContractError(ErrorCode.NOT_FOUND, f"插件不存在：{ctx.params['id']}")
    return ApiResponse(
        status=200,
        payload=_masked_payload(saved, schema),
        etag=content_etag(_payload(saved)),
    )


def reject_schema_violation(ctx: RequestCtx, plugin_id: str, config: object) -> None:
    """按插件 schema 校验配置 payload；不通过抛 E_CONFIG，message 指出第一个出错字段。

    schema 以插件包内 config.schema.json 为准，包目录缺失时回退 plugins 登记行；
    两处都没有（或不含受支持关键字）时跳过校验、保持旧行为。只校验 schema 声明
    的字段，未知键不拒绝（docs/04-契约-接口.md 未知字段原样回写的前向兼容口径）；读包文件
    在调用方的事务外进行。
    """
    schema = registry_store.config_schema(ctx.connection, plugin_id, plugins_root(ctx))
    errors = validate_config(config, schema)
    if errors:
        raise ContractError(ErrorCode.CONFIG, f"配置校验失败：{errors[0]}")


def _require_config(ctx: RequestCtx) -> PluginConfigRow:
    row = PluginConfigRepository(ctx.connection).get(ctx.params["id"])
    if row is None:
        raise ContractError(ErrorCode.NOT_FOUND, f"插件不存在：{ctx.params['id']}")
    return row


def _payload(row: PluginConfigRow) -> dict[str, object]:
    return {"config": dict(row.config), "revision": row.revision}


def _masked_payload(row: PluginConfigRow, schema: Mapping[str, Any] | None) -> dict[str, object]:
    """应答形态：config 凭据键置 null；ETag 仍按 _payload 的库内原值算，口径不变。"""
    return {"config": mask_null(row.config, schema), "revision": row.revision}


__all__ = [
    "get_plugin_config",
    "get_plugin_schema",
    "put_plugin_config",
    "reject_schema_violation",
]
