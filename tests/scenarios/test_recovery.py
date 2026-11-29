"""场景：恢复策略驱动重试、退避、动作路由与预算耗尽。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from contracts import (
    EnvironmentRef,
    EventType,
    PhaseResult,
    RecoveryAction,
    RecoveryResult,
    RunContext,
    RunState,
    ScriptHandle,
    ScriptRef,
    VerdictStatus,
)
from core.clock import VirtualClock
from core.events.replay import replay_run
from core.jobs.run_service import JobRunService
from core.plugins.registry import PluginCapabilities, PluginRegistry
from core.worker.executor import ExecutorOptions, WorkerExecutor
from plugins.fake.plugin import FakeEnvironmentProvider, FakeScriptAdapter, FakeVerifier
from storage import migrate, open_database
from storage.repositories.job_runs import NewRun
from storage.repositories.verdicts import VerdictRepository
from tests.scenarios.worker_lifecycle_support import orphan_recovery_finished

T0 = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
TEMPLATE_ID = "template-1"
ENV_ID = "env-1"


def insert_template(
    connection: sqlite3.Connection,
    scenario: str,
    *,
    fail_times: int = 0,
    recovery: dict[str, object] | None = None,
) -> None:
    connection.execute(
        "INSERT INTO job_templates (id, name, plugin_id, environment_id, config, "
        "config_schema_version, verification_policy, recovery_policy, enabled, "
        "created_at, updated_at) VALUES (?, '日常', 'fake', ?, ?, '1', ?, ?, 1, ?, ?)",
        (
            TEMPLATE_ID,
            ENV_ID,
            json.dumps({"scenario": scenario, "fail_times": fail_times}),
            json.dumps(
                {
                    "id": "fake-policy",
                    "verifier_plugin_id": "fake",
                    "required_evidence": ["log"],
                    "params": {},
                }
            ),
            json.dumps(recovery or {}),
            T0.isoformat(),
            T0.isoformat(),
        ),
    )


@pytest.fixture
def env(
    tmp_path: Path,
) -> Iterator[tuple[sqlite3.Connection, VirtualClock, JobRunService, Path]]:
    connection = open_database(tmp_path / "state.db")
    migrate(connection)
    clock = VirtualClock(T0)
    try:
        yield connection, clock, JobRunService(connection, clock), tmp_path / "data"
    finally:
        connection.close()


@dataclass(frozen=True, slots=True)
class RunOverrides:
    """prepare_run 的 NewRun 字段覆盖：默认按 T0 整点、无截止、键 run-key。"""

    scheduled_at: datetime = T0
    deadline_at: datetime | None = None
    key: str = "run-key"


_DEFAULT_OVERRIDES = RunOverrides()


def prepare_run(
    connection: sqlite3.Connection,
    runs: JobRunService,
    overrides: RunOverrides = _DEFAULT_OVERRIDES,
) -> str:
    record, _ = runs.create_scheduled(
        NewRun(
            template_id=TEMPLATE_ID,
            schedule_id=None,
            scheduled_at=overrides.scheduled_at,
            created_at=T0,
            idempotency_key=overrides.key,
            priority=0,
            deadline_at=overrides.deadline_at,
        )
    )
    runs.enqueue(record.id)
    return record.id


@dataclass(frozen=True, slots=True)
class ExecutorStubs:
    """make_executor 的假件注入：缺省用各自的 Fake 实现。"""

    provider: FakeEnvironmentProvider | None = None
    script: FakeScriptAdapter | None = None


_DEFAULT_STUBS = ExecutorStubs()


def make_executor(
    connection: sqlite3.Connection,
    clock: VirtualClock,
    data_root: Path,
    stubs: ExecutorStubs = _DEFAULT_STUBS,
) -> WorkerExecutor:
    registry = PluginRegistry()
    registry.register(
        PluginCapabilities(
            plugin_id="fake",
            environment=FakeEnvironmentProvider() if stubs.provider is None else stubs.provider,
            script=FakeScriptAdapter() if stubs.script is None else stubs.script,
            verifier=FakeVerifier(),
        )
    )
    return WorkerExecutor(connection, clock, registry, ExecutorOptions(data_root=data_root))


def event_types(connection: sqlite3.Connection, run_id: str) -> list[str]:
    rows = connection.execute(
        "SELECT type FROM run_events WHERE run_id = ? ORDER BY seq",
        (run_id,),
    ).fetchall()
    return [str(row[0]) for row in rows]


class _FailedResetProvider(FakeEnvironmentProvider):
    """reset 返回失败结果：恢复动作执行失败转停手的构造。"""

    def reset(self, env: EnvironmentRef, ctx: RunContext) -> PhaseResult:
        self.calls.append("reset")
        return PhaseResult(ok=False, error_code="E_ENV_UNREACHABLE", detail="fake 复位失败")


class _CrashingResetProvider(FakeEnvironmentProvider):
    """reset 抛异常：恢复动作执行失败转停手的构造。"""

    def reset(self, env: EnvironmentRef, ctx: RunContext) -> PhaseResult:
        self.calls.append("reset")
        raise RuntimeError("fake 复位崩溃")


class _CrashingRecoverScript(FakeScriptAdapter):
    """recover 抛异常：restart_script 动作执行失败转停手的构造。"""

    def recover(
        self,
        handle: ScriptHandle,
        ctx: RunContext,
        action: RecoveryAction,
    ) -> RecoveryResult:
        self.calls.append("recover")
        raise RuntimeError("fake 恢复崩溃")


def test_retry_then_success(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    connection, clock, runs, data_root = env
    insert_template(
        connection,
        "fail",
        fail_times=1,
        recovery={"max_attempts": 3, "backoff_seconds": [30, 120, 300]},
    )
    run_id = prepare_run(connection, runs)
    script = FakeScriptAdapter()
    executor = make_executor(connection, clock, data_root, ExecutorStubs(script=script))
    first = executor.execute(run_id)
    assert first.state is RunState.RECOVERING
    assert first.attempt == 1
    assert "recover" in script.calls
    assert "recovery.started" in event_types(connection, run_id)
    clock.advance(timedelta(seconds=29))
    assert executor.execute(run_id).state is RunState.RECOVERING
    clock.advance(timedelta(seconds=1))
    final = executor.execute(run_id)
    assert final.state is RunState.SUCCEEDED
    assert final.attempt == 1
    assert [item.status for item in VerdictRepository(connection).for_run(run_id)] == [
        VerdictStatus.COMPLETED
    ]
    assert "recovery.finished" in event_types(connection, run_id)


def test_retry_budget_exhaustion(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    connection, clock, runs, data_root = env
    insert_template(
        connection,
        "fail",
        recovery={"max_attempts": 2, "backoff_seconds": [30]},
    )
    run_id = prepare_run(connection, runs)
    executor = make_executor(connection, clock, data_root)
    assert executor.execute(run_id).state is RunState.RECOVERING
    clock.advance(timedelta(seconds=30))
    exhausted = executor.execute(run_id)
    assert exhausted.state is RunState.FAILED
    assert exhausted.error_code == "E_RECOVERY_EXHAUSTED"
    assert "recovery.finished" in event_types(connection, run_id)


def test_environment_failure_routes_to_reset(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    connection, clock, runs, data_root = env
    insert_template(connection, "never-ready", recovery={"max_attempts": 3})
    run_id = prepare_run(connection, runs)
    provider = FakeEnvironmentProvider()
    executor = make_executor(connection, clock, data_root, ExecutorStubs(provider=provider))
    result = executor.execute(run_id)
    assert result.state is RunState.RECOVERING
    assert result.attempt == 1
    assert "reset" in provider.calls


def test_deadline_aborts_without_retry(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    connection, clock, runs, data_root = env
    insert_template(connection, "instant")
    run_id = prepare_run(connection, runs, RunOverrides(deadline_at=T0 + timedelta(minutes=30)))
    clock.advance(timedelta(hours=1))
    result = make_executor(connection, clock, data_root).execute(run_id)
    assert result.state is RunState.FAILED
    assert result.error_code == "E_DEADLINE"


def test_disabled_reset_falls_back_to_retry(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    connection, clock, runs, data_root = env
    insert_template(
        connection,
        "never-ready",
        recovery={"max_attempts": 3, "reset_environment": False},
    )
    run_id = prepare_run(connection, runs)
    provider = FakeEnvironmentProvider()
    result = make_executor(connection, clock, data_root, ExecutorStubs(provider=provider)).execute(
        run_id
    )
    assert result.state is RunState.RECOVERING
    assert "reset" not in provider.calls


def test_legacy_unbounded_policy_fails_with_config_error(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    """历史越界策略不做迁移：执行期解析失败按 E_CONFIG 收口，不进重试循环。"""
    connection, clock, runs, data_root = env
    insert_template(
        connection,
        "fail",
        fail_times=5,
        recovery={"max_attempts": 10**9, "backoff_seconds": [0]},
    )
    run_id = prepare_run(connection, runs)
    executor = make_executor(connection, clock, data_root)
    result = executor.execute(run_id)
    assert result.state is RunState.FAILED
    assert result.error_code == "E_CONFIG"
    assert result.attempt == 0


def test_plugin_emit_of_kernel_event_fails_the_call(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
) -> None:
    """docs/04-契约-接口.md：插件只能写 run.signal；写内核事件时本次调用按 E_PLUGIN 失败。"""

    class KernelEventScript(FakeScriptAdapter):
        def launch(self, script: ScriptRef, ctx: RunContext) -> ScriptHandle:
            ctx.emit("plugin.loaded", {})
            raise AssertionError("emit 不应放行内核事件")

    connection, clock, runs, data_root = env
    insert_template(connection, "instant", recovery={"max_attempts": 3})
    run_id = prepare_run(connection, runs)
    executor = make_executor(
        connection, clock, data_root, ExecutorStubs(script=KernelEventScript())
    )
    result = executor.execute(run_id)
    # E_PLUGIN 未归类进恢复类别，按 system 处置：默认动作 abort，直接落 failed。
    assert result.state is RunState.FAILED
    assert result.error_code == "E_PLUGIN"
    assert "plugin.loaded" not in event_types(connection, run_id)


@dataclass(frozen=True, slots=True)
class _ActionFailureCase:
    """动作失败转停手的一种构造：场景、桩件、原动作与触发错误码。"""

    scenario: str
    stubs: ExecutorStubs
    primary_action: str
    error_code: str


_ACTION_FAILURE_CASES = [
    _ActionFailureCase(
        scenario="never-ready",
        stubs=ExecutorStubs(provider=_FailedResetProvider()),
        primary_action="reset_environment",
        error_code="E_ENV_WAKE_TIMEOUT",
    ),
    _ActionFailureCase(
        scenario="never-ready",
        stubs=ExecutorStubs(provider=_CrashingResetProvider()),
        primary_action="reset_environment",
        error_code="E_ENV_WAKE_TIMEOUT",
    ),
    _ActionFailureCase(
        scenario="fail",
        stubs=ExecutorStubs(script=_CrashingRecoverScript()),
        primary_action="restart_script",
        error_code="E_SCRIPT_TASK_FAILED",
    ),
]

# 用例 id 单独成行：装饰器折行会计入函数规模上限，四个 id 内联会把该用例顶过 50 行。
_CASE_IDS = ("reset-failed-result", "reset-crash", "recover-crash")


@pytest.mark.parametrize("case", _ACTION_FAILURE_CASES, ids=_CASE_IDS)
def test_action_failure_aborts_with_paired_recovery_events(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, Path],
    case: _ActionFailureCase,
) -> None:
    """恢复动作执行失败转停手：原动作对完整，abort 决策另有自己的 started/finished 一对。"""
    connection, clock, runs, data_root = env
    insert_template(
        connection,
        case.scenario,
        fail_times=1,
        recovery={"max_attempts": 3, "backoff_seconds": [30]},
    )
    run_id = prepare_run(connection, runs)
    executor = make_executor(connection, clock, data_root, case.stubs)
    result = executor.execute(run_id)
    assert result.state is RunState.FAILED
    assert result.error_code == case.error_code
    events = runs.events(run_id)
    started = [event for event in events if event.type == EventType.RECOVERY_STARTED.value]
    finished = [event for event in events if event.type == EventType.RECOVERY_FINISHED.value]
    primary_failed = [
        event
        for event in finished
        if event.payload.get("action") == case.primary_action
        and event.payload.get("result") == "failed"
    ]
    abort_started = [event for event in started if event.payload.get("action") == "abort"]
    abort_finished = [event for event in finished if event.payload.get("action") == "abort"]
    assert len(primary_failed) == 1
    assert len(abort_started) == 1
    assert abort_started[0].payload.get("attempt") == 1
    assert len(abort_finished) == 1
    assert abort_finished[0].payload.get("result") == "aborted"
    # 每条 finished 都能回溯到同 action 且未配对的 started：流内无孤儿 finished。
    assert orphan_recovery_finished(events) == []
    changed = [event for event in events if event.type == EventType.RUN_STATE_CHANGED.value]
    terminal = [event for event in changed if event.payload.get("to_state") == "failed"]
    assert len(terminal) == 1
    assert terminal[0].payload.get("reason") == "aborted"
    run_finished = [event for event in events if event.type == EventType.RUN_FINISHED.value]
    assert len(run_finished) == 1
    assert run_finished[0].payload.get("status") == "failed"
    # abort 对夹在原动作失败结果与流尾之间：started 早于终态迁移，finished 晚于 run.finished。
    assert primary_failed[0].seq < abort_started[0].seq < terminal[0].seq
    assert run_finished[0].seq < abort_finished[0].seq
    snapshot = replay_run(events)
    assert snapshot is not None
    assert snapshot.attempt == 1
