"""看门狗子进程轮回：判活、停手与互斥量，经真实 CLI 入口在子进程里跑一次检查。

拉起场景（schtasks /run 成功路径）不进集成：真宿主上任务存在时会真拉起核心，
CI 上又不可控，该路径由单元测试的假 runner 覆盖。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from core.hostops.heartbeat import write_heartbeat
from tests.hostops_support import LineReader, kill_process, no_window_flags, unique_mutex_name
from tests.integration.serve_shell_support import REPO_ROOT, WAIT_SECONDS

DEAD_PID = 4_000_000


def child_env() -> dict[str, str]:
    return {**os.environ, "PYTHONUTF8": "1"}


def watchdog_check_script(mutex_name: str) -> str:
    """子进程的启动脚本：把取锁入口换成测试名，其余走真实 CLI 入口。"""
    return (
        "import sys\n"
        "from core.hostops import watchdog, watchdog_process\n"
        f"test_mutex = {mutex_name!r}\n"
        "test_acquire = watchdog_process._acquire_watchdog_mutex\n"
        "watchdog._acquire_watchdog_mutex = lambda _name: test_acquire(test_mutex)\n"
        "from core.__main__ import main\n"
        "raise SystemExit(main(['watchdog', 'check', '--data-root', sys.argv[1]]))\n"
    )


def run_watchdog(data_root: Path, mutex_name: str) -> subprocess.CompletedProcess[str]:
    """在独立控制台的子进程里跑一次真实检查；互斥量名由测试注入，不碰生产名。"""
    return subprocess.run(
        [sys.executable, "-c", watchdog_check_script(mutex_name), str(data_root)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=WAIT_SECONDS,
        env=child_env(),
        creationflags=no_window_flags(),
    )


@dataclass(frozen=True, slots=True)
class CoreStateFiles:
    """write_files 落的三份状态文件内容：心跳读数、锁持有者与失败记录。"""

    heartbeat_pid: int
    heartbeat_age: float
    lock_pid: int | None
    failures: list[str]


def write_files(run_dir: Path, state: CoreStateFiles) -> None:
    """落齐心跳、锁与看门狗状态；mtime 与失败时刻都锚定真实墙钟。"""
    run_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    stamp = time.time() - state.heartbeat_age
    write_heartbeat(
        run_dir / "core.heartbeat",
        {
            "pid": state.heartbeat_pid,
            "started_at": now.isoformat(),
            "version": "0.1.0",
            "last_tick": now.isoformat(),
            "active_run": None,
        },
    )
    os.utime(run_dir / "core.heartbeat", (stamp, stamp))
    if state.lock_pid is not None:
        (run_dir / "core.lock").write_text(
            json.dumps(
                {
                    "pid": state.lock_pid,
                    "started_at": now.isoformat(),
                    "exe_path": "x",
                    "boot_id": "",
                }
            ),
            encoding="utf-8",
        )
    (run_dir / "watchdog.state.json").write_text(
        json.dumps(
            {"pending_start": None, "failures": state.failures, "gave_up_pending_report": False}
        ),
        encoding="utf-8",
    )


def last_log_entry(data_root: Path) -> dict[str, object]:
    lines = (data_root / "logs" / "watchdog.jsonl").read_text(encoding="utf-8").splitlines()
    return dict(json.loads(lines[-1]))


def test_alive_heartbeat_exits_zero_without_action(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    write_files(
        data_root / "run",
        CoreStateFiles(
            heartbeat_pid=os.getpid(), heartbeat_age=5, lock_pid=os.getpid(), failures=[]
        ),
    )
    result = run_watchdog(data_root, unique_mutex_name("watchdog-roundtrip"))
    assert result.returncode == 0
    entry = last_log_entry(data_root)
    assert entry["action"] == "none"
    assert entry["core_pid"] == os.getpid()


def test_three_window_failures_lead_to_give_up_without_external_start(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    now = datetime.now(UTC)
    failures = [(now - timedelta(minutes=m)).isoformat() for m in (3, 2, 1)]
    # 状态文件按旧版三键 schema 写入：新版看门狗仍须照常停手（向后兼容）
    write_files(
        data_root / "run",
        CoreStateFiles(
            heartbeat_pid=DEAD_PID, heartbeat_age=5, lock_pid=DEAD_PID, failures=failures
        ),
    )
    result = run_watchdog(data_root, unique_mutex_name("watchdog-roundtrip"))
    assert result.returncode == 0
    # 停手路径零外部调用：不会真的执行 schtasks /run
    assert last_log_entry(data_root)["action"] == "gave_up"
    state = json.loads((data_root / "run" / "watchdog.state.json").read_text(encoding="utf-8"))
    assert state["gave_up_pending_report"] is True
    report = state["gave_up_report"]
    assert report["failed_count"] == 3
    assert report["last_failure_at"] == datetime.fromisoformat(failures[-1]).isoformat(
        timespec="seconds"
    )
    assert report["heartbeat"] is not None
    assert report["heartbeat"]["pid"] == DEAD_PID
    assert report["log_tail"] == []


def test_second_watchdog_instance_exits_zero_without_checking(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    mutex_name = unique_mutex_name("watchdog-holder")
    holder_code = (
        "import time\n"
        "from core.hostops import instance\n"
        f"handle = instance.acquire_named_mutex({mutex_name!r})\n"
        "assert handle is not None\n"
        "print('held', flush=True)\n"
        "time.sleep(60)\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_code],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        text=True,
        env=child_env(),
        creationflags=no_window_flags(),
    )
    try:
        assert holder.stdout is not None
        held = LineReader(holder.stdout).readline(timeout=WAIT_SECONDS)
        assert held.strip() == "held"
        result = run_watchdog(data_root, mutex_name)
        assert result.returncode == 0
        # 第二个实例没有做检查，连日志目录都不该出现
        assert not (data_root / "logs").exists()
    finally:
        kill_process(holder)
