"""advisor 能力的 RPC 双向接线：能力分派、上下文标志、回调转发与注册表取用。"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from contracts import AdvisorRequest, AdvisorResponse, AdvisorStatus
from core.plugins import rpc, rpc_types
from core.plugins.channel import WorkerChannel
from core.plugins.channel_exchange import _run_callback
from core.plugins.errors import PluginCapabilityError, WorkerPayloadError
from core.plugins.registry import PluginCapabilities, PluginRegistry
from core.plugins.rpc_host import AdvisorProxy, rpc_capabilities
from core.plugins.worker_options import WorkerConfig
from tests.unit.worker_channel_support import (
    PLUGIN_FIXTURES,
    _ContextDeps,
    _context,
    _limits,
)

NOW = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)


class _StubGateway:
    """内核网关替身：记录请求并回固定应答，供插件经回调转发。"""

    def __init__(self) -> None:
        self.requests: list[AdvisorRequest] = []

    def advise(self, request: AdvisorRequest) -> AdvisorResponse:
        self.requests.append(request)
        return AdvisorResponse(
            status=AdvisorStatus.OK,
            confidence=0.42,
            result={"marker": "kernel"},
            call_id=request.call_id,
        )


def make_channel(tmp_path: Path) -> WorkerChannel:
    return WorkerChannel(
        "advisor_probe",
        WorkerConfig(plugins_root=PLUGIN_FIXTURES, limits=_limits()),
    )


def test_worker_dispatches_advisor_advise(tmp_path: Path) -> None:
    channel = make_channel(tmp_path)
    try:
        assert "advisor" in channel.start()
        response = AdvisorProxy(channel).advise(
            _context(tmp_path),
            AdvisorRequest(kind="screen_triage", call_id="c-1", deadline_ms=20000),
        )
        assert response.status is AdvisorStatus.OK
        assert response.result == {"echo": "screen_triage"}
        assert response.call_id == "c-1"
        assert response.model == "probe"
    finally:
        channel.close()


def test_context_payload_carries_advisor_flag(tmp_path: Path) -> None:
    flagged = rpc.encode_context(dataclasses.replace(_context(tmp_path), advisor=_StubGateway()))
    assert flagged["advisor"] is True
    assert rpc.decode_context(flagged).advisor is True
    plain = rpc.encode_context(_context(tmp_path))
    assert plain["advisor"] is False
    assert rpc.decode_context(plain).advisor is False
    del plain["advisor"]
    assert rpc.decode_context(plain).advisor is False
    plain["advisor"] = "yes"
    with pytest.raises(WorkerPayloadError):
        rpc.decode_context(plain)


def test_worker_advisor_proxy_round_trip(tmp_path: Path) -> None:
    gateway = _StubGateway()
    ctx = dataclasses.replace(
        _context(tmp_path, _ContextDeps(config={"advise_via_callback": True})),
        advisor=gateway,
    )
    channel = make_channel(tmp_path)
    try:
        channel.start()
        response = AdvisorProxy(channel).advise(ctx, AdvisorRequest(kind="probe", call_id="c-2"))
        assert [request.kind for request in gateway.requests] == ["probe"]
        assert gateway.requests[0].call_id == "cb-1"
        assert response.result == {"marker": "kernel"}
        assert response.confidence == 0.42
    finally:
        channel.close()


def test_advisor_callback_without_gateway_rejected(tmp_path: Path) -> None:
    with pytest.raises(WorkerPayloadError, match="Advisor"):
        _run_callback("advisor", {"request": {"kind": "probe"}}, _context(tmp_path))


def test_registry_advisor_accessor(tmp_path: Path) -> None:
    channel = make_channel(tmp_path)
    try:
        channel.start()
        registry = PluginRegistry()
        registry.register(rpc_capabilities(channel))
        proxy = registry.advisor("advisor_probe")
        response = proxy.advise(
            _context(tmp_path), AdvisorRequest(kind="probe", call_id="c-3")
        )
        assert response.status is AdvisorStatus.OK
        empty = PluginRegistry()
        empty.register(PluginCapabilities(plugin_id="bare"))
        with pytest.raises(PluginCapabilityError):
            empty.advisor("bare")
    finally:
        channel.close()


def test_advisor_request_response_round_trip() -> None:
    request = AdvisorRequest(
        kind="screen_triage",
        context={"phase": "verify", "nested": {"a": 1}},
        evidence=("advisor/c-1/screen.webp", "advisor/c-1/tail.txt"),
        budget={"max_output_tokens": 800},
        call_id="c-1",
        schema_version=1,
        job_run_id="run-1",
        plugin_id="fake",
        deadline_ms=20000,
    )
    assert rpc_types.decode_advisor_request(rpc_types.encode_advisor_request(request)) == request
    response = AdvisorResponse(
        status=AdvisorStatus.OK,
        confidence=0.82,
        result={"observation": "弹窗"},
        usage={"cost_cny": 0.01},
        call_id="c-1",
        model="vision-small",
        prompt_version="advisor/1",
    )
    encoded = rpc_types.encode_advisor_response(response)
    assert encoded["status"] == "ok"
    assert rpc_types.decode_advisor_response(encoded) == response
