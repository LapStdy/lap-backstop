"""Advisor 契约：请求/响应字段与 RunContext 网关协议。

字段口径的真源是 docs/08-行为-AI介入.md 的输入与输出契约、docs/05 的 RunContext 一节。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from contracts import (
    AdvisorGateway,
    AdvisorRequest,
    AdvisorResponse,
    AdvisorStatus,
    RunContext,
)

NOW = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)


class _CancelFlag:
    def is_cancelled(self) -> bool:
        return False


class _Clock:
    def monotonic(self) -> float:
        return 0.0

    def utc_now(self) -> datetime:
        return NOW


class _Logger:
    def debug(self, fields: Mapping[str, Any]) -> None:
        return None

    info = debug
    warn = debug
    error = debug


class _StubGateway:
    """满足 AdvisorGateway 协议的最小替身。"""

    def advise(self, request: AdvisorRequest) -> AdvisorResponse:
        return AdvisorResponse(
            status=AdvisorStatus.OK,
            confidence=0.9,
            call_id=request.call_id,
        )


def _build_context(**overrides: Any) -> RunContext:
    values: dict[str, Any] = {
        "run_id": "run-1",
        "attempt": 1,
        "template_id": "template-1",
        "plugin_id": "fake",
        "environment_id": "env-1",
        "config": {},
        "work_dir": Path("."),
        "evidence_dir": Path("."),
        "deadline_at": NOW + timedelta(minutes=5),
        "cancel": _CancelFlag(),
        "clock": _Clock(),
        "secrets": {},
        "log": _Logger(),
        "emit": lambda event, payload: None,
        "record_evidence": lambda kind, path, summary: "evidence-1",
    }
    values.update(overrides)
    return RunContext(**values)


def test_request_has_advisor_fields() -> None:
    request = AdvisorRequest(
        kind="screen_triage",
        call_id="01J9Z6K3T4",
        schema_version=1,
        job_run_id="run_7f3a",
        plugin_id="maa",
        deadline_ms=20000,
    )
    assert request.kind == "screen_triage"
    assert request.call_id == "01J9Z6K3T4"
    assert request.schema_version == 1
    assert request.job_run_id == "run_7f3a"
    assert request.plugin_id == "maa"
    assert request.deadline_ms == 20000


def test_request_defaults_backward_compatible() -> None:
    request = AdvisorRequest(
        "failure_attribution",
        {"phase": "verify"},
        ("ev_01",),
        {"max_output_tokens": 800},
    )
    assert request.kind == "failure_attribution"
    assert request.context == {"phase": "verify"}
    assert request.evidence == ("ev_01",)
    assert request.budget == {"max_output_tokens": 800}
    assert request.call_id == ""
    assert request.schema_version == 1
    assert request.job_run_id == ""
    assert request.plugin_id == ""
    assert request.deadline_ms == 20000


def test_response_has_advisor_fields() -> None:
    response = AdvisorResponse(
        status=AdvisorStatus.OK,
        confidence=0.82,
        call_id="01J9Z6K3T4",
        model="vision-small",
        prompt_version="advisor/3",
    )
    assert response.call_id == "01J9Z6K3T4"
    assert response.model == "vision-small"
    assert response.prompt_version == "advisor/3"

    minimal = AdvisorResponse(status=AdvisorStatus.ABSTAIN, confidence=0.0)
    assert minimal.call_id == ""
    assert minimal.model == ""
    assert minimal.prompt_version == ""


def test_runcontext_advisor_optional() -> None:
    ctx = _build_context()
    assert ctx.advisor is None

    gateway = _StubGateway()
    ctx_with_gateway = _build_context(advisor=gateway)
    assert ctx_with_gateway.advisor is gateway
    response = ctx_with_gateway.advisor.advise(
        AdvisorRequest(kind="screen_triage", call_id="call-1")
    )
    assert response.call_id == "call-1"
    assert response.status == AdvisorStatus.OK


def test_advisorgateway_protocol() -> None:
    assert isinstance(_StubGateway(), AdvisorGateway)
