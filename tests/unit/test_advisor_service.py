"""服务编排：关闭缺席、并发槽、事件载荷对齐、连续降级 WARN 与无运行上下文。

并发用例以 Event 协调占槽与放行，锁等待用短 deadline_ms，全程不 sleep。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from contracts import AdvisorStatus, EventType
from contracts.events import (
    AdvisorBudgetExhaustedPayload,
    AdvisorDegradedPayload,
    AdvisorDisabledPayload,
    AdvisorRejectedPayload,
    AdvisorRequestedPayload,
    AdvisorRespondedPayload,
)
from core.advisor.service import AdvisorService, reset_shared_runtime
from storage.repositories.events import EventLog
from tests.advisor_support import (
    GATE_TIMEOUT_SECONDS,
    RUN_ID,
    Harness,
    ScriptedAdvisor,
    advisor_config,
    audit_row_count,
    error_response,
    make_harness,
    make_request,
    ok_response,
    screen_triage_result,
)


@pytest.fixture(autouse=True)
def _fresh_shared_runtime() -> Iterator[None]:
    """进程级缓存与降级连击计数用例间隔离。"""
    reset_shared_runtime()
    yield
    reset_shared_runtime()


_PAYLOAD_TYPES: Mapping[str, type] = {
    EventType.ADVISOR_REQUESTED.value: AdvisorRequestedPayload,
    EventType.ADVISOR_RESPONDED.value: AdvisorRespondedPayload,
    EventType.ADVISOR_REJECTED.value: AdvisorRejectedPayload,
    EventType.ADVISOR_DEGRADED.value: AdvisorDegradedPayload,
    EventType.ADVISOR_DISABLED.value: AdvisorDisabledPayload,
    EventType.ADVISOR_BUDGET_EXHAUSTED.value: AdvisorBudgetExhaustedPayload,
}


def _events_by_type(env: Harness) -> dict[str, list[Mapping[str, object]]]:
    """该运行的事件按类型分组，保持写入顺序。"""
    grouped: dict[str, list[Mapping[str, object]]] = {}
    for event in EventLog(env.connection).events_for_run(env.run_id):
        grouped.setdefault(event.type, []).append(event.payload)
    return grouped


def test_disabled_returns_abstain_without_audit(tmp_path: Path) -> None:
    """关闭即缺席：不调用、弃权响应、记 disabled 事件、不落审计。"""
    env = make_harness(tmp_path)
    advisor = ScriptedAdvisor()
    service = AdvisorService(env.connection, env.clock, advisor_config(enabled=False), advisor)

    response = service.advise(make_request(), run_id=RUN_ID)

    assert response.status is AdvisorStatus.ABSTAIN
    assert response.confidence == 0.0
    assert response.result == {}
    assert response.call_id == "call-1"
    assert advisor.calls == 0
    assert audit_row_count(env.connection) == 0
    assert _events_by_type(env)[EventType.ADVISOR_DISABLED.value] == [
        {"run_id": RUN_ID, "purpose": "screen_triage", "reason": "disabled"}
    ]


def test_unconfigured_returns_abstain(tmp_path: Path) -> None:
    """三要素缺项同走关闭路径，reason 报 unconfigured。"""
    env = make_harness(tmp_path)
    advisor = ScriptedAdvisor()
    service = AdvisorService(env.connection, env.clock, advisor_config(configured=False), advisor)

    response = service.advise(make_request(), run_id=RUN_ID)

    assert response.status is AdvisorStatus.ABSTAIN
    assert advisor.calls == 0
    assert audit_row_count(env.connection) == 0
    assert _events_by_type(env)[EventType.ADVISOR_DISABLED.value] == [
        {"run_id": RUN_ID, "purpose": "screen_triage", "reason": "unconfigured"}
    ]


def test_single_concurrency_slot(tmp_path: Path) -> None:
    """并发槽先到先得：第二个调用串行等待并拿到响应，峰值并发为 1。"""
    env = make_harness(tmp_path, with_run=False, threadsafe=True)
    gate = threading.Event()
    entered = threading.Event()
    advisor = ScriptedAdvisor(gate=gate, entered=entered)
    service = AdvisorService(
        env.connection, env.clock, advisor_config(max_calls_per_run=100), advisor
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(
            service.advise, make_request(call_id="c1", evidence=("e1",)), run_id=None
        )
        assert entered.wait(timeout=GATE_TIMEOUT_SECONDS)
        assert advisor.max_active == 1
        waiter = pool.submit(
            service.advise,
            make_request(call_id="c2", evidence=("e2",), deadline_ms=5000),
            run_id=None,
        )
        gate.set()
        first = holder.result(timeout=GATE_TIMEOUT_SECONDS)
        second = waiter.result(timeout=GATE_TIMEOUT_SECONDS)

    assert first.status is AdvisorStatus.OK
    assert second.status is AdvisorStatus.OK
    assert advisor.calls == 2
    assert advisor.max_active == 1


def test_lock_wait_timeout_degrades(tmp_path: Path) -> None:
    """槽位等待超过 deadline_ms：弃权、记 degraded、不落审计行。"""
    env = make_harness(tmp_path, threadsafe=True)
    gate = threading.Event()
    entered = threading.Event()
    advisor = ScriptedAdvisor(gate=gate, entered=entered)
    service = AdvisorService(env.connection, env.clock, advisor_config(), advisor)
    with ThreadPoolExecutor(max_workers=1) as pool:
        holder = pool.submit(service.advise, make_request(call_id="c1", evidence=("e1",)))
        assert entered.wait(timeout=GATE_TIMEOUT_SECONDS)

        timed_out = service.advise(
            make_request(call_id="c2", evidence=("e2",), deadline_ms=50), run_id=RUN_ID
        )

        assert timed_out.status is AdvisorStatus.ABSTAIN
        assert timed_out.confidence == 0.0
        assert timed_out.result == {}
        assert audit_row_count(env.connection) == 0
        assert _events_by_type(env)[EventType.ADVISOR_DEGRADED.value] == [
            {"run_id": RUN_ID, "purpose": "screen_triage", "reason": "slot_wait_timeout"}
        ]

        gate.set()
        holder.result(timeout=GATE_TIMEOUT_SECONDS)

    assert audit_row_count(env.connection) == 1


def _trigger_six_events(env: Harness) -> None:
    """四条路径各触发一遍：关闭缺席、预算用尽、error 降级与校验拒绝。"""
    disabled = AdvisorService(
        env.connection, env.clock, advisor_config(enabled=False), ScriptedAdvisor()
    )
    disabled.advise(make_request(call_id="d", evidence=("d",)), run_id=env.run_id)

    budgeted = AdvisorService(
        env.connection, env.clock, advisor_config(max_calls_per_run=1), ScriptedAdvisor()
    )
    budgeted.advise(make_request(call_id="r1", evidence=("r1",)), run_id=env.run_id)
    budgeted.advise(make_request(call_id="r2", evidence=("r2",)), run_id=env.run_id)

    degrading = AdvisorService(
        env.connection,
        env.clock,
        advisor_config(),
        ScriptedAdvisor((error_response(call_id="x"),)),
    )
    degrading.advise(make_request(call_id="x", evidence=("x",)), run_id=env.run_id)

    invalid = ok_response(call_id="j", result={**screen_triage_result(), "bonus": 1})
    rejecting = AdvisorService(
        env.connection, env.clock, advisor_config(), ScriptedAdvisor((invalid,))
    )
    rejecting.advise(make_request(call_id="j", evidence=("j",)), run_id=env.run_id)


def test_events_payloads_match_contract(tmp_path: Path) -> None:
    """六类事件各按预期次数触发，载荷键集与 contracts 的 TypedDict 逐一对齐。"""
    env = make_harness(tmp_path)
    _trigger_six_events(env)

    grouped = _events_by_type(env)
    expected_counts: Mapping[str, int] = {
        EventType.ADVISOR_REQUESTED.value: 3,  # r1、x、j 三次真实调用各发一次
        EventType.ADVISOR_RESPONDED.value: 1,
        EventType.ADVISOR_REJECTED.value: 1,
        EventType.ADVISOR_DEGRADED.value: 1,
        EventType.ADVISOR_DISABLED.value: 1,
        EventType.ADVISOR_BUDGET_EXHAUSTED.value: 1,
    }
    for event_type, payload_type in _PAYLOAD_TYPES.items():
        payloads = grouped.get(event_type, [])
        assert len(payloads) == expected_counts[event_type], (
            f"{event_type} 应 {expected_counts[event_type]} 次，实际 {len(payloads)}"
        )
        assert set(payloads[0]) == set(payload_type.__annotations__), event_type

    requested = grouped[EventType.ADVISOR_REQUESTED.value][0]
    assert requested["purpose"] == "screen_triage"
    assert requested["budget"] == {"max_output_tokens": 800}
    responded = grouped[EventType.ADVISOR_RESPONDED.value][0]
    assert responded["status"] == "ok"
    assert responded["confidence"] == 0.9
    assert isinstance(responded["duration_ms"], int)
    budget = grouped[EventType.ADVISOR_BUDGET_EXHAUSTED.value][0]
    assert budget["scope"] == "run_calls"
    assert budget["limit"] == 1
    rejected_reason = grouped[EventType.ADVISOR_REJECTED.value][0]["reason"]
    assert isinstance(rejected_reason, str) and "bonus" in rejected_reason
    assert grouped[EventType.ADVISOR_DEGRADED.value][0]["reason"] == (
        "fake advisor error 形态：模拟建议调用失败"
    )
    assert grouped[EventType.ADVISOR_DISABLED.value][0]["reason"] == "disabled"


def test_three_consecutive_degradations_warn_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """第 3 次连续降级记一次 WARN，成功一次清零，再满 3 次再记一次。"""
    env = make_harness(tmp_path, with_run=False)
    advisor = ScriptedAdvisor(
        (
            RuntimeError("a"),
            RuntimeError("b"),
            RuntimeError("c"),
            ok_response(call_id="ok"),
            RuntimeError("d"),
            RuntimeError("e"),
            RuntimeError("f"),
        )
    )
    config = advisor_config(max_calls_per_run=100, max_calls_per_day=100)
    service = AdvisorService(env.connection, env.clock, config, advisor)

    with caplog.at_level(logging.WARNING, logger="core.advisor.service"):
        for index in range(7):
            service.advise(make_request(call_id=f"c{index}", evidence=(f"e{index}",)))

    streaks = [
        record for record in caplog.records if "advisor.degraded_streak" in record.getMessage()
    ]
    assert len(streaks) == 2
    assert "consecutive=3" in streaks[0].getMessage()
    assert "last_reason=RuntimeError" in streaks[0].getMessage()


def test_no_run_context_skips_events_and_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """run_id 为 None：事件跳过并记 WARN，审计照落、run_id 存 NULL。"""
    env = make_harness(tmp_path, with_run=False)
    advisor = ScriptedAdvisor()
    service = AdvisorService(env.connection, env.clock, advisor_config(), advisor)

    with caplog.at_level(logging.WARNING, logger="core.advisor.service"):
        response = service.advise(make_request())

    assert response.status is AdvisorStatus.OK
    assert audit_row_count(env.connection) == 1
    row = env.connection.execute("SELECT run_id FROM advisor_calls").fetchone()
    assert row is not None and row["run_id"] is None
    skipped = [
        record for record in caplog.records if "advisor.event_skipped" in record.getMessage()
    ]
    assert len(skipped) == 2
