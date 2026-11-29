"""五形态响应的 JSON Schema 与校验：docs/08-行为-AI介入.md 输出契约一节的内核执行点。

Schema 只用 docs/08-行为-AI介入.md 声明的关键字子集，复用插件配置校验器（unknown 键拒绝
开启）；分诊动作的坐标边界与禁止区域在 schema 之外程序化核对。error 形态
只校验信封（AUDIT-card135-FA F6 口径），不得因 result 不含 per-kind 字段被拒。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Final

from contracts import AdvisorRequest, AdvisorResponse, AdvisorStatus
from core.plugins.config_validation import validate_config

RESULT_MAX_BYTES: Final[int] = 64 * 1024
SCREEN_WIDTH: Final[int] = 1280
SCREEN_HEIGHT: Final[int] = 720

_ACTION_SCHEMA: Final[Mapping[str, Any]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["type", "target", "why"],
    "properties": {
        "type": {"type": "string", "enum": ["click", "wait", "key", "swipe"]},
        "target": {"type": "array", "items": {"type": "integer"}},
        "why": {"type": "string"},
    },
}

_DIFF_ITEM_SCHEMA: Final[Mapping[str, Any]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["path"],
    "properties": {"path": {"type": "string"}, "from": {}, "to": {}},
}

# docs/08-行为-AI介入.md 输出契约的五个 result 字段表；根 object 且 additionalProperties: false。
RESPONSE_SCHEMAS: Final[Mapping[str, Mapping[str, Any]]] = {
    "screen_triage": {
        "type": "object",
        "additionalProperties": False,
        "required": ["observation", "diagnosis", "action", "fallback"],
        "properties": {
            "observation": {"type": "string"},
            "diagnosis": {"type": "string"},
            "action": _ACTION_SCHEMA,
            "fallback": {"type": "string", "enum": ["none", "wait", "reset_environment"]},
        },
    },
    "failure_attribution": {
        "type": "object",
        "additionalProperties": False,
        "required": ["cause_code", "human", "suggestion"],
        "properties": {
            "cause_code": {"type": "string"},
            "human": {"type": "string"},
            "suggestion": {"type": "string"},
            "related_evidence_ids": {"type": "array", "items": {"type": "string"}},
        },
    },
    "announcement": {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "is_update",
            "update_kind",
            "window_start",
            "window_end",
            "client_version",
            "res_version",
        ],
        "properties": {
            "is_update": {"type": "boolean"},
            "update_kind": {"type": "string"},
            "window_start": {"type": "string"},
            "window_end": {"type": "string"},
            "client_version": {"type": "string"},
            "res_version": {"type": "string"},
        },
    },
    "recognition_assist": {
        "type": "object",
        "additionalProperties": False,
        "required": ["region", "template_size", "sample_count"],
        "properties": {
            "region": {"type": "array", "items": {"type": "integer"}},
            "template_size": {"type": "array", "items": {"type": "integer"}},
            "sample_count": {"type": "integer"},
            "reason": {"type": "string"},
        },
    },
    "orchestration_draft": {
        "type": "object",
        "additionalProperties": False,
        "required": ["draft", "diff", "explanation", "risk"],
        "properties": {
            "draft": {"type": "object"},
            "diff": {"type": "array", "items": _DIFF_ITEM_SCHEMA},
            "explanation": {"type": "string"},
            "risk": {"type": "string", "enum": ["low", "medium", "high"]},
        },
    },
}


def validate_response(
    request: AdvisorRequest,
    response: AdvisorResponse,
    *,
    forbidden_regions: tuple[tuple[int, int, int, int], ...] = (),
) -> str | None:
    """校验一次响应：信封先行，error 形态只查信封，其余再查 per-kind schema。

    Args:
        request: 发出的请求，用于核对 call_id 与能力种类。
        response: Advisor 返回的响应。
        forbidden_regions: 分诊动作不得落入的像素矩形清单。

    Returns:
        None 表示通过；否则返回带字段路径的拒绝原因。
    """
    if response.call_id != request.call_id:
        return "call_id 与请求不一致"
    status = str(response.status)
    if status not in {item.value for item in AdvisorStatus}:
        return "status 不在 ok/abstain/error 之内"
    if not 0.0 <= response.confidence <= 1.0:
        return "confidence 不在 0–1 之间"
    oversize = _oversize_reason(response.result)
    if oversize is not None:
        return oversize
    if status == AdvisorStatus.ERROR.value:
        return None
    if status == AdvisorStatus.ABSTAIN.value:
        # abstain 表示建议不成立：result 不承载 per-kind 字段，信封通过即放行。
        return None
    schema = RESPONSE_SCHEMAS.get(request.kind)
    if schema is None:
        return f"kind 不在五个能力之内：{request.kind}"
    errors = validate_config(response.result, schema, reject_unknown_keys=True)
    if errors:
        return "；".join(errors)
    if request.kind == "screen_triage":
        return _screen_action_reason(response.result, forbidden_regions)
    return None


def _oversize_reason(result: Mapping[str, Any]) -> str | None:
    """result 序列化体积超出 64 KiB 时的拒绝原因。"""
    size = len(json.dumps(result, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8"))
    if size > RESULT_MAX_BYTES:
        return f"result 序列化后超出 64 KiB 上限（{size} 字节）"
    return None


def _screen_action_reason(
    result: Mapping[str, Any],
    forbidden_regions: tuple[tuple[int, int, int, int], ...],
) -> str | None:
    """分诊动作的程序化核对：目标为两个整数、在画面内、不落禁止区域。"""
    action = result.get("action")
    if not isinstance(action, Mapping) or "target" not in action:
        return None
    target = action["target"]
    if not isinstance(target, list) or len(target) != 2:
        return "action.target 必须是两个整数"
    if any(isinstance(value, bool) or not isinstance(value, int) for value in target):
        return "action.target 必须是两个整数"
    x, y = target
    if not 0 <= x < SCREEN_WIDTH or not 0 <= y < SCREEN_HEIGHT:
        return f"action.target 超出 {SCREEN_WIDTH}×{SCREEN_HEIGHT} 画面范围"
    for left, top, width, height in forbidden_regions:
        if left <= x < left + width and top <= y < top + height:
            return f"action.target 落入禁止区域（{left}, {top}, {width}, {height}）"
    return None


__all__ = ["RESPONSE_SCHEMAS", "validate_response"]
