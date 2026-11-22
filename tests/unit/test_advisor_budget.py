"""预算：运行层与自然日层的次数、金额各自独立累计，超限不调用。

数据来自 advisor_calls 既有行，不新建表；日界按 scheduler.timezone
换算，跨自然日后恢复调用。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from contracts import AdvisorStatus, EventType
from core.advisor.service import AdvisorService, reset_shared_runtime
from storage.repositories.events import EventLog
from tests.advisor_support import (
    RUN_ID,
    Harness,
    ScriptedAdvisor,
    advisor_config,
    audit_row_count,
    make_harness,
    make_request,
    ok_response,
)

# T0 是上海时间 18:00，+26 小时到次日 20:00，跨过上海日界
NEXT_DAY = timedelta(hours=26)


@pytest.fixture(autouse=True)
def _fresh_shared_runtime() -> Iterator[None]:
    """进程级缓存与降级连击计数用例间隔离。"""
    reset_shared_runtime()
    yield
    reset_shared_runtime()


def _budget_events(env: Harness) -> list[dict[str, object]]:
    """该运行的全部 budget_exhausted 事件载荷。"""
    log = EventLog(env.connection)
    return [
        dict(event.payload)
        for event in log.events_for_run(env.run_id)
        if event.type == EventType.ADVISOR_BUDGET_EXHAUSTED.value
    ]


def test_run_call_limit_exhausted(tmp_path: Path) -> None:
    """第 N+1 次弃权并记 budget_exhausted，审计行数停在 N。"""
    env = make_harness(tmp_path)
    advisor = ScriptedAdvisor()
    config = advisor_config(max_calls_per_run=2)
    service = AdvisorService(env.connection, env.clock, config, advisor)

    first = service.advise(make_request(evidence=("a",)), run_id=RUN_ID)
    second = service.advise(make_request(evidence=("b",)), run_id=RUN_ID)
    third = service.advise(make_request(evidence=("c",)), run_id=RUN_ID)

    assert first.status is AdvisorStatus.OK
    assert second.status is AdvisorStatus.OK
    assert third.status is AdvisorStatus.ABSTAIN
    assert third.confidence == 0.0
    assert third.result == {}
    assert third.call_id == "call-1"
    assert advisor.calls == 2
    assert audit_row_count(env.connection) == 2

    payloads = _budget_events(env)
    assert payloads == [{"run_id": RUN_ID, "scope": "run_calls", "limit": 2}]


def test_day_call_limit(tmp_path: Path) -> None:
    """运行层未超时，自然日次数层到达上限同样拒收。"""
    env = make_harness(tmp_path)
    advisor = ScriptedAdvisor()
    config = advisor_config(
        max_calls_per_run=10, max_calls_per_day=2, max_cost_per_run=100.0, max_cost_per_day=100.0
    )
    service = AdvisorService(env.connection, env.clock, config, advisor)

    service.advise(make_request(evidence=("day-1",)), run_id=RUN_ID)
    service.advise(make_request(evidence=("day-2",)), run_id=RUN_ID)
    third = service.advise(make_request(evidence=("day-3",)), run_id=RUN_ID)

    assert third.status is AdvisorStatus.ABSTAIN
    assert advisor.calls == 2
    assert _budget_events(env) == [{"run_id": RUN_ID, "scope": "day_calls", "limit": 2}]
    assert audit_row_count(env.connection) == 2


def test_day_cost_accumulation(tmp_path: Path) -> None:
    """单次金额累计越界：当日累计达到金额上限后，下一次调用被拒。"""
    env = make_harness(tmp_path)
    advisor = ScriptedAdvisor((ok_response(usage={"cost_cny": 0.6}),) * 2)
    config = advisor_config(
        max_calls_per_run=10, max_calls_per_day=100, max_cost_per_run=100.0, max_cost_per_day=1.0
    )
    service = AdvisorService(env.connection, env.clock, config, advisor)

    first = service.advise(make_request(evidence=("c1",)), run_id=RUN_ID)
    second = service.advise(make_request(evidence=("c2",)), run_id=RUN_ID)
    third = service.advise(make_request(evidence=("c3",)), run_id=RUN_ID)

    assert first.status is AdvisorStatus.OK
    assert second.status is AdvisorStatus.OK
    assert third.status is AdvisorStatus.ABSTAIN
    assert advisor.calls == 2
    assert _budget_events(env) == [{"run_id": RUN_ID, "scope": "day_cost", "limit": 1.0}]


def test_run_cost_limit(tmp_path: Path) -> None:
    """运行层金额：累计达到单运行金额上限后，下一次调用被拒。"""
    env = make_harness(tmp_path)
    advisor = ScriptedAdvisor((ok_response(usage={"cost_cny": 0.6}),))
    config = advisor_config(max_calls_per_run=10, max_cost_per_run=0.5, max_cost_per_day=100.0)
    service = AdvisorService(env.connection, env.clock, config, advisor)

    first = service.advise(make_request(evidence=("r1",)), run_id=RUN_ID)
    second = service.advise(make_request(evidence=("r2",)), run_id=RUN_ID)

    assert first.status is AdvisorStatus.OK
    assert second.status is AdvisorStatus.ABSTAIN
    assert advisor.calls == 1
    assert _budget_events(env) == [{"run_id": RUN_ID, "scope": "run_cost", "limit": 0.5}]


def test_next_day_recovers(tmp_path: Path) -> None:
    """虚拟时钟跨过上海日界后，预算恢复、调用重新放行。"""
    env = make_harness(tmp_path)
    advisor = ScriptedAdvisor()
    config = advisor_config(
        max_calls_per_run=10, max_calls_per_day=1, max_cost_per_run=100.0, max_cost_per_day=100.0
    )
    service = AdvisorService(env.connection, env.clock, config, advisor)

    first = service.advise(make_request(evidence=("d1",)), run_id=RUN_ID)
    blocked = service.advise(make_request(evidence=("d2",)), run_id=RUN_ID)
    assert first.status is AdvisorStatus.OK
    assert blocked.status is AdvisorStatus.ABSTAIN

    env.clock.advance(NEXT_DAY)
    recovered = service.advise(make_request(evidence=("d3",)), run_id=RUN_ID)

    assert advisor.calls == 2
    assert recovered.status is AdvisorStatus.OK
    assert len(_budget_events(env)) == 1
    assert audit_row_count(env.connection) == 2
