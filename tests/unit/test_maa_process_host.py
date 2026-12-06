"""WindowsProcessHost 强杀前的目标身份核对：不启动真实进程、不发真实 taskkill。

pid 会被系统复用，整树强杀一旦打到复用了同一 pid 的无关进程就无法撤销；这组用例
用假的创建时刻与假的命令执行，验证身份对不上时不动手、对得上与未提供身份时照旧收尾。
"""

from __future__ import annotations

import logging
import subprocess
from datetime import UTC, datetime, timedelta

from plugins.maa import process_host
from plugins.maa.process_host import WindowsProcessHost

CREATION = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
PID = 4321
TASKKILL = ["taskkill", "/PID", str(PID), "/T", "/F"]


def _record_taskkill(monkeypatch) -> list[list[str]]:
    """替换子进程调用：只记录命令行，返回成功。"""
    commands: list[list[str]] = []

    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        commands.append(list(command))
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(process_host.subprocess, "run", fake_run)
    return commands


def _creation_time(monkeypatch, creation: datetime | None) -> None:
    """注入内核创建时刻读取：单元测试不碰真实进程表。"""
    monkeypatch.setattr(process_host, "_process_creation_time", lambda _pid: creation)


def test_terminate_kills_when_creation_time_matches_expected(monkeypatch) -> None:
    """创建时刻与句柄记录的启动时刻在容差内：照常结束整棵树。"""
    commands = _record_taskkill(monkeypatch)
    _creation_time(monkeypatch, CREATION)
    WindowsProcessHost().terminate(
        PID, expected_started_at=(CREATION + timedelta(seconds=2)).isoformat()
    )
    assert commands == [TASKKILL]


def test_terminate_skips_kill_when_creation_time_mismatches(monkeypatch, caplog) -> None:
    """pid 已被别的进程复用：一条 taskkill 都不发，只记 warning。"""
    commands = _record_taskkill(monkeypatch)
    _creation_time(monkeypatch, CREATION)
    with caplog.at_level(logging.WARNING, logger="plugins.maa.process_host"):
        WindowsProcessHost().terminate(
            PID, expected_started_at=(CREATION + timedelta(hours=1)).isoformat()
        )
    assert commands == []
    assert any("跳过强杀" in record.getMessage() for record in caplog.records)


def test_terminate_skips_kill_beyond_creation_tolerance(monkeypatch) -> None:
    """超出秒级容差即判不同进程：两套时钟来源的偏差不会大到这个量级。"""
    commands = _record_taskkill(monkeypatch)
    _creation_time(monkeypatch, CREATION)
    WindowsProcessHost().terminate(
        PID, expected_started_at=(CREATION + timedelta(seconds=6)).isoformat()
    )
    assert commands == []


def test_terminate_skips_kill_when_creation_time_unavailable(monkeypatch, caplog) -> None:
    """取不到内核创建时刻时无法确认身份：同样不动手。"""
    commands = _record_taskkill(monkeypatch)
    _creation_time(monkeypatch, None)
    with caplog.at_level(logging.WARNING, logger="plugins.maa.process_host"):
        WindowsProcessHost().terminate(PID, expected_started_at=CREATION.isoformat())
    assert commands == []
    assert any("跳过强杀" in record.getMessage() for record in caplog.records)


def test_terminate_without_expected_identity_keeps_killing(monkeypatch) -> None:
    """调用方拿不到身份时传 None：退回只按 pid 收尾，残留进程仍要收掉。"""
    commands = _record_taskkill(monkeypatch)
    _creation_time(monkeypatch, CREATION)
    WindowsProcessHost().terminate(PID)
    assert commands == [TASKKILL]
