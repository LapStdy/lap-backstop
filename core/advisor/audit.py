"""审计装配：把一次真实调用折成 advisor_calls 行与七键 result JSON。

只做纯装配：id 生成、输入输出摘要、用量汇总与结果状态；写库由服务层
经仓储在事务内完成。密钥与完整证据内容不进审计，只写摘要。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

from contracts import AdvisorRequest, AdvisorResponse
from core.advisor.config import AdvisorConfig
from storage.repositories.advisor_calls import AdvisorCallRow


@dataclass(frozen=True, slots=True)
class Invocation:
    """一次真实调用的结果：响应或异常类型名与耗时。"""

    response: AdvisorResponse | None
    duration_ms: int
    error_type: str | None


@dataclass(frozen=True, slots=True)
class Attempt:
    """一次建议请求的现场：请求、运行归属、时钟点与调用结果。"""

    request: AdvisorRequest
    run_id: str | None
    at: datetime
    invocation: Invocation | None


def input_digest(request: AdvisorRequest) -> str:
    """请求要素的单向摘要：kind、来源插件、context、evidence 与 budget。"""
    payload = {
        "kind": request.kind,
        "plugin_id": request.plugin_id,
        "context": request.context,
        "evidence": list(request.evidence),
        "budget": request.budget,
    }
    return _digest(payload)


def call_row(
    attempt: Attempt,
    config: AdvisorConfig,
    *,
    adopted: bool,
    degrade_reason: str | None,
) -> AdvisorCallRow:
    """把一次真实调用折成审计行；result JSON 键集固定为七键。

    Args:
        attempt: 调用现场，含请求、运行归属与调用结果。
        config: 生效配置，用于响应缺 model 字段时回落模型标识。
        adopted: 响应是否通过校验并被采用。
        degrade_reason: 拒绝或降级原因；采用时为 None。

    Returns:
        待写入 advisor_calls 的一行。
    """
    invocation = attempt.invocation
    response = invocation.response if invocation is not None else None
    usage = response.usage if response is not None else {}
    model = (response.model if response is not None else "") or config.model
    return AdvisorCallRow(
        id=uuid4().hex,
        run_id=attempt.run_id,
        purpose=attempt.request.kind,
        model=model,
        tokens=_tokens_from(usage.get("input_tokens")) + _tokens_from(usage.get("output_tokens")),
        cost=_cost_from(usage.get("cost_cny")),
        result=_result_json(attempt, response, adopted=adopted, degrade_reason=degrade_reason),
        created_at=attempt.at,
    )


def _result_json(
    attempt: Attempt,
    response: AdvisorResponse | None,
    *,
    adopted: bool,
    degrade_reason: str | None,
) -> dict[str, Any]:
    """七键审计 JSON：状态、置信、耗时、摘要、是否采用与降级原因。"""
    if adopted and response is not None:
        status: object = str(response.status)
        confidence: object = response.confidence
    else:
        status = "abstain"
        confidence = 0.0
    output = response.result if response is not None else None
    return {
        "status": status,
        "confidence": confidence,
        "duration_ms": attempt.invocation.duration_ms if attempt.invocation is not None else 0,
        "input_digest": input_digest(attempt.request),
        "output_digest": None if output is None else _digest(output),
        "adopted": adopted,
        "degrade_reason": degrade_reason,
    }


def _tokens_from(value: object) -> int:
    """用量次数字段的收窄：非数值（含布尔）记 0。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _cost_from(value: object) -> float:
    """费用字段的收窄：非数值（含布尔）记 0。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _digest(payload: object) -> str:
    """排序键 JSON 的 sha256；审计只落摘要，不落完整内容。"""
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = ["Attempt", "Invocation", "call_row", "input_digest"]
