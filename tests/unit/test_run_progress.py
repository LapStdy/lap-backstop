"""RunProgressRegistry 的推进证据登记：执行侧每个阶段与每次脚本观察都刷新。

docs/09 资源租约：续租判据依赖运行级推进证据，证据的写点必须覆盖「派发登记、
阶段边界、脚本观察」三类推进点，让长跑运行不会因证据停更被误判失活。
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from contracts import RunContext, RunState, ScriptHandle, ScriptObservation, ScriptState
from core.clock import VirtualClock
from core.jobs.run_service import JobRunService
from core.plugins.registry import PluginCapabilities, PluginRegistry
from core.worker.executor import ExecutorOptions, WorkerExecutor
from core.worker.run_progress import RunProgressRegistry
from plugins.fake.plugin import FakeEnvironmentProvider, FakeScriptAdapter, FakeVerifier
from storage import migrate, open_database
from storage.repositories.job_runs import NewRun
from storage.repositories.resources import ResourceRepository, ResourceSpec

T0 = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
TEMPLATE_ID = "template-1"
ENV_ID = "env-1"
PHASE_COUNT = 4  # prepare、execute、verify、cleanup 各刷新一次
OBSERVE_TIMES = 3


class _CountingProgress(RunProgressRegistry):
    """计数的证据登记：统计 touch 次数，其余行为同父类。"""

    def __init__(self) -> None:
        super().__init__()
        self.touches = 0

    def touch(self, run_id: str, at: datetime) -> None:
        self.touches += 1
        super().touch(run_id, at)


class _MultiObserveScript(FakeScriptAdapter):
    """前 running_times 次观察报运行中，之后走 fake 的正常退出。"""

    def __init__(self, running_times: int) -> None:
        super().__init__()
        self._running_times = running_times
        self.observes = 0

    def observe(self, handle: ScriptHandle, ctx: RunContext) -> ScriptObservation:
        self.observes += 1
        if self.observes <= self._running_times:
            return ScriptObservation(state=ScriptState.RUNNING, since=ctx.clock.utc_now())
        return super().observe(handle, ctx)


def insert_template(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT INTO job_templates (id, name, plugin_id, environment_id, config, "
        "config_schema_version, verification_policy, recovery_policy, enabled, "
        "created_at, updated_at) VALUES (?, '日常', 'fake', ?, ?, '1', ?, '{}', 1, ?, ?)",
        (
            TEMPLATE_ID,
            ENV_ID,
            '{"scenario": "instant"}',
            '{"id": "fake-policy", "verifier_plugin_id": "fake", '
            '"required_evidence": ["log"], "params": {}}',
            T0.isoformat(),
            T0.isoformat(),
        ),
    )


@pytest.fixture
def env(
    tmp_path: Path,
) -> tuple[sqlite3.Connection, VirtualClock, JobRunService, str]:
    connection = open_database(tmp_path / "state.db")
    migrate(connection)
    insert_template(connection)
    clock = VirtualClock(T0)
    runs = JobRunService(connection, clock)
    record, _ = runs.create_scheduled(
        NewRun(
            template_id=TEMPLATE_ID,
            schedule_id=None,
            scheduled_at=T0,
            created_at=T0,
            idempotency_key="progress",
            priority=0,
            deadline_at=None,
        )
    )
    runs.enqueue(record.id)
    ResourceRepository(connection).ensure(
        ENV_ID, ResourceSpec(resource_type="environment", name=ENV_ID)
    )
    return connection, clock, runs, record.id


def test_progress_touched_per_phase_and_observation(
    env: tuple[sqlite3.Connection, VirtualClock, JobRunService, str], tmp_path: Path
) -> None:
    """一次含 3 次观察的执行：证据刷新次数 ≥ 阶段数 + 观察次数。"""
    connection, clock, _runs, run_id = env
    progress = _CountingProgress()
    registry = PluginRegistry()
    registry.register(
        PluginCapabilities(
            plugin_id="fake",
            environment=FakeEnvironmentProvider(),
            script=_MultiObserveScript(OBSERVE_TIMES),
            verifier=FakeVerifier(),
        )
    )
    executor = WorkerExecutor(
        connection,
        clock,
        registry,
        ExecutorOptions(
            data_root=tmp_path / "data",
            progress=progress,
            sleep=lambda seconds: clock.advance(timedelta(seconds=seconds)),
        ),
    )

    record = executor.execute(run_id)

    assert record.state is RunState.SUCCEEDED
    assert progress.touches >= PHASE_COUNT + OBSERVE_TIMES
