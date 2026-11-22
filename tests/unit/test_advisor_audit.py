"""审计：每次真实调用落一行 advisor_calls，字段、用量与单事务口径可核对。

被拒与降级同样落行；关闭、预算与缓存命中路径不落行。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from contracts import EventType
from core.advisor.service import AdvisorService, reset_shared_runtime
from storage.repositories.events import EventLog
from tests.advisor_support import (
    RUN_ID,
    T0,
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


RESULT_KEYS = {
    "status",
    "confidence",
    "duration_ms",
    "input_digest",
    "output_digest",
    "adopted",
    "degrade_reason",
}


def _rows(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    rows = connection.execute("SELECT * FROM advisor_calls ORDER BY rowid").fetchall()
    return list(rows)


def test_audit_row_fields_and_costs(tmp_path: Path) -> None:
    """行字段齐全、tokens/cost 按 usage 汇总、result 键集精确、与事件同批落盘。"""
    env = make_harness(tmp_path)
    advisor = ScriptedAdvisor()
    service = AdvisorService(env.connection, env.clock, advisor_config(), advisor)

    service.advise(make_request(call_id="call-1"), run_id=RUN_ID)

    rows = _rows(env.connection)
    assert len(rows) == 1
    row = rows[0]
    assert len(row["id"]) == 32
    assert row["run_id"] == RUN_ID
    assert row["purpose"] == "screen_triage"
    assert row["model"] == "test-model"
    assert row["tokens"] == 1200 + 180
    assert row["cost"] == 0.01
    assert row["created_at"] == T0.isoformat()
    result = json.loads(row["result"])
    assert set(result) == RESULT_KEYS
    assert result["status"] == "ok"
    assert result["confidence"] == 0.9
    assert result["adopted"] is True
    assert result["degrade_reason"] is None
    assert len(result["input_digest"]) == 64
    assert len(result["output_digest"]) == 64
    assert isinstance(result["duration_ms"], int)

    events = EventLog(env.connection).events_for_run(RUN_ID)
    assert any(event.type == EventType.ADVISOR_RESPONDED.value for event in events)


def test_audit_covers_degraded_and_rejected_calls(tmp_path: Path) -> None:
    """异常降级、error 形态降级与校验拒绝各落一行，原因与摘要各就位。"""
    env = make_harness(tmp_path)
    invalid = ok_response(call_id="c3", result={**screen_triage_result(), "bonus": 1})
    advisor = ScriptedAdvisor((RuntimeError("boom"), error_response(call_id="c2"), invalid))
    service = AdvisorService(env.connection, env.clock, advisor_config(), advisor)

    service.advise(make_request(call_id="c1", evidence=("e1",)), run_id=RUN_ID)
    service.advise(make_request(call_id="c2", evidence=("e2",)), run_id=RUN_ID)
    service.advise(make_request(call_id="c3", evidence=("e3",)), run_id=RUN_ID)

    rows = _rows(env.connection)
    assert len(rows) == 3
    exception_row, error_row, rejected_row = rows
    assert exception_row["run_id"] == RUN_ID
    assert exception_row["tokens"] == 0
    assert exception_row["cost"] == 0.0
    assert exception_row["model"] == "test-model"
    first = json.loads(exception_row["result"])
    assert first["status"] == "abstain"
    assert first["adopted"] is False
    assert first["degrade_reason"] == "RuntimeError"
    assert first["output_digest"] is None

    second = json.loads(error_row["result"])
    assert second["adopted"] is False
    assert second["degrade_reason"] == "fake advisor error 形态：模拟建议调用失败"
    assert len(second["output_digest"]) == 64

    third = json.loads(rejected_row["result"])
    assert third["adopted"] is False
    assert "bonus" in third["degrade_reason"]
    assert len(third["output_digest"]) == 64


def test_audit_skipped_without_real_call(tmp_path: Path) -> None:
    """关闭与预算路径不落行；缓存命中不落行。"""
    env = make_harness(tmp_path)
    disabled = AdvisorService(
        env.connection, env.clock, advisor_config(enabled=False), ScriptedAdvisor()
    )
    disabled.advise(make_request(call_id="d", evidence=("d",)), run_id=RUN_ID)
    assert audit_row_count(env.connection) == 0

    budgeted = AdvisorService(
        env.connection, env.clock, advisor_config(max_calls_per_run=1), ScriptedAdvisor()
    )
    budgeted.advise(make_request(call_id="b1", evidence=("b1",)), run_id=RUN_ID)
    budgeted.advise(make_request(call_id="b2", evidence=("b2",)), run_id=RUN_ID)
    assert audit_row_count(env.connection) == 1

    cached = AdvisorService(env.connection, env.clock, advisor_config(), ScriptedAdvisor())
    cached.advise(make_request(call_id="h1", evidence=("shot-h",)), run_id=RUN_ID)
    cached.advise(make_request(call_id="h2", evidence=("shot-h",)), run_id=RUN_ID)
    assert audit_row_count(env.connection) == 2
