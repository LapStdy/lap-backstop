"""作业模板端点：CRUD（端点见 docs/04-契约-接口.md，job_templates 字段表见 docs/03）。

config 的结构由 plugin_id 对应的插件 schema 决定，保存前按该 schema 校验
声明字段、未声明字段原样保存；recovery_policy 是内核定义的恢复预算，保存前
按执行期同一口径整读一遍，越界或非法组合不落库；verification_policy 是内核
定义的类型（ADR 0003），创建时生成缺省策略，请求携带时按形状校验。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from contracts import ContractError, ErrorCode, EvidenceKind
from core.api import catalog_store, registry_store
from core.api.catalog_store import TemplateJson
from core.api.ctx import RequestCtx, body_object, plugins_root
from core.api.fields import require_bool, require_object, require_text
from core.api.plugins_api import reject_schema_violation
from core.api.wire import ApiResponse, check_if_match, content_etag
from core.recovery.policy import RecoveryPolicy, RecoveryPolicyError
from core.text_limits import NAME_MAX_CHARS
from storage.db.transaction import transaction
from storage.repositories.credentials import mask_null, restore_masked

_FIELDS = frozenset(
    {
        "name",
        "plugin_id",
        "environment_id",
        "config",
        "config_schema_version",
        "verification_policy",
        "recovery_policy",
        "enabled",
    }
)
_REQUIRED = ("name", "plugin_id", "environment_id")
_POLICY_FIELDS = frozenset({"id", "verifier_plugin_id", "required_evidence", "params"})
_EVIDENCE_KINDS = frozenset(kind.value for kind in EvidenceKind)


def list_templates(ctx: RequestCtx) -> ApiResponse:
    """模板列表，按创建时间排序；config 的凭据键在应答里置 null。"""
    rows = [_masked_row(row, ctx) for row in catalog_store.template_rows(ctx.connection)]
    return ApiResponse(status=200, payload={"job_templates": rows})


def get_template(ctx: RequestCtx) -> ApiResponse:
    """模板详情；应答带内容 ETag（按库内原值算），config 凭据键置 null。"""
    row = _require_template_row(ctx)
    return ApiResponse(
        status=200,
        payload={"job_template": _masked_row(row, ctx)},
        etag=content_etag(row),
    )


def create_template(ctx: RequestCtx) -> ApiResponse:
    """新建模板；字段缺省取空 payload 与启用态，config 按插件 schema 校验。

    新建没有旧值可还原：config 里显式给出的 null 照常保存，应答里凭据键
    按 docs/05 密钥行置 null。
    """
    values = template_values(body_object(ctx), existing=None)
    reject_schema_violation(ctx, values["plugin_id"], values["config"])
    template_id = uuid4().hex
    with transaction(ctx.connection):
        catalog_store.insert_template(
            ctx.connection, {**values, "id": template_id}, at=ctx.clock.utc_now()
        )
    row = catalog_store.template_row(ctx.connection, template_id)
    if row is None:
        raise ContractError(ErrorCode.INTERNAL, "模板写入后读不到")
    return ApiResponse(
        status=201,
        payload={"job_template": _masked_row(row, ctx)},
        etag=content_etag(row),
    )


def put_template(ctx: RequestCtx) -> ApiResponse:
    """整行替换修改；带 If-Match 时校验当前 ETag，合并后的 config 按插件 schema 校验。

    GET 应答里凭据键是 null 占位：回写前按库内当前行把占位还原成旧值，
    显式新值照常覆盖（docs/05 密钥行）。
    """
    row = _require_template_row(ctx)
    check_if_match(ctx.headers.get("if-match"), content_etag(row))
    values = template_values(body_object(ctx), existing=row)
    values["config"] = restore_masked(
        values["config"],
        row["config"],
        registry_store.config_schema(ctx.connection, row["plugin_id"], plugins_root(ctx)),
    )
    reject_schema_violation(ctx, values["plugin_id"], values["config"])
    with transaction(ctx.connection):
        updated = catalog_store.update_template(
            ctx.connection,
            ctx.params["id"],
            values,
            at=ctx.clock.utc_now(),
        )
    if not updated:
        raise ContractError(ErrorCode.NOT_FOUND, f"模板不存在：{ctx.params['id']}")
    updated_row = _require_template_row(ctx)
    return ApiResponse(
        status=200,
        payload={"job_template": _masked_row(updated_row, ctx)},
        etag=content_etag(updated_row),
    )


def delete_template(ctx: RequestCtx) -> ApiResponse:
    """删除模板；仍被调度或运行引用时按 E_CONFLICT 拒绝。"""
    _require_template_row(ctx)
    try:
        with transaction(ctx.connection):
            removed = catalog_store.delete_template(ctx.connection, ctx.params["id"])
    except sqlite3.IntegrityError as error:
        raise ContractError(ErrorCode.CONFLICT, "模板仍被调度或运行记录引用，不能删除") from error
    if not removed:
        raise ContractError(ErrorCode.NOT_FOUND, f"模板不存在：{ctx.params['id']}")
    return ApiResponse(status=204, payload=None)


def template_values(
    body: Mapping[str, Any],
    existing: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """把请求体并进默认值或既有行，校验成完整列值。"""
    merged = _default_values() if existing is None else dict(existing)
    for key, value in body.items():
        if key not in _FIELDS:
            raise ContractError(ErrorCode.BAD_REQUEST, f"未知字段：{key}")
        merged[key] = value
    if existing is None:
        missing = [key for key in _REQUIRED if key not in merged]
        if missing:
            raise ContractError(ErrorCode.BAD_REQUEST, f"缺少必填字段：{', '.join(missing)}")
    _normalize(merged)
    if "recovery_policy" in body:
        _check_recovery_budget(merged["recovery_policy"])
    if "verification_policy" in body:
        merged["verification_policy"] = _policy_values(body["verification_policy"])
    elif existing is None:
        merged["verification_policy"] = _default_policy(merged["plugin_id"])
    return merged


def _default_values() -> dict[str, Any]:
    return {
        "config": {},
        "config_schema_version": "1",
        "recovery_policy": {},
        "enabled": True,
    }


def _normalize(merged: dict[str, Any]) -> None:
    for key in ("plugin_id", "environment_id", "config_schema_version"):
        merged[key] = require_text(merged, key)
    merged["name"] = require_text(merged, "name", max_chars=NAME_MAX_CHARS)
    for key in ("config", "recovery_policy"):
        merged[key] = dict(require_object(merged, key))
    merged["enabled"] = require_bool(merged, "enabled")


def _check_recovery_budget(value: Mapping[str, Any]) -> None:
    """恢复预算按执行期同一口径整读一遍：越界或非法组合不落库。

    Raises:
        ContractError: 预算超出允许范围或字段非法，错误码 E_CONFIG。
    """
    try:
        RecoveryPolicy.from_mapping(value)
    except RecoveryPolicyError as error:
        raise ContractError(ErrorCode.CONFIG, str(error)) from error


def _default_policy(plugin_id: str) -> dict[str, Any]:
    """缺省验证策略：id 由模板创建生成；证据种类不强制，验证器随模板插件解析。"""
    return {
        "id": uuid4().hex,
        "verifier_plugin_id": plugin_id,
        "required_evidence": [],
        "params": {},
    }


def _policy_values(value: object) -> dict[str, Any]:
    """校验请求携带的验证策略，按 ADR 0003 的形状归一成完整策略。

    Raises:
        ContractError: 不是 JSON 对象、含未知字段，或必填字段缺失、类型不符。
    """
    if not isinstance(value, dict):
        raise ContractError(ErrorCode.BAD_REQUEST, "字段 verification_policy 必须是 JSON 对象")
    unknown = sorted(set(value) - _POLICY_FIELDS)
    if unknown:
        raise ContractError(
            ErrorCode.BAD_REQUEST,
            f"verification_policy 含未知字段：{', '.join(unknown)}",
        )
    return {
        "id": _require_policy_text(value, "id"),
        "verifier_plugin_id": _require_policy_text(value, "verifier_plugin_id"),
        "required_evidence": _require_policy_evidence(value),
        "params": _require_policy_params(value),
    }


def _require_policy_text(policy: Mapping[str, Any], field: str) -> str:
    value = policy.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ContractError(
            ErrorCode.BAD_REQUEST,
            f"verification_policy.{field} 必须是非空字符串",
        )
    return value


def _require_policy_evidence(policy: Mapping[str, Any]) -> list[str]:
    value = policy.get("required_evidence")
    kinds = "、".join(sorted(_EVIDENCE_KINDS))
    if not isinstance(value, list) or not value:
        raise ContractError(
            ErrorCode.BAD_REQUEST,
            f"verification_policy.required_evidence 必须是数组，取值必须是 {kinds} 之一，至少一项",
        )
    unknown = [item for item in value if not isinstance(item, str) or item not in _EVIDENCE_KINDS]
    if unknown:
        raise ContractError(
            ErrorCode.BAD_REQUEST,
            "verification_policy.required_evidence 含未知证据种类："
            + f"{', '.join(repr(item) for item in unknown)}；取值必须是 {kinds} 之一",
        )
    return list(value)


def _require_policy_params(policy: Mapping[str, Any]) -> dict[str, Any]:
    value = policy.get("params")
    if not isinstance(value, dict):
        raise ContractError(ErrorCode.BAD_REQUEST, "verification_policy.params 必须是 JSON 对象")
    return dict(value)


def _require_template_row(ctx: RequestCtx) -> TemplateJson:
    row = catalog_store.template_row(ctx.connection, ctx.params["id"])
    if row is None:
        raise ContractError(ErrorCode.NOT_FOUND, f"模板不存在：{ctx.params['id']}")
    return row


def _masked_row(row: TemplateJson, ctx: RequestCtx) -> TemplateJson:
    """模板行应答形态：config 按行 plugin_id 的 schema 判定凭据键后置 null。

    ETag 与内部读取仍用库内原值（catalog_store 不投影），只有应答这一层走
    凭据判定（storage.repositories.credentials）。
    """
    schema = registry_store.config_schema(ctx.connection, row["plugin_id"], plugins_root(ctx))
    return {**row, "config": mask_null(row["config"], schema)}


__all__ = [
    "create_template",
    "delete_template",
    "get_template",
    "list_templates",
    "put_template",
    "template_values",
]
