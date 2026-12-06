"""core_control.terminate_pid 的强杀前身份核对：注入命令与创建时刻，不起真实进程。

升级回滚要结束未就绪的新版本进程，pid 被复用时整树强杀会误伤无关进程；这组用例
验证给了期望启动时刻且对不上时不发 taskkill、对得上与未提供身份时照旧执行。
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta

from core.hostops.core_control import UpgradeInputs, terminate_pid

CREATION = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
PID = 200
TASKKILL = ["taskkill", "/F", "/T", "/PID", str(PID)]


class _RecordingRunner:
    """命令假件：记录命令行，一律成功返回。"""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        self.commands.append(list(command))
        return subprocess.CompletedProcess(command, 0, b"", b"")


def _inputs(runner: _RecordingRunner, creation: datetime | None) -> UpgradeInputs:
    """装配注入项：创建时刻直接给假值，不读真实进程表。"""
    return UpgradeInputs(runner=runner, creation_time=lambda _pid: creation)


def test_terminate_pid_kills_when_expected_identity_matches() -> None:
    """创建时刻与期望启动时刻在容差内：照常结束整棵树。"""
    runner = _RecordingRunner()
    detail = terminate_pid(
        PID,
        inputs=_inputs(runner, CREATION),
        expected_started_at=(CREATION + timedelta(seconds=3)).isoformat(),
    )
    assert runner.commands == [TASKKILL]
    assert str(PID) in detail


def test_terminate_pid_skips_kill_when_expected_identity_mismatches() -> None:
    """pid 已被别的进程复用：不发 taskkill，返回写清跳过原因的人话 detail。"""
    runner = _RecordingRunner()
    detail = terminate_pid(
        PID,
        inputs=_inputs(runner, CREATION),
        expected_started_at=(CREATION + timedelta(hours=1)).isoformat(),
    )
    assert runner.commands == []
    assert "跳过强杀" in detail
    assert str(PID) in detail


def test_terminate_pid_skips_kill_when_creation_time_unavailable() -> None:
    """取不到创建时刻时无法确认身份：按不匹配处置，不抛异常。"""
    runner = _RecordingRunner()
    detail = terminate_pid(
        PID,
        inputs=_inputs(runner, None),
        expected_started_at=CREATION.isoformat(),
    )
    assert runner.commands == []
    assert "跳过强杀" in detail


def test_terminate_pid_without_expected_identity_keeps_killing() -> None:
    """调用方没给期望启动时刻时保持原行为：只按 pid 结束整棵树。"""
    runner = _RecordingRunner()
    detail = terminate_pid(PID, inputs=_inputs(runner, CREATION))
    assert runner.commands == [TASKKILL]
    assert str(PID) in detail
