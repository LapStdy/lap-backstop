"""集成：隔离进程组里的推进者被强杀后，运行由续租证据缺失触发有界回收。

子进程只负责「占租 + 推 executing」，不写产品证据——推进者被强杀后本进程
再收不到它的证据；父进程按卡面口径用内核句柄探测存活、只对子进程自己的
进程组执行 taskkill，不向 pytest 进程与宿主 shell 发任何信号。
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from contracts import RunState
from core.clock import VirtualClock
from core.hostops.watchdog_process import is_pid_alive
from core.jobs.run_service import JobRunService
from core.plugins.registry import PluginCapabilities, PluginRegistry
from core.resources.service import LeaseService
from core.supervisor import Supervisor
from plugins.fake.plugin import FakeEnvironmentProvider, FakeScriptAdapter, FakeVerifier
from storage import migrate, open_database
from storage.repositories.job_runs import NewRun
from storage.repositories.resources import ResourceRepository, ResourceSpec

TTL_SECONDS = 600  # [leases].default_ttl_seconds
_POLL_INTERVAL = 0.05
_WAIT_TIMEOUT = 10.0

# 子进程推进到 executing 后原地等待：父进程轮询到库内状态即执行强杀。
_CHILD_SOURCE = """
import sys
import time
from pathlib import Path

from contracts import RunState
from core.clock import SystemClock
from core.jobs.run_service import JobRunService
from core.resources.service import LeaseService
from storage import open_database

db_path, run_id, env_id = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
connection = open_database(db_path)
clock = SystemClock()
runs = JobRunService(connection, clock)
runs.transition(run_id, RunState.PREPARING)
LeaseService(connection, clock).acquire(run_id, (env_id,))
runs.transition(run_id, RunState.EXECUTING)
while True:
    time.sleep(0.2)
