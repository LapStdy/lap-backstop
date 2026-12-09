"""advisor 网关：指令补齐、服务转交、重试守卫与失败一律 abstain。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from contracts import (
    AdvisorRequest,
    AdvisorResponse,
    AdvisorStatus,
    CancelToken,
    EventType,
    Logger,
    RunContext,
)
from core.advisor.config import resolve_config
from core.advisor.evidence import AssembledEvidence, PromptText
from core.advisor.gateway import (
    AdvisorRunGateway,
    AdvisorUnavailableError,
    GatewayDeps,
    RetryGuardAdvisor,
)
from core.clock import VirtualClock
from core.jobs.run_service import JobRunService
from core.plugins import rpc_types
from core.plugins.channel import WorkerChannel
from core.plugins.errors import WorkerTimeoutError
from core.plugins.rpc_host import AdvisorProxy
from storage import migrate, open_database
from storage.repositories.events import EventLog
from storage.repositories.job_runs import NewRun

NOW = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)


class _StubGateway:
    """内核网关替身：仅用于占住 ctx.advisor，断言守卫会把它摘掉。"""

    def advise(self, request: AdvisorRequest) -> AdvisorResponse:
        return ok_response()


def _caller_ctx() -> RunContext:
    """调用方上下文：advisor 已注入，模拟经网关进入服务的真实形态。"""
    return RunContext(
        run_id="run-1",
        attempt=1,
        template_id="template-1",
        plugin_id="caller",
        environment_id="env-1",
        config={},
        work_dir=Path("D:/data/work/run-1"),
        evidence_dir=Path("D:/data/evidence/run-1"),
        deadline_at=NOW + timedelta(minutes=30),
        cancel=cast("CancelToken", SimpleNamespace(is_cancelled=lambda: False)),
        clock=VirtualClock(NOW),
        secrets={},
        log=cast("Logger", _RecordingLog()),
        emit=lambda event, payload: None,
        record_evidence=lambda kind, path, summary: "ev-1",
        advisor=_StubGateway(),
    )


RUN_ID = "run-1"
TEMPLATE_ID = "template-1"
ENABLED_SETTINGS: dict[str, Any] = {
    "advisor.enabled": True,
    "advisor.base_url": "https://api.example.com",
    "advisor.api_key": "key-1",
    "advisor.model": "m-1",
}
PROMPT = PromptText(text="判断当前画面。", version="advisor/1")


def ok_response(call_id: str = "") -> AdvisorResponse:
    return AdvisorResponse(
        status=AdvisorStatus.OK,
        confidence=0.9,
        result={"observation": "ok"},
        call_id=call_id,
    )


def error_response(result: dict[str, Any]) -> AdvisorResponse:
    return AdvisorResponse(status=AdvisorStatus.ERROR, confidence=0.0, result=dict(result))


class _RecordingLog:
    """记录结构化日志调用的桩。"""

    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    def debug(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(dict(fields))

    def info(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(dict(fields))

    def warn(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(dict(fields))

    def error(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(dict(fields))


class _StubAssembler:
    """组装替身：记录输入并返回固定的组装产物。"""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, str, dict[str, Any], PromptText]] = []
        self.error = error

    def assemble(
        self,
        run_id: str,
        call_id: str,
        base_context: Mapping[str, Any],
        prompt: PromptText,
    ) -> AssembledEvidence:
        if self.error is not None:
            raise self.error
        self.calls.append((run_id, call_id, dict(base_context), prompt))
        context = dict(base_context)
        context["recent_events"] = []
        context["prompt"] = prompt.text
        context["prompt_version"] = prompt.version
        return AssembledEvidence(
            paths=("advisor/c-1/screen.webp",),
            context=context,
            cache_key="sha-1",
        )


class _StubService:
    """A3 服务替身：记录请求与调用参数，按脚本应答或抛错。"""

    def __init__(
        self,
        response: AdvisorResponse | None = None,
        error: Exception | None = None,
        delegate: Any = None,
    ) -> None:
        self.calls: list[tuple[AdvisorRequest, str | None, str | None]] = []
        self.response = response if response is not None else ok_response()
        self.error = error
        self.delegate = delegate

    def advise(
        self,
        request: AdvisorRequest,
        *,
        run_id: str | None = None,
        cache_key: str | None = None,
    ) -> AdvisorResponse:
        self.calls.append((request, run_id, cache_key))
        if self.delegate is not None:
            self.delegate.advise(_caller_ctx(), request)
        if self.error is not None:
            raise self.error
        return self.response


class _ScriptedPlugin:
    """插件替身：按脚本应答或抛错，记录调用次数与收到的上下文。"""

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.calls = 0
        self.contexts: list[RunContext] = []

    def advise(self, ctx: RunContext, request: AdvisorRequest) -> AdvisorResponse:
        self.calls += 1
        self.contexts.append(ctx)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make_connection(tmp_path: Path) -> tuple[sqlite3.Connection, str]:
    connection = open_database(tmp_path / "state.db")
    migrate(connection)
    connection.execute(
        "INSERT INTO job_templates (id, name, plugin_id, environment_id, config, "
        "config_schema_version, verification_policy, recovery_policy, enabled, "
        "created_at, updated_at) VALUES (?, '日常', 'fake', 'env-1', '{}', '1', "
        "'{}', '{}', 1, ?, ?)",
        (TEMPLATE_ID, NOW.isoformat(), NOW.isoformat()),
    )
    record, _ = JobRunService(connection, VirtualClock(NOW)).create_scheduled(
        NewRun(
            template_id=TEMPLATE_ID,
            schedule_id=None,
            scheduled_at=None,
            created_at=NOW,
            idempotency_key=RUN_ID,
            priority=0,
            deadline_at=None,
        )
    )
    return connection, record.id


def make_gateway(
    tmp_path: Path,
    service: _StubService,
    *,
    assembler: _StubAssembler | None = None,
    settings: Mapping[str, Any] | None = None,
) -> tuple[AdvisorRunGateway, _RecordingLog, EventLog, str]:
    log = _RecordingLog()
    config = resolve_config(ENABLED_SETTINGS if settings is None else settings)
    connection, run_id = make_connection(tmp_path)
    events = EventLog(connection)
    gateway = AdvisorRunGateway(
        GatewayDeps(
            service=service,
            config=config,
            settings=dict(settings or {}),
            run_id=run_id,
            plugin_id="caller",
            assembler=assembler if assembler is not None else _StubAssembler(),
            events=events,
            clock=VirtualClock(NOW),
            log=log,
        )
    )
    return gateway, log, events, run_id


def test_request_filled_and_forwarded_to_service(tmp_path: Path) -> None:
    service = _StubService()
    assembler = _StubAssembler()
    gateway, _, _, gw_run_id = make_gateway(tmp_path, service, assembler=assembler)
    response = gateway.advise(AdvisorRequest(kind="screen_triage", context={"phase": "verify"}))
    assert response.status is AdvisorStatus.OK
    ((run_id, call_id, base_context, prompt),) = assembler.calls
    assert (run_id, call_id) == (gw_run_id, filled_call_id(service))
    assert base_context == {"phase": "verify"}
    assert prompt.version == "advisor/1"
    assert "screen_triage" in prompt.text
    ((request, run_id_arg, cache_key),) = service.calls
    assert request.kind == "screen_triage"
    assert len(request.call_id) == 32
    assert request.schema_version == 1
    assert request.job_run_id == gw_run_id
    assert request.plugin_id == "caller"
    assert request.deadline_ms == resolve_config(ENABLED_SETTINGS).timeout_ms
    assert request.evidence == ("advisor/c-1/screen.webp",)
    assert request.context["phase"] == "verify"
    assert request.context["prompt"] == prompt.text
    assert request.context["prompt_version"] == "advisor/1"
    assert (run_id_arg, cache_key) == (gw_run_id, "sha-1")
    preset = gateway.advise(AdvisorRequest(kind="probe", call_id="preset-1"))
    assert service.calls[1][0].call_id == "preset-1"
    assert preset is service.response  # 服务应答原样透传，call_id 一致性归 A3 校验


def filled_call_id(service: _StubService) -> str:
    return service.calls[0][0].call_id


def test_gateway_calls_plugin_only_through_service(tmp_path: Path) -> None:
    plugin = _ScriptedPlugin([ok_response()])
    gateway, _, _, _ = make_gateway(tmp_path, _StubService(delegate=plugin))
    gateway.advise(AdvisorRequest(kind="probe"))
    assert plugin.calls == 1
    assert "plugin" not in GatewayDeps.__dataclass_fields__


def test_timeout_and_5xx_retried_once_others_not() -> None:
    timeout = WorkerTimeoutError("超时")
    cases: tuple[tuple[str, list[Any], int, bool], ...] = (
        ("超时两次", [timeout, timeout], 2, True),
        (
            "5xx 两次",
            [error_response({"http_status": 503}), error_response({"http_status": 502})],
            2,
            True,
        ),
        (
            "retryable 两次",
            [error_response({"retryable": True}), error_response({"retryable": True})],
            2,
            True,
        ),
        ("超时后成功", [timeout, ok_response()], 2, False),
        ("4xx 不重试", [error_response({"http_status": 404})], 1, False),
        ("普通 error 不重试", [error_response({})], 1, False),
    )
    for name, script, expected_calls, unavailable in cases:
        plugin = _ScriptedPlugin(script)
        guard = RetryGuardAdvisor(plugin)
        if unavailable:
            with pytest.raises(AdvisorUnavailableError):
                guard.advise(_caller_ctx(), AdvisorRequest(kind="probe"))
        else:
            guard.advise(_caller_ctx(), AdvisorRequest(kind="probe"))
        assert plugin.calls == expected_calls, name


def test_guard_strips_advisor_from_plugin_context() -> None:
    """进插件前摘掉 advisor 网关：禁止同一插件经网关递归回调自身。"""
    plugin = _ScriptedPlugin([ok_response()])
    guard = RetryGuardAdvisor(plugin)
    guard.advise(_caller_ctx(), AdvisorRequest(kind="probe", call_id="c-6"))
    assert plugin.contexts[0].advisor is None
    assert plugin.contexts[0].run_id == "run-1"


def test_non_network_exception_not_retried() -> None:
    plugin = _ScriptedPlugin([ValueError("插件内部错")])
    guard = RetryGuardAdvisor(plugin)
    with pytest.raises(ValueError):
        guard.advise(_caller_ctx(), AdvisorRequest(kind="probe"))
    assert plugin.calls == 1


def test_service_exception_returns_abstain_without_raising(tmp_path: Path) -> None:
    service = _StubService(error=RuntimeError("boom"))
    gateway, log, _, _ = make_gateway(tmp_path, service)
    response = gateway.advise(AdvisorRequest(kind="probe", call_id="c-9"))
    assert response.status is AdvisorStatus.ABSTAIN
    assert response.confidence == 0.0
    assert response.result == {}
    assert response.call_id == "c-9"
    assert len(service.calls) == 1
    errors = [entry for entry in log.entries if entry.get("event") == "advisor.gateway_error"]
    assert len(errors) == 1
    assert errors[0]["error"] == "RuntimeError"
    assert "boom" not in json.dumps(log.entries, ensure_ascii=False)


def test_assembly_exception_returns_abstain(tmp_path: Path) -> None:
    service = _StubService()
    assembler = _StubAssembler(error=ValueError("组装坏"))
    gateway, log, _, _ = make_gateway(tmp_path, service, assembler=assembler)
    response = gateway.advise(AdvisorRequest(kind="probe", call_id="c-8"))
    assert response.status is AdvisorStatus.ABSTAIN
    assert response.call_id == "c-8"
    assert service.calls == []
    errors = [entry for entry in log.entries if entry.get("event") == "advisor.gateway_error"]
    assert errors[0]["error"] == "ValueError"


def test_disabled_config_returns_abstain_with_disabled_event(tmp_path: Path) -> None:
    service = _StubService()
    gateway, log, events, run_id = make_gateway(
        tmp_path,
        service,
        settings={
            "advisor.enabled": False,
            "advisor.base_url": "https://api.example.com",
            "advisor.api_key": "key-1",
            "advisor.model": "m-1",
        },
    )
    response = gateway.advise(AdvisorRequest(kind="failure_attribution", call_id="c-7"))
    assert response.status is AdvisorStatus.ABSTAIN
    assert response.call_id == "c-7"
    assert service.calls == []
    disabled = [
        event
        for event in events.events_for_run(run_id)
        if event.type == EventType.ADVISOR_DISABLED.value
    ]
    assert len(disabled) == 1
    payload = dict(disabled[0].payload)
    assert payload["purpose"] == "failure_attribution"
    assert payload["run_id"] == run_id
    warns = [entry for entry in log.entries if entry.get("event") == "advisor.disabled"]
    assert len(warns) == 1


class _RecordingChannel:
    """通道替身：记录单次超时覆盖并回一份合法应答。"""

    def __init__(self) -> None:
        self.timeout_seconds: float | None = None

    def call_with_timeout(
        self,
        capability_method: tuple[str, str],
        args: Mapping[str, Any],
        ctx: object,
        timeout_seconds: float | None,
    ) -> dict[str, Any]:
        self.timeout_seconds = timeout_seconds
        return rpc_types.encode_advisor_response(ok_response())


def test_timeout_override_reaches_channel() -> None:
    recorder = _RecordingChannel()
    response = AdvisorProxy(cast("WorkerChannel", recorder)).advise(
        _caller_ctx(), AdvisorRequest(kind="probe", deadline_ms=20000)
    )
    assert recorder.timeout_seconds == 20.0
    assert response.status is AdvisorStatus.OK
