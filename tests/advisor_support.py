"""Advisor 服务测试共享夹具：迁移库、脚本化替身与固定契约对象。

替身不联网、不 sleep；阻塞协调用 Event 的有界等待，锁等待用短 ``deadline_ms``。
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from contracts import AdvisorRequest, AdvisorResponse, AdvisorStatus, RunContext
from core.advisor.config import AdvisorConfig
from core.clock import VirtualClock
from storage import migrate, open_database
from storage.defaults import default

T0 = datetime(2026, 11, 23, 10, 0, tzinfo=UTC)  # 上海时间 18:00，尚在当日
RUN_ID = "run-adv-1"
GATE_TIMEOUT_SECONDS = 10.0

_BASE_CONFIG = AdvisorConfig(
    enabled=True,
    configured=True,
    base_url="https://advisor.example.com",
    api_key="test-key",
    model="test-model",
    timeout_ms=20000,
    max_calls_per_run=8,
    max_calls_per_day=40,
    max_cost_per_run=0.30,
    max_cost_per_day=1.00,
    confidence_min=0.7,
    forbidden_regions=(),
    cache_ttl_hours=24,
)

_BASE_REQUEST = AdvisorRequest(
    kind="screen_triage",
    context={"phase": "verify", "expected": "主界面"},
    evidence=("ev-1",),
    budget={"max_output_tokens": 800},
    call_id="call-1",
    schema_version=1,
    job_run_id=RUN_ID,
    plugin_id="maa",
    deadline_ms=20000,
)

_BASE_USAGE: dict[str, object] = {
    "input_tokens": 1200,
    "output_tokens": 180,
    "cost_cny": 0.01,
}


def screen_triage_result(**overrides: Any) -> dict[str, Any]:
    """docs/08-行为-AI介入.md 分诊形态的最小合法 result；按用例需要覆盖字段。"""
    result: dict[str, Any] = {
        "observation": "活动公告弹窗，右下角有确认按钮",
        "diagnosis": "固定弹窗挡路",
        "action": {"type": "click", "target": [1000, 640], "why": "关闭公告"},
        "fallback": "none",
    }
    result.update(overrides)
    return result


_BASE_RESPONSE = AdvisorResponse(
    status=AdvisorStatus.OK,
    confidence=0.9,
    result=screen_triage_result(),
    usage=dict(_BASE_USAGE),
    call_id="call-1",
    model="test-model",
    prompt_version="advisor/1",
)

_ERROR_RESPONSE = AdvisorResponse(
    status=AdvisorStatus.ERROR,
    confidence=0.0,
    result={"reason": "fake advisor error 形态：模拟建议调用失败"},
    usage={},
    call_id="call-1",
    model="test-model",
    prompt_version="advisor/1",
)


def advisor_config(**overrides: Any) -> AdvisorConfig:
    """固定三要素与其余默认值的生效配置；按用例需要覆盖预算与缓存字段。"""
    return replace(_BASE_CONFIG, **overrides)


def make_request(**overrides: Any) -> AdvisorRequest:
    """默认分诊请求；evidence/call_id 等按用例覆盖以错开缓存键。"""
    return replace(_BASE_REQUEST, **overrides)


def ok_response(**overrides: Any) -> AdvisorResponse:
    """默认合法 ok 响应；usage 与 result 按用例覆盖。"""
    return replace(_BASE_RESPONSE, **overrides)


def error_response(**overrides: Any) -> AdvisorResponse:
    """docs/08-行为-AI介入.md error 形态：result 只带 reason，置信 0；按用例覆盖字段。"""
    return replace(_ERROR_RESPONSE, **overrides)


def abstain_response(call_id: str = "call-1") -> AdvisorResponse:
    """docs/08-行为-AI介入.md abstain 形态：置信 0、空结果。"""
    return AdvisorResponse(
        status=AdvisorStatus.ABSTAIN,
        confidence=0.0,
        result={},
        usage={},
        call_id=call_id,
        model="test-model",
        prompt_version="advisor/1",
    )


@dataclass(frozen=True, slots=True)
class Harness:
    """一份迁移完成的库、一只虚拟时钟与一个已登记运行。"""

    connection: sqlite3.Connection
    clock: VirtualClock
    run_id: str


def make_harness(tmp_path: Path, *, with_run: bool = True, threadsafe: bool = False) -> Harness:
    """建库迁移；with_run 落模板与运行行，threadsafe 供并发用例跨线程复用。"""
    connection = (
        _open_threadsafe(tmp_path) if threadsafe else open_database(tmp_path / "advisor.db")
    )
    migrate(connection)
    if with_run:
        insert_run(connection, RUN_ID, at=T0)
    return Harness(connection=connection, clock=VirtualClock(T0), run_id=RUN_ID)


def _open_threadsafe(tmp_path: Path) -> sqlite3.Connection:
    """跨线程用例的连接：check_same_thread=False，其余口径与 open_database 一致。

    服务把全部连接访问约束在并发槽内串行执行，等待方拿到槽之前不触碰连接。
    """
    busy_timeout_ms = int(default("storage", "busy_timeout_ms"))
    connection = sqlite3.connect(
        tmp_path / "advisor.db",
        timeout=busy_timeout_ms / 1000,
        isolation_level=None,
        check_same_thread=False,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(f"PRAGMA busy_timeout = {busy_timeout_ms}")
    connection.execute("PRAGMA synchronous = NORMAL")
    return connection


def insert_run(
    connection: sqlite3.Connection,
    run_id: str = RUN_ID,
    *,
    at: datetime = T0,
) -> str:
    """落一条最小模板行与运行行，满足 advisor_calls 与 run_events 的外键。"""
    connection.execute(
        "INSERT INTO job_templates (id, name, plugin_id, environment_id, config, "
        "config_schema_version, verification_policy, recovery_policy, enabled, "
        "created_at, updated_at) "
        "VALUES ('template-adv', '建议模板', 'fake', 'env-adv', '{}', '1', "
        '\'{"id": "p", "verifier_plugin_id": "fake", "required_evidence": []}\', '
        "'{}', 1, ?, ?)",
        (at.isoformat(), at.isoformat()),
    )
    connection.execute(
        "INSERT INTO job_runs (id, template_id, created_at, idempotency_key, state) "
        "VALUES (?, 'template-adv', ?, ?, 'scheduled')",
        (run_id, at.isoformat(), f"idem-{run_id}"),
    )
    return run_id


def audit_row_count(connection: sqlite3.Connection) -> int:
    """advisor_calls 当前行数。"""
    row = connection.execute("SELECT COUNT(*) FROM advisor_calls").fetchone()
    assert row is not None
    return int(row[0])


class ScriptedAdvisor:
    """脚本化替身：按序返回响应或抛异常，脚本耗尽后回默认合法响应。

    ``gate`` 置位前挂起每次调用，用来让第一个调用者占住并发槽；
    ``entered`` 在每次进入时置位，供主线程确认调用已开始。
    并发峰值 ``max_active`` 用于断言任何时刻进入建议调用的不超过 1。
    """

    def __init__(
        self,
        script: tuple[AdvisorResponse | Exception, ...] = (),
        *,
        gate: threading.Event | None = None,
        entered: threading.Event | None = None,
    ) -> None:
        self._script = script
        self._gate = gate
        self.entered = entered
        self.calls = 0
        self.max_active = 0
        self._active = 0
        self._counter_lock = threading.Lock()

    def advise(self, ctx: RunContext, request: AdvisorRequest) -> AdvisorResponse:
        """按脚本应答；调用与并发统计全程记账。"""
        with self._counter_lock:
            self.calls += 1
            self._active += 1
            self.max_active = max(self.max_active, self._active)
        if self.entered is not None:
            self.entered.set()
        try:
            if self._gate is not None:
                self._gate.wait(timeout=GATE_TIMEOUT_SECONDS)
            if self.calls <= len(self._script):
                item = self._script[self.calls - 1]
                if isinstance(item, Exception):
                    raise item
                assert isinstance(item, AdvisorResponse)
                return replace(item, call_id=request.call_id)
            return ok_response(call_id=request.call_id)
        finally:
            with self._counter_lock:
                self._active -= 1


__all__ = [
    "GATE_TIMEOUT_SECONDS",
    "RUN_ID",
    "T0",
    "Harness",
    "ScriptedAdvisor",
    "abstain_response",
    "advisor_config",
    "audit_row_count",
    "error_response",
    "insert_run",
    "make_harness",
    "make_request",
    "ok_response",
    "screen_triage_result",
]