"""


def make_registry() -> PluginRegistry:
    registry = PluginRegistry()
    registry.register(
        PluginCapabilities(
            plugin_id="fake",
            environment=FakeEnvironmentProvider(),
            script=FakeScriptAdapter(),
            verifier=FakeVerifier(),
        )
    )
    return registry


def wait_until(condition: Callable[[], bool]) -> None:
    """按真实时间轮询异步子进程的落库与进程退出；断言的正确性不靠等待时长。"""
    deadline = time.monotonic() + _WAIT_TIMEOUT
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(_POLL_INTERVAL)
    assert condition(), "条件在时限内没有成立"


def _seed_database(tmp_path: Path, t0: datetime) -> tuple[sqlite3.Connection, str]:
    """建库、模板、资源与一个 queued 运行：虚拟时钟锚在真实当前时刻。"""
    db_path = tmp_path / "state.db"
    connection = open_database(db_path)
    migrate(connection)
    connection.execute(
        "INSERT INTO job_templates (id, name, plugin_id, environment_id, config, "
        "config_schema_version, verification_policy, recovery_policy, enabled, "
        "created_at, updated_at) VALUES (?, '日常', 'fake', ?, ?, '1', ?, '{}', 1, ?, ?)",
        (
            "template-1",
            "env-1",
            '{"scenario": "instant"}',
            '{"id": "fake-policy", "verifier_plugin_id": "fake", '
            '"required_evidence": ["log"], "params": {}}',
            t0.isoformat(),
            t0.isoformat(),
        ),
    )
    connection.commit()
    ResourceRepository(connection).ensure(
        "env-1", ResourceSpec(resource_type="environment", name="env-1")
    )
    return connection, str(db_path)


def _spawn_child(tmp_path: Path, db_path: str, run_id: str) -> subprocess.Popen[bytes]:
    """以独立进程组启动推进者子进程：只占租、推 executing，不写产品证据。"""
    child_path = tmp_path / "kill_child.py"
    child_path.write_text(_CHILD_SOURCE, encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]))
    return subprocess.Popen(
        [sys.executable, str(child_path), db_path, run_id, "env-1"],
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def kill_process_tree(pid: int) -> None:
    """只对该 pid 的进程组执行 taskkill，并等内核句柄确认死亡。"""
    killed = subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        creationflags=subprocess.CREATE_NO_WINDOW,
        capture_output=True,
        check=False,
    )
    assert killed.returncode == 0, f"taskkill 失败：{killed.stderr!r}"
    wait_until(lambda: not is_pid_alive(pid))


def _create_queued_run(connection: sqlite3.Connection, clock: VirtualClock) -> str:
    """在种子库上建一个 queued 运行，交给子进程去占租推进。"""
    runs = JobRunService(connection, clock)
    record, _ = runs.create_scheduled(
        NewRun(
            template_id="template-1",
            schedule_id=None,
            scheduled_at=clock.utc_now(),
            created_at=clock.utc_now(),
            idempotency_key="killed",
            priority=0,
            deadline_at=None,
        )
    )
    runs.enqueue(record.id)
    return record.id


def _tick_until_reclaim(
    supervisor: Supervisor,
    clock: VirtualClock,
    runs: JobRunService,
    run_id: str,
) -> None:
    """逐分钟 tick 到租约被判失联回收；2×TTL 是回收必须发生的上限预算。

    recovering 只是回收当轮的瞬态：retry_at 只比回收晚一个 recover_delay，
    继续 tick 会让重试派发的执行线程把运行推过 executing 直到 succeeded，
    最后读到哪个状态取决于 tick 线程与执行线程的真实时间赛跑（整包并发下
    执行线程先跑完）。在回收当轮停下，断言只读虚拟时间决定的状态。
    """
    budget = int(2 * TTL_SECONDS / 60)
    for _ in range(budget):
        clock.advance(timedelta(seconds=60))
        supervisor.tick()
        if runs.get(run_id).state is RunState.RECOVERING:
            return
    state = runs.get(run_id).state
    assert state is RunState.RECOVERING, (
        f"{budget} 轮 tick 内没有进入 recovering，实到 {state.value}"
    )


def _assert_reclaimed(
    connection: sqlite3.Connection,
    clock: VirtualClock,
    runs: JobRunService,
    run_id: str,
) -> None:
    """回收结果断言：recovering、预算内错误码、租约释放与两类过期事件。"""
    reclaimed = runs.get(run_id)
    assert reclaimed.state is RunState.RECOVERING
    assert reclaimed.error_code == "E_RESOURCE_LEASE_LOST"
    assert LeaseService(connection, clock).active_for_run(run_id) == ()
    released = [
        event
        for event in runs.events(run_id)
        if event.type == "resource.released" and event.payload.get("reason") == "expired"
    ]
    assert len(released) == 1
    core_events = connection.execute(
        "SELECT payload FROM events_global WHERE type = 'core.event'"
    ).fetchall()
    assert any("core.lease_expired" in str(row["payload"]) for row in core_events)


def test_forced_kill_of_isolated_executor_group_ends_in_reclaim(tmp_path: Path) -> None:
    """推进者被强杀：租约到期被判失联，运行在 2×TTL 预算内进 recovering 并有过期事件。"""
    # 虚拟时钟锚在真实当前时刻：子进程按真实墙钟占租，到期回收才能对得上。
    t0 = datetime.now(UTC).replace(microsecond=0)
    connection, db_path = _seed_database(tmp_path, t0)
    clock = VirtualClock(t0)
    run_id = _create_queued_run(connection, clock)

    child = _spawn_child(tmp_path, db_path, run_id)
    try:
        runs = JobRunService(connection, clock)
        wait_until(lambda: runs.get(run_id).state is RunState.EXECUTING)
        assert is_pid_alive(child.pid), "子进程在推进完成后提前退出"
        kill_process_tree(child.pid)

        supervisor = Supervisor(
            connection,
            clock,
            make_registry(),
            data_root=tmp_path,
            disk_free=lambda: 100 * 1024**3,
        )
        # 推进者已死而 tick 照跑：续租判据判失联，回收必须在 2×TTL 预算内发生。
        _tick_until_reclaim(supervisor, clock, runs, run_id)

        _assert_reclaimed(connection, clock, runs, run_id)
    finally:
        if is_pid_alive(child.pid):
            subprocess.run(
                ["taskkill", "/PID", str(child.pid), "/T", "/F"],
                creationflags=subprocess.CREATE_NO_WINDOW,
                capture_output=True,
                check=False,
            )
        child.wait(timeout=_WAIT_TIMEOUT)
        connection.close()
