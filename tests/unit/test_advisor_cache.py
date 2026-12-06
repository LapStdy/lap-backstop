"""建议缓存：命中返回副本并替换 call_id，不调用、不落审计、不计预算。

副本隔离调用方突变：命中响应或被写入对象与缓存内条目不共享可变结构。
TTL 过期不再命中；容量超限按最久未用淘汰。缓存键由 cache_key（缺省取
evidence 摘要）+ kind + context 摘要构成，call_id 不参与键。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from contracts import AdvisorResponse, AdvisorStatus
from core.advisor.cache import ResponseCache, build_cache_key
from core.advisor.service import AdvisorService, reset_shared_runtime
from tests.advisor_support import (
    RUN_ID,
    T0,
    ScriptedAdvisor,
    advisor_config,
    audit_row_count,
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


def test_cache_hit_returns_copy_with_new_call_id(tmp_path: Path) -> None:
    """命中返回副本：call_id 换成本次请求值，advisor 只调一次、审计仍一行。"""
    env = make_harness(tmp_path)
    advisor = ScriptedAdvisor()
    service = AdvisorService(env.connection, env.clock, advisor_config(), advisor)
    first = service.advise(make_request(call_id="call-1", evidence=("shot-a",)), run_id=RUN_ID)
    second = service.advise(make_request(call_id="call-2", evidence=("shot-a",)), run_id=RUN_ID)

    assert advisor.calls == 1
    assert second.status == first.status
    assert second.result == first.result
    assert second.confidence == first.confidence
    assert second.call_id == "call-2"
    assert second is not first
    assert audit_row_count(env.connection) == 1


def test_cache_hit_isolates_caller_mutation(tmp_path: Path) -> None:
    """同键两次命中：突变首次命中的 result/usage 嵌套字段，第二次命中仍是原值。"""
    env = make_harness(tmp_path)
    original = ok_response(
        call_id="call-1",
        result=screen_triage_result(),
        usage={"input_tokens": 1200, "detail": {"cached_tokens": 0}},
    )
    advisor = ScriptedAdvisor((original,))
    service = AdvisorService(env.connection, env.clock, advisor_config(), advisor)
    first = service.advise(make_request(call_id="call-1", evidence=("shot-a",)), run_id=RUN_ID)
    first.result["action"]["target"][0] = -1
    first.result["action"]["why"] = "被调用方改写"
    first.usage["detail"]["cached_tokens"] = 999

    second = service.advise(make_request(call_id="call-2", evidence=("shot-a",)), run_id=RUN_ID)

    assert advisor.calls == 1
    assert second.call_id == "call-2"
    assert second.result == screen_triage_result()
    assert second.result["action"]["target"] == [1000, 640]
    assert second.result["action"]["why"] == "关闭公告"
    assert second.result["observation"] == "活动公告弹窗，右下角有确认按钮"
    assert second.usage == {"input_tokens": 1200, "detail": {"cached_tokens": 0}}
    assert second.result is not first.result
    assert second.result["action"] is not first.result["action"]
    assert second.result["action"]["target"] is not first.result["action"]["target"]
    assert second.usage is not first.usage
    assert second.usage["detail"] is not first.usage["detail"]


def test_cache_put_isolates_caller_mutation() -> None:
    """put 后调用方继续改写自己持有的 result/usage 嵌套结构，缓存内仍是写入时的值。"""
    cache = ResponseCache(ttl=timedelta(hours=1))
    response = AdvisorResponse(
        status=AdvisorStatus.OK,
        confidence=0.9,
        result={"action": {"target": [1, 2]}},
        usage={"detail": {"tokens": 5}},
        call_id="call-1",
    )
    cache.put("key-1", response, now=T0)
    response.result["action"]["target"][0] = 999
    response.usage["detail"]["tokens"] = 999

    cached = cache.get("key-1", now=T0 + timedelta(minutes=1))

    assert cached is not None
    assert cached.result == {"action": {"target": [1, 2]}}
    assert cached.usage == {"detail": {"tokens": 5}}
    assert cached.call_id == "call-1"


def test_cache_ttl_expiry_and_capacity(tmp_path: Path) -> None:
    """TTL 过期不再命中；第 257 个键入缓后最久未用的首个键被淘汰。"""
    env = make_harness(tmp_path, with_run=False)
    advisor = ScriptedAdvisor()
    config = advisor_config(
        cache_ttl_hours=1,
        max_calls_per_run=10000,
        max_calls_per_day=10000,
        max_cost_per_run=10000.0,
        max_cost_per_day=10000.0,
    )
    service = AdvisorService(env.connection, env.clock, config, advisor)
    request = make_request(call_id="call-1", evidence=("shot-ttl",))

    service.advise(request)
    env.clock.advance(timedelta(minutes=30))
    service.advise(make_request(call_id="call-2", evidence=("shot-ttl",)))
    assert advisor.calls == 1

    env.clock.advance(timedelta(hours=2))
    service.advise(make_request(call_id="call-3", evidence=("shot-ttl",)))
    assert advisor.calls == 2

    for index in range(257):
        service.advise(make_request(call_id=f"fill-{index}", evidence=(f"shot-{index}",)))
    assert advisor.calls == 2 + 257

    service.advise(make_request(call_id="call-4", evidence=("shot-ttl",)))
    assert advisor.calls == 2 + 257 + 1


def test_cache_key_distinguishes_kind_context_and_key() -> None:
    """cache_key、kind、context 任一不同即不同键；evidence 缺省兜底独立成键。"""
    keyed = build_cache_key(make_request(), "shot-a")
    assert keyed == build_cache_key(make_request(), "shot-a")
    assert keyed != build_cache_key(make_request(), "shot-b")
    assert keyed != build_cache_key(make_request(kind="failure_attribution"), "shot-a")
    assert keyed != build_cache_key(make_request(context={"phase": "execute"}), "shot-a")
    assert keyed != build_cache_key(make_request(evidence=("ev-9",)), None)
