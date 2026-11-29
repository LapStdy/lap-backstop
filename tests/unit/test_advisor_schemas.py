"""响应校验：五形态最小合法响应放行，非法形态按字段路径拒绝。

docs/08-行为-AI介入.md Schema 校验：additionalProperties、必填、枚举、confidence、call_id、
64 KiB 上限与分诊动作边界；error 形态只校验信封，不得按 per-kind 拒绝。
"""

from __future__ import annotations

from typing import Any

from contracts import AdvisorRequest, AdvisorResponse
from core.advisor.schemas import validate_response
from tests.advisor_support import abstain_response, error_response, make_request, ok_response

_OVERSIZE_TEXT = "x" * (64 * 1024 + 1)

_MINIMAL_RESULTS: dict[str, dict[str, object]] = {
    "screen_triage": {
        "observation": "公告弹窗",
        "diagnosis": "弹窗挡路",
        "action": {"type": "click", "target": [1000, 640], "why": "关闭公告"},
        "fallback": "none",
    },
    "failure_attribution": {
        "cause_code": "E_SCRIPT_EXIT",
        "human": "脚本提前退出",
        "suggestion": "查看日志并重试",
    },
    "announcement": {
        "is_update": True,
        "update_kind": "maintenance",
        "window_start": "2026-11-24 02:00",
        "window_end": "2026-11-24 04:00",
        "client_version": "1.2.3",
        "res_version": "r9",
    },
    "recognition_assist": {
        "region": [100, 200, 300, 150],
        "template_size": [80, 40],
        "sample_count": 3,
    },
    "orchestration_draft": {
        "draft": {"jobs": []},
        "diff": [{"path": "jobs.a.enabled", "from": False, "to": True}],
        "explanation": "改为启用",
        "risk": "low",
    },
}


def _response_for(kind: str, result: dict[str, Any]) -> AdvisorResponse:
    return ok_response(call_id="call-1", result=result)


def _request_for(kind: str, call_id: str = "call-1") -> AdvisorRequest:
    return make_request(kind=kind, call_id=call_id)


def test_five_kinds_accept_minimal_valid() -> None:
    """五个 kind 的最小合法响应都通过校验。"""
    for kind, result in _MINIMAL_RESULTS.items():
        reason = validate_response(_request_for(kind), _response_for(kind, result))
        assert reason is None, f"{kind} 的最小合法响应被拒：{reason}"


def test_abstain_and_error_pass_envelope_only() -> None:
    """abstain 空 result 与 error 形态只查信封，不按 per-kind 必填拒绝。"""
    request = make_request(call_id="call-1")
    assert validate_response(request, abstain_response()) is None
    assert validate_response(request, error_response()) is None


def test_rejects_unknown_fields_enum_confidence_call_id() -> None:
    """未知字段、枚举外取值、confidence 越界与 call_id 不一致各拒一条，reason 带字段路径。"""
    request = _request_for("screen_triage")
    extra = {
        "observation": "公告",
        "diagnosis": "挡路",
        "fallback": "none",
        "action": {"type": "click", "target": [1, 1], "why": "关"},
        "bonus": 1,
    }
    reason = validate_response(request, _response_for("screen_triage", extra))
    assert reason is not None and "bonus" in reason

    bad_type = {"type": "tap", "target": [1, 1], "why": "关"}
    reason = validate_response(
        request,
        _response_for(
            "screen_triage",
            {"observation": "x", "diagnosis": "y", "action": bad_type, "fallback": "none"},
        ),
    )
    assert reason is not None and "action.type" in reason

    bad_risk = {"draft": {}, "diff": [], "explanation": "x", "risk": "critical"}
    reason = validate_response(request, _response_for("orchestration_draft", bad_risk))
    assert reason is not None and "risk" in reason

    assert validate_response(request, ok_response(confidence=1.5)) is not None
    assert validate_response(request, ok_response(confidence=-0.1)) is not None
    mismatched = validate_response(request, ok_response(call_id="other-call"))
    assert mismatched is not None and "call_id" in mismatched


def test_screen_triage_action_bounds_and_forbidden_regions() -> None:
    """越界坐标、白名单外动作、禁止区域矩形内坐标全拒；边界内合法。"""
    request = _request_for("screen_triage")

    def with_target(target: list[int]) -> str | None:
        action = {"type": "click", "target": target, "why": "关"}
        result = {"observation": "x", "diagnosis": "y", "action": action, "fallback": "none"}
        return validate_response(request, _response_for("screen_triage", result))

    for bad_target in ([1280, 0], [-1, 0], [0, 720], [100]):
        reason = with_target(bad_target)
        assert reason is not None, f"越界目标 {bad_target} 未被拒绝"
        assert "action.target" in reason

    assert with_target([1279, 719]) is None

    action = {"type": "text", "target": [10, 10], "why": "输入"}
    result = {"observation": "x", "diagnosis": "y", "action": action, "fallback": "none"}
    reason = validate_response(request, _response_for("screen_triage", result))
    assert reason is not None and "action.type" in reason

    forbidden = ((0, 0, 100, 100),)
    inside = {"type": "click", "target": [50, 50], "why": "关"}
    inside_result = {"observation": "x", "diagnosis": "y", "action": inside, "fallback": "none"}
    reason = validate_response(
        request, _response_for("screen_triage", inside_result), forbidden_regions=forbidden
    )
    assert reason is not None and "禁止区域" in reason

    outside = {"type": "click", "target": [150, 50], "why": "关"}
    outside_result = {"observation": "x", "diagnosis": "y", "action": outside, "fallback": "none"}
    assert (
        validate_response(
            request, _response_for("screen_triage", outside_result), forbidden_regions=forbidden
        )
        is None
    )


def test_rejects_oversize_result() -> None:
    """result 序列化超过 64 KiB 的响应被拒。"""
    request = make_request()
    oversize = ok_response(result={"observation": _OVERSIZE_TEXT})
    reason = validate_response(request, oversize)
    assert reason is not None and "64 KiB" in reason


def test_error_form_still_checks_envelope() -> None:
    """error 形态免 per-kind 校验，但 call_id、confidence 与大小照查。"""
    request = make_request(call_id="call-1")
    assert validate_response(request, error_response(call_id="other")) is not None
    assert validate_response(request, error_response(confidence=1.5)) is not None
    assert validate_response(request, error_response(result={"reason": _OVERSIZE_TEXT})) is not None
