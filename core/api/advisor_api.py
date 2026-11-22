"""AI 建议端点：POST /advisor/suggest 的入口校验、服务转发与应答映射。

入口只做信封级校验与转发：缺席三路径（未启用、未配置、未装配）返回 200 与
disabled 弃权应答；缓存、预算、并发槽、审计与事件全部由 AdvisorService 落盘，
本模块不写 run_events 与 advisor_calls。evidence 只收相对 POSIX 路径，避免借
API 读宿主任意文件；context 原样转发，脱敏属证据组装环节。
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import replace
from typing import Any, Final
from uuid import uuid4

from contracts import (
    Advisor,
    AdvisorRequest,
    AdvisorResponse,
    AdvisorStatus,
    ContractError,
    ErrorCode,
)
from core.advisor.config import AdvisorConfig, resolve_config
from core.advisor.schemas import RESPONSE_SCHEMAS
from core.advisor.service import AdvisorService
from core.api import store
from core.api.ctx import RequestCtx, body_object
from core.api.runs_api import require_run
from core.api.wire import ApiResponse

_ALLOWED_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "kind",
        "context",
        "evidence",
        "budget",
        "job_run_id",
        "plugin_id",
        "call_id",
        "deadline_ms",
        "schema_version",
    }
)
# 与 docs/04 输入契约一致：缺省 20 秒，取值 1–120000。
DEADLINE_DEFAULT_MS: Final[int] = 20_000
DEADLINE_MIN_MS: Final[int] = 1
DEADLINE_MAX_MS: Final[int] = 120_000
# 契约版本单一值（docs/04）：入口只收 1，其余显式值拒绝。
SCHEMA_VERSION: Final[int] = 1
_DRIVE_PREFIX: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z]:")


def post_advisor_suggest(ctx: RequestCtx, *, advisor: Advisor | None = None) -> ApiResponse:
    """请求一次 AI 建议；缺席三路径返回 200 与 disabled 弃权应答。

    校验顺序：请求体形态 → 运行存在 → advisor.* 配置，非法一律 4xx 且不落
    advisor_calls。advisor 未装配时按缺席直接应答；已装配时仍经 AdvisorService
    走完整的编排路径（关闭与缺配置的事件也由它写）。不做第二层超时与重试。

    Args:
        ctx: 请求上下文；body 必须是已解析的 JSON 对象。
        advisor: 内核装配的 Advisor 能力；None 表示未装配。

    Returns:
        200 应答：suggestion 七字段 + disabled 布尔。

    Raises:
        ContractError: 请求体非法（E_BAD_REQUEST）、运行不存在（E_NOT_FOUND）
            或 advisor.* 配置非法（E_CONFIG）。
    """
    request = _parse_request(body_object(ctx))
    _require_request_run(ctx, request)
    config = _resolve_config(ctx.connection)
    request = replace(request, call_id=request.call_id or uuid4().hex)
    if advisor is None:
        return _suggest_response(_absent_response(request.call_id), disabled=True)
    service = AdvisorService(ctx.connection, ctx.clock, config, advisor)
    response = service.advise(request, run_id=request.job_run_id or None)
    return _suggest_response(response, disabled=not (config.enabled and config.configured))


def _parse_request(body: dict[str, Any]) -> AdvisorRequest:
    """请求体到契约请求；未知字段、类型不符与路径形态非法按 E_BAD_REQUEST 拒绝。

    Raises:
        ContractError: 形态非法，错误码 E_BAD_REQUEST；消息点名 offending 字段。
    """
    unknown = sorted(set(body) - _ALLOWED_FIELDS)
    if unknown:
        raise _bad_request(f"请求体包含未知字段：{'、'.join(unknown)}")
    kind = body.get("kind")
    if not isinstance(kind, str) or kind not in RESPONSE_SCHEMAS:
        raise _bad_request("kind 必须是五个能力之一：" + "、".join(sorted(RESPONSE_SCHEMAS)))
    return AdvisorRequest(
        kind=kind,
        context=_object_field(body, "context"),
        evidence=_evidence_paths(body),
        budget=_object_field(body, "budget"),
        call_id=_string_field(body, "call_id"),
        job_run_id=_string_field(body, "job_run_id"),
        plugin_id=_string_field(body, "plugin_id"),
        deadline_ms=_deadline_ms(body),
        schema_version=_schema_version(body),
    )


def _schema_version(body: dict[str, Any]) -> int:
    """契约版本；键缺省视为 1，显式给出非整数或 ≠1 按 E_BAD_REQUEST 拒绝。

    Raises:
        ContractError: 版本不符，错误码 E_BAD_REQUEST；消息点名 schema_version，不回显值。
    """
    if "schema_version" not in body:
        return SCHEMA_VERSION
    value = body["schema_version"]
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad_request("schema_version 必须是整数")
    if value != SCHEMA_VERSION:
        raise _bad_request(f"schema_version 只支持 {SCHEMA_VERSION}")
    return value


def _object_field(body: dict[str, Any], name: str) -> dict[str, Any]:
    """可选对象字段的值；键缺省空对象，缺键之外的形态按 E_BAD_REQUEST 拒绝。"""
    if name not in body:
        return {}
    value = body[name]
    if not isinstance(value, dict):
        raise _bad_request(f"{name} 必须是 JSON 对象")
    return value


def _string_field(body: dict[str, Any], name: str) -> str:
    """可选字符串字段的值；键缺省空串，缺键之外的形态按 E_BAD_REQUEST 拒绝。"""
    if name not in body:
        return ""
    value = body[name]
    if not isinstance(value, str):
        raise _bad_request(f"{name} 必须是字符串")
    return value


def _evidence_paths(body: dict[str, Any]) -> tuple[str, ...]:
    """evidence 到相对 POSIX 路径元组；键缺省空元组，其余形态非法拒绝。"""
    if "evidence" not in body:
        return ()
    value = body["evidence"]
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise _bad_request("evidence 必须是字符串数组")
    for item in value:
        _require_relative_posix(item)
    return tuple(value)


def _require_relative_posix(path: str) -> None:
    """只收相对 POSIX 路径：盘符、反斜杠、绝对路径与 ``..`` 段都拒绝。

    Raises:
        ContractError: 不是相对 POSIX 路径，错误码 E_BAD_REQUEST；消息不回显路径。
    """
    segments = path.split("/")
    if (
        not path
        or "\\" in path
        or _DRIVE_PREFIX.match(path) is not None
        or path.startswith("/")
        or ".." in segments
    ):
        raise _bad_request(
            "evidence 每项必须是相对 POSIX 路径（禁止盘符、反斜杠、绝对路径与 .. 段）"
        )


def _deadline_ms(body: dict[str, Any]) -> int:
    """deadline_ms 的值；键缺省 20000，其余非 1–120000 整数按 E_BAD_REQUEST 拒绝。"""
    if "deadline_ms" not in body:
        return DEADLINE_DEFAULT_MS
    value = body["deadline_ms"]
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad_request("deadline_ms 必须是整数")
    if not DEADLINE_MIN_MS <= value <= DEADLINE_MAX_MS:
        raise _bad_request(f"deadline_ms 必须在 {DEADLINE_MIN_MS}–{DEADLINE_MAX_MS} 之间")
    return value


def _require_request_run(ctx: RequestCtx, request: AdvisorRequest) -> None:
    """job_run_id 非空时确认运行存在；空串按无运行上下文放行。

    Raises:
        ContractError: 运行不存在，错误码 E_NOT_FOUND。
    """
    if request.job_run_id:
        require_run(ctx.connection, ctx.clock, request.job_run_id)


def _resolve_config(connection: sqlite3.Connection) -> AdvisorConfig:
    """读生效的 advisor.* 配置，每次请求现读不缓存，改动立即生效。

    Raises:
        ContractError: 配置非法，错误码 E_CONFIG（HTTP 400）；消息点名 advisor.* 键。
    """
    try:
        return resolve_config(store.all_settings(connection))
    except ContractError as error:
        # resolve_config 的内部码是 E_CONFIG_INVALID（500）；对外统一映射 E_CONFIG（docs/03）。
        if error.code is ErrorCode.CONFIG_INVALID:
            raise ContractError(ErrorCode.CONFIG, error.message) from error
        raise


def _absent_response(call_id: str) -> AdvisorResponse:
    """未装配路径的弃权响应：与 AdvisorService 缺席路径同形。"""
    return AdvisorResponse(status=AdvisorStatus.ABSTAIN, confidence=0.0, result={}, call_id=call_id)


def _suggest_response(response: AdvisorResponse, *, disabled: bool) -> ApiResponse:
    """契约响应到端点应答：suggestion 七字段逐一白名单映射，不透传多余键。"""
    suggestion: dict[str, object] = {
        "call_id": response.call_id,
        "status": response.status.value,
        "confidence": response.confidence,
        "result": response.result,
        "usage": response.usage,
        "model": response.model,
        "prompt_version": response.prompt_version,
    }
    return ApiResponse(status=200, payload={"suggestion": suggestion, "disabled": disabled})


def _bad_request(message: str) -> ContractError:
    return ContractError(ErrorCode.BAD_REQUEST, message)


__all__ = ["post_advisor_suggest"]
