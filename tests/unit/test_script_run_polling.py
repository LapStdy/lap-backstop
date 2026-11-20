"""ScriptRun.wait 的观察节奏单元测试：间隔等待、预算软护栏、截止与取消语义。

docs/05：内核按 worker.observe_interval_seconds（默认 5 秒，可配 1–30）轮询；
观察次数预算不是超时，wait 只在到达截止时间时返回 None。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from contracts import (
    CancelToken,
    Clock,
    EnvironmentRef,
    Logger,
    RunContext,
    RunState,
    ScriptHandle,
    ScriptObservation,
    ScriptState,
)
from core.clock import VirtualClock
from core.environments.service import EnvironmentCall
from core.worker.run_scope import CancelFlag, RunScope
from core.worker.script_run import ScriptRun
from plugins.fake.plugin import FakeEnvironmentProvider, FakeScriptAdapter, FakeVerifier
from storage.repositories.job_runs import JobRunRecord
from storage.repositories.job_templates import JobTemplateRow

T0 = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
# 等待秒数应等于 config/defaults.toml 的 worker.observe_interval_seconds。
OBSERVE_INTERVAL_SECONDS = 5
HANDLE = ScriptHandle(id="fake-run-1")

_RUN = JobRunRecord(
    id="run-1",
    template_id="template-1",
    schedule_id=None,
    scheduled_at=T0,
    created_at=T0,
    idempotency_key="key",
    state=RunState.EXECUTING,
    attempt=1,
    priority=0,
    deadline_at=None,
    started_at=None,
    finished_at=None,
    verdict_id=None,
    error_code=None,
    detail={},
)

_TEMPLATE = JobTemplateRow(
    id="template-1",
    name="日常",
    plugin_id="fake",
    environment_id="env-1",
    config={},
    config_schema_version="1",
    verification_policy={},
    recovery_policy={},
    enabled=True,
)


class _PacedClock:
    """假时钟兼假等待动作：时刻恒定，sleep 记录等待秒数。"""

    def __init__(self, now: datetime) -> None:
        self._now = now
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return 0.0

    def utc_now(self) -> datetime:
        return self._now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


class _RecordingLogger:
    """结构化日志假件：warn 事件留档，其余级别丢弃。"""

    def __init__(self) -> None:
        self.warns: list[Mapping[str, Any]] = []

    def debug(self, fields: Mapping[str, Any]) -> None:
        return None

    def info(self, fields: Mapping[str, Any]) -> None:
        return None

    def warn(self, fields: Mapping[str, Any]) -> None:
        self.warns.append(fields)

    def error(self, fields: Mapping[str, Any]) -> None:
        return None


class _ScriptedScriptAdapter(FakeScriptAdapter):
    """按观察次数脚本化：前 running_times 次报运行中，之后报正常退出。"""

    def __init__(
        self,
        running_times: int,
        on_observe: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._running_times = running_times
        self._on_observe = on_observe
        self.observes = 0

    def observe(self, handle: ScriptHandle, ctx: RunContext) -> ScriptObservation:
        self.observes += 1
        if self._on_observe is not None:
            self._on_observe()
        if self.observes <= self._running_times:
            return ScriptObservation(state=ScriptState.RUNNING, since=ctx.clock.utc_now())
        return ScriptObservation(state=ScriptState.EXITED, since=ctx.clock.utc_now())


def make_scope(
    clock: Clock,
    cancel: CancelToken,
    deadline: datetime,
    log: Logger,
) -> RunScope:
    """wait 所需的最小运行范围：时钟、取消令牌、截止时间与日志都来自运行上下文。"""
    context = RunContext(
        run_id="run-1",
        attempt=1,
        template_id="template-1",
        plugin_id="fake",
        environment_id="env-1",
        config={},
        work_dir=Path("work/run-1"),
        evidence_dir=Path("evidence/run-1"),
        deadline_at=deadline,
        cancel=cancel,
        clock=clock,
        secrets={},
        log=log,
        emit=lambda event, payload: None,
        record_evidence=lambda kind, path, summary: "evidence-1",
    )
    return RunScope(
        run=_RUN,
        template=_TEMPLATE,
        call=EnvironmentCall(
            environment_id="env-1",
            provider=FakeEnvironmentProvider(),
            ref=EnvironmentRef(id="env-1", provider_id="fake"),
            ctx=context,
        ),
        script=FakeScriptAdapter(),
        verifier=FakeVerifier(),
        context=context,
    )


def test_wait_sleeps_between_observations() -> None:
    """两次观察之间有等待：等待秒数等于配置间隔，等待次数等于观察次数减一。"""
    clock = _PacedClock(T0)
    scope = make_scope(clock, CancelFlag(), T0 + timedelta(hours=1), _RecordingLogger())
    script = _ScriptedScriptAdapter(running_times=3)
    runner = ScriptRun(script, _RecordingLogger(), clock.sleep)
    observation = runner.wait(scope, HANDLE)
    assert observation is not None
    assert observation.state is ScriptState.EXITED
    assert script.observes == 4
    assert clock.sleeps == [OBSERVE_INTERVAL_SECONDS] * 3


def test_wait_does_not_timeout_on_observation_budget() -> None:
    """观察次数预算不是超时：到量只记一条 WARN，继续观察到终态而不是返回 None。"""
    clock = _PacedClock(T0)
    log = _RecordingLogger()
    scope = make_scope(clock, CancelFlag(), T0 + timedelta(hours=1), log)
    script = _ScriptedScriptAdapter(running_times=15)
    runner = ScriptRun(script, log, clock.sleep)
    observation = runner.wait(scope, HANDLE)
    assert observation is not None
    assert observation.state is ScriptState.EXITED
    assert script.observes == 16
    assert len(clock.sleeps) == 15
    assert [(warn["event"], warn["observations"]) for warn in log.warns] == [
        ("executor.observe_budget_exceeded", 10)
    ]


def test_wait_returns_none_only_at_deadline() -> None:
    """到截止时间才返回 None：观察持续到时钟到达 deadline，而不是观察次数用尽。"""
    clock = VirtualClock(T0)
    scope = make_scope(clock, CancelFlag(), T0 + timedelta(seconds=30), _RecordingLogger())
    script = _ScriptedScriptAdapter(running_times=10**6)
    runner = ScriptRun(
        script,
        _RecordingLogger(),
        lambda seconds: clock.advance(timedelta(seconds=seconds)),
    )
    observation = runner.wait(scope, HANDLE)
    assert observation is None
    assert clock.utc_now() == T0 + timedelta(seconds=30)
    assert script.observes == 7


def test_cancel_returns_immediately() -> None:
    """取消优先：观察一帧后取消已置位，立即返回该帧观察且不等待。"""
    clock = _PacedClock(T0)
    flag = CancelFlag()
    scope = make_scope(clock, flag, T0 + timedelta(hours=1), _RecordingLogger())
    script = _ScriptedScriptAdapter(running_times=1, on_observe=flag.cancel)
    runner = ScriptRun(script, _RecordingLogger(), clock.sleep)
    observation = runner.wait(scope, HANDLE)
    assert observation is not None
    assert observation.state is ScriptState.RUNNING
    assert script.observes == 1
    assert clock.sleeps == []
