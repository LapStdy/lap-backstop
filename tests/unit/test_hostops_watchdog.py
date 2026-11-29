"""看门狗：判死三条件、误报豁免、跨次验收与停手、记录与状态文件。"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import cast

import pytest

from core.clock import VirtualClock
from core.hostops import watchdog
from tests.fixtures.subprocess_fakes import fake_runner
from tests.hostops_support import unique_mutex_name

BASE = datetime(2026, 10, 25, 8, 0, tzinfo=UTC)
POLICY = watchdog.CheckPolicy(
    stale_seconds=300.0,
    acceptance_seconds=120.0,
    give_up_window=timedelta(minutes=30),
    give_up_max_failures=3,
)


def write_heartbeat(run_dir: Path, *, pid: int, age_seconds: float) -> None:
    """写心跳并用定值 mtime 固定陈旧度；mtime 基准是注入时钟的起点，不读系统时间。"""
    path = run_dir / watchdog.HEARTBEAT_FILENAME
    payload = {
        "pid": pid,
        "started_at": (BASE - timedelta(hours=1)).isoformat(),
        "version": "0.1.0",
        "last_tick": BASE.isoformat(),
        "active_run": None,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    stamp = BASE.timestamp() - age_seconds
    os.utime(path, (stamp, stamp))


def write_lock(run_dir: Path, *, pid: int, started_at: str) -> None:
    path = run_dir / watchdog.LOCK_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"pid": pid, "started_at": started_at, "exe_path": "x", "boot_id": ""}),
        encoding="utf-8",
    )


def last_log_entry(data_root: Path) -> dict[str, object]:
    lines = (data_root / "logs" / watchdog.LOG_FILENAME).read_text(encoding="utf-8").splitlines()
    return dict(json.loads(lines[-1]))


def state_of(data_root: Path) -> watchdog.WatchdogState:
    return watchdog.read_state(data_root / "run" / watchdog.STATE_FILENAME)


def check(
    data_root: Path,
    *,
    now: datetime,
    pid_alive: bool,
    returncode: int = 0,
) -> list[list[str]]:
    runner, calls = fake_runner(returncode)
    code = watchdog.run_check(
        data_root,
        inputs=watchdog.CheckInputs(
            now=now,
            policy=POLICY,
            runner=runner,
            pid_alive=lambda _pid: pid_alive,
            mutex_name=unique_mutex_name("watchdog-check"),
        ),
    )
    assert code == 0
    return calls


def test_alive_heartbeat_takes_no_action(tmp_path: Path) -> None:
    write_heartbeat(tmp_path / "run", pid=101, age_seconds=10)
    calls = check(tmp_path, now=BASE, pid_alive=True)
    assert calls == []
    assert state_of(tmp_path)["pending_start"] is None
    assert last_log_entry(tmp_path)["action"] == watchdog.ACTION_NONE


def test_dead_by_missing_heartbeat_requests_start(tmp_path: Path) -> None:
    calls = check(tmp_path, now=BASE, pid_alive=True)
    assert calls == [["schtasks", "/run", "/tn", watchdog.CORE_TASK_NAME]]
    assert last_log_entry(tmp_path)["action"] == watchdog.ACTION_START_REQUESTED
    assert state_of(tmp_path)["pending_start"] == BASE.isoformat()


def test_dead_by_stale_mtime_requests_start(tmp_path: Path) -> None:
    write_heartbeat(tmp_path / "run", pid=101, age_seconds=301)
    calls = check(tmp_path, now=BASE, pid_alive=True)
    assert len(calls) == 1
    assert last_log_entry(tmp_path)["action"] == watchdog.ACTION_START_REQUESTED


def test_dead_by_dead_pid_requests_start(tmp_path: Path) -> None:
    write_heartbeat(tmp_path / "run", pid=101, age_seconds=10)
    calls = check(tmp_path, now=BASE, pid_alive=False)
    assert len(calls) == 1
    assert last_log_entry(tmp_path)["action"] == watchdog.ACTION_START_REQUESTED


def test_start_request_failure_leaves_no_pending(tmp_path: Path) -> None:
    check(tmp_path, now=BASE, pid_alive=False, returncode=1)
    assert state_of(tmp_path)["pending_start"] is None
    assert last_log_entry(tmp_path)["action"] == watchdog.ACTION_NONE


def test_start_request_timeout_treated_as_no_action(tmp_path: Path) -> None:
    def slow(_command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(cmd=_command, timeout=2.0)

    code = watchdog.run_check(
        tmp_path,
        inputs=watchdog.CheckInputs(
            now=BASE,
            policy=POLICY,
            runner=slow,
            pid_alive=lambda _pid: True,
            mutex_name=unique_mutex_name("watchdog-check"),
        ),
    )
    assert code == 0
    assert state_of(tmp_path)["pending_start"] is None
    assert last_log_entry(tmp_path)["action"] == watchdog.ACTION_NONE


def test_lock_exemption_cancels_false_positive(tmp_path: Path) -> None:
    # mtime 超限误判死亡，但锁描述的进程仍活着：豁免，不拉起也不计失败
    run_dir = tmp_path / "run"
    write_heartbeat(run_dir, pid=101, age_seconds=400)
    write_lock(run_dir, pid=101, started_at=(BASE - timedelta(hours=1)).isoformat())
    calls = check(tmp_path, now=BASE, pid_alive=True)
    assert calls == []
    assert state_of(tmp_path)["failures"] == []
    assert last_log_entry(tmp_path)["action"] == watchdog.ACTION_NONE


def test_lock_pid_reuse_breaks_exemption(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # pid 活着但创建时间对不上 started_at：pid 已被复用，豁免不成立
    monkeypatch.setattr(watchdog, "_process_creation_time", lambda _pid: BASE + timedelta(hours=2))
    run_dir = tmp_path / "run"
    write_heartbeat(run_dir, pid=101, age_seconds=400)
    write_lock(run_dir, pid=101, started_at=(BASE - timedelta(hours=1)).isoformat())
    calls = check(tmp_path, now=BASE, pid_alive=True)
    assert len(calls) == 1


def check_with_deadman(
    data_root: Path,
    *,
    now: datetime,
    pid_alive: bool,
    returncode: int = 0,
) -> list[watchdog.CheckReport]:
    """跑一次检查并收集 dead-man 挂载点收到的报告快照。"""
    reports: list[watchdog.CheckReport] = []
    runner, _ = fake_runner(returncode)
    code = watchdog.run_check(
        data_root,
        inputs=watchdog.CheckInputs(
            now=now,
            policy=POLICY,
            runner=runner,
            pid_alive=lambda _pid: pid_alive,
            mutex_name=unique_mutex_name("watchdog-check"),
            deadman=reports.append,
        ),
    )
    assert code == 0
    return reports


def test_deadman_receives_pass_report_on_healthy_round(tmp_path: Path) -> None:
    write_heartbeat(tmp_path / "run", pid=101, age_seconds=10)
    [report] = check_with_deadman(tmp_path, now=BASE, pid_alive=True)
    assert report.passed is True
    assert report.action == watchdog.ACTION_NONE
    assert report.heartbeat_age_s == pytest.approx(10.0)
    assert report.core_pid == 101


def test_deadman_receives_fail_report_on_dead_round(tmp_path: Path) -> None:
    # 心跳缺失判死：按未通过处理，动作是请求拉起
    [report] = check_with_deadman(tmp_path, now=BASE, pid_alive=True)
    assert report.passed is False
    assert report.action == watchdog.ACTION_START_REQUESTED
    assert report.heartbeat_age_s is None
    assert report.core_pid is None


def test_deadman_receives_pass_on_lock_exemption(tmp_path: Path) -> None:
    # 误报豁免说明核心确认存活：dead-man 按通过处理，发心跳、不发 fail
    run_dir = tmp_path / "run"
    write_heartbeat(run_dir, pid=101, age_seconds=400)
    write_lock(run_dir, pid=101, started_at=(BASE - timedelta(hours=1)).isoformat())
    [report] = check_with_deadman(tmp_path, now=BASE, pid_alive=True)
    assert report.passed is True
    assert report.action == watchdog.ACTION_NONE


def test_acceptance_failures_accumulate_then_give_up(tmp_path: Path) -> None:
    # 拉起后从未出现新心跳：每轮验收失败一次，窗口内第 3 次停手并留待上报标记
    run_dir = tmp_path / "run"
    write_heartbeat(run_dir, pid=101, age_seconds=600)
    clock = VirtualClock(BASE)
    for _ in range(4):
        clock.advance(timedelta(seconds=150))
        check(tmp_path, now=clock.utc_now(), pid_alive=False)
    state = state_of(tmp_path)
    assert state["gave_up_pending_report"] is True
    assert len(state["failures"]) == 3
    assert last_log_entry(tmp_path)["action"] == watchdog.ACTION_GAVE_UP
    payload = watchdog.take_gave_up_event_payload(run_dir / watchdog.STATE_FILENAME)
    assert payload is not None
    detail = payload["detail"]
    assert isinstance(detail, str)
    assert "3 次验收失败" in detail
    # 补报是取走式：第二次没有可报的
    assert watchdog.take_gave_up_event_payload(run_dir / watchdog.STATE_FILENAME) is None


def test_give_up_report_captures_heartbeat_and_log_tail(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    write_heartbeat(run_dir, pid=101, age_seconds=600)
    lines = ["" if i % 2 == 0 else f'{{"event": "tick-{i}"}}' for i in range(120)]
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    # 核心日志按二进制追加写、行尾只有 \n（core.logging）；测试同构，不经文本模式翻译
    (logs_dir / "core-2026-10-25.jsonl").write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    watchdog.write_state(
        run_dir / watchdog.STATE_FILENAME,
        {"failures": [(BASE - timedelta(minutes=m)).isoformat() for m in (3, 2, 1)]},
    )
    check(tmp_path, now=BASE, pid_alive=False)
    state = state_of(tmp_path)
    assert state["gave_up_pending_report"] is True
    report = state["gave_up_report"]
    assert report is not None
    assert report["failed_count"] == 3
    assert report["last_failure_at"] == (BASE - timedelta(minutes=1)).isoformat(timespec="seconds")
    assert report["heartbeat"] is not None
    assert report["heartbeat"]["pid"] == 101
    # 只取最后 50 行非空文本，跳过空行
    expected_tail = [f'{{"event": "tick-{i}"}}' for i in range(120) if i % 2 == 1][-50:]
    assert report["log_tail"] == expected_tail


def test_give_up_report_without_heartbeat_or_logs_is_empty_evidence(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True)
    watchdog.write_state(
        run_dir / watchdog.STATE_FILENAME,
        {"failures": [(BASE - timedelta(minutes=m)).isoformat() for m in (3, 2, 1)]},
    )
    check(tmp_path, now=BASE, pid_alive=False)
    report = state_of(tmp_path)["gave_up_report"]
    assert report is not None
    assert report["heartbeat"] is None
    assert report["log_tail"] == []


def test_claim_with_legacy_marker_returns_fallback_payload(tmp_path: Path) -> None:
    state_path = tmp_path / "run" / watchdog.STATE_FILENAME
    # 旧版状态文件：只有布尔标记，没有可解析报告
    watchdog.write_state(
        state_path,
        {
            "pending_start": None,
            "failures": [(BASE - timedelta(minutes=m)).isoformat() for m in (5, 3, 1)],
            "gave_up_pending_report": True,
        },
    )
    payload = watchdog.take_gave_up_event_payload(state_path)
    assert payload is not None
    detail = payload["detail"]
    assert isinstance(detail, str)
    assert "3 次验收失败" in detail
    assert payload["failed_count"] == 3
    assert payload["last_failure_at"] == (BASE - timedelta(minutes=1)).isoformat(timespec="seconds")
    assert payload["heartbeat"] is None
    assert payload["log_tail"] == []
    state = watchdog.read_state(state_path)
    assert state["gave_up_pending_report"] is False
    assert state["gave_up_report"] is None
    # 取走即清：二次调用返回 None
    assert watchdog.take_gave_up_event_payload(state_path) is None


def test_claim_preserves_deadman_marker(tmp_path: Path) -> None:
    """停手补报取走式改写状态文件，不得丢掉 dead-man 的去重标记。"""
    state_path = tmp_path / "run" / watchdog.STATE_FILENAME
    watchdog.write_state(
        state_path, {"gave_up_pending_report": True, "deadman_fail_notified": True}
    )
    watchdog.take_gave_up_event_payload(state_path)
    state = watchdog.read_state(state_path)
    assert state["gave_up_pending_report"] is False
    assert state["deadman_fail_notified"] is True


def test_claim_takes_stored_report_and_clears_marker(tmp_path: Path) -> None:
    state_path = tmp_path / "run" / watchdog.STATE_FILENAME
    watchdog.write_state(
        state_path,
        {
            "pending_start": None,
            "failures": [],
            "gave_up_pending_report": True,
            "gave_up_report": {
                "failed_count": 3,
                "last_failure_at": "2026-10-25T07:59:00+00:00",
                "heartbeat": {"pid": 101},
                "log_tail": ["a"],
            },
        },
    )
    payload = watchdog.take_gave_up_event_payload(state_path)
    assert payload == {
        "detail": "看门狗已停止拉起：窗口内 3 次验收失败，最近一次 2026-10-25T07:59:00+00:00",
        "failed_count": 3,
        "last_failure_at": "2026-10-25T07:59:00+00:00",
        "heartbeat": {"pid": 101},
        "log_tail": ["a"],
    }
    assert watchdog.take_gave_up_event_payload(state_path) is None


def test_log_tail_picks_latest_core_log_by_day_and_rotation(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    (logs_dir / "core-2026-10-24.jsonl").write_bytes(b"old-1\nold-2\n")
    (logs_dir / "core-2026-10-25.jsonl").write_bytes(b"base-1\nbase-2\n")
    (logs_dir / "core-2026-10-25.2.jsonl").write_bytes(b"rotated\n")
    (logs_dir / "watchdog.jsonl").write_bytes(b"noise\n")
    (logs_dir / "core-2026-10-25.jsonl.gz").write_bytes(b"compressed\n")
    assert watchdog._core_log_tail(logs_dir) == ["rotated"]


def test_log_tail_without_logs_dir_returns_empty(tmp_path: Path) -> None:
    assert watchdog._core_log_tail(tmp_path / "logs") == []


def test_log_tail_caps_total_chars_and_keeps_newest(tmp_path: Path) -> None:
    """行数在上限内但总字符超限时砍掉更旧的行，最新一行必留。"""
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    lines = [f"line-{index:03d}-" + "x" * 400 for index in range(50)]
    (logs_dir / "core-2026-10-25.jsonl").write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    tail = watchdog._core_log_tail(logs_dir)
    assert sum(len(line) for line in tail) <= watchdog._LOG_TAIL_MAX_CHARS
    assert tail[-1] == lines[-1]
    assert len(tail) < 50


def test_log_tail_truncates_newest_line_over_cap(tmp_path: Path) -> None:
    """最新一行自身超上限时只留它的前段，总字符仍不越界。"""
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    (logs_dir / "core-2026-10-25.jsonl").write_text("y" * 20_000 + "\n", encoding="utf-8")
    assert watchdog._core_log_tail(logs_dir) == ["y" * watchdog._LOG_TAIL_MAX_CHARS]


def test_latest_core_log_tie_picks_base_name(tmp_path: Path) -> None:
    """基名与 .1 并列时按文件名定序，挑选不依赖 iterdir 顺序。"""
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    (logs_dir / "core-2026-10-25.1.jsonl").write_text("rotated\n", encoding="utf-8")
    (logs_dir / "core-2026-10-25.jsonl").write_text("live\n", encoding="utf-8")
    latest = watchdog._latest_core_log(logs_dir)
    assert latest is not None
    assert latest.name == "core-2026-10-25.jsonl"


def test_failures_outside_window_are_dropped_and_watchdog_resumes(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    stale = [(BASE - timedelta(minutes=31)).isoformat()] * 3
    watchdog.write_state(run_dir / watchdog.STATE_FILENAME, {"failures": stale})
    write_heartbeat(run_dir, pid=101, age_seconds=400)
    calls = check(tmp_path, now=BASE, pid_alive=False)
    assert len(calls) == 1
    assert last_log_entry(tmp_path)["action"] == watchdog.ACTION_START_REQUESTED
    assert state_of(tmp_path)["pending_start"] == BASE.isoformat()


def test_corrupt_state_is_treated_as_fresh(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True)
    (run_dir / watchdog.STATE_FILENAME).write_text("not json", encoding="utf-8")
    check(tmp_path, now=BASE, pid_alive=False)
    assert state_of(tmp_path)["pending_start"] == BASE.isoformat()


def test_log_line_has_documented_fields(tmp_path: Path) -> None:
    write_heartbeat(tmp_path / "run", pid=77, age_seconds=10)
    check(tmp_path, now=BASE, pid_alive=True)
    entry = last_log_entry(tmp_path)
    assert set(entry) == {"at", "heartbeat_age_s", "core_pid", "action"}
    assert entry["core_pid"] == 77
    assert entry["at"] == BASE.isoformat()


def test_append_log_writes_documented_fields_byte_for_byte(tmp_path: Path) -> None:
    """age 与 pid 有无共四种固定输入：写盘行与字段顺序逐字节符合
    docs/07-行为-宿主与运维.md 记录一节。"""
    path = tmp_path / "logs" / watchdog.LOG_FILENAME
    cases = [
        (10.0, 101, watchdog.ACTION_NONE),
        (10.0, None, watchdog.ACTION_START_REQUESTED),
        (None, 101, watchdog.ACTION_GAVE_UP),
        (None, None, watchdog.ACTION_NONE),
    ]
    for age, pid, action in cases:
        watchdog._append_log(
            path, watchdog.CheckLogLine(at=BASE, heartbeat_age_s=age, core_pid=pid, action=action)
        )
    assert path.read_text(encoding="utf-8").splitlines() == [
        '{"at": "2026-10-25T08:00:00+00:00", "heartbeat_age_s": 10.0,'
        ' "core_pid": 101, "action": "none"}',
        '{"at": "2026-10-25T08:00:00+00:00", "heartbeat_age_s": 10.0,'
        ' "core_pid": null, "action": "start_requested"}',
        '{"at": "2026-10-25T08:00:00+00:00", "heartbeat_age_s": null,'
        ' "core_pid": 101, "action": "gave_up"}',
        '{"at": "2026-10-25T08:00:00+00:00", "heartbeat_age_s": null,'
        ' "core_pid": null, "action": "none"}',
    ]


def test_pid_alive_helper_uses_real_processes() -> None:
    assert watchdog.is_pid_alive(os.getpid()) is True
    assert watchdog.is_pid_alive(4_000_000) is False


def test_watchdog_mutex_second_acquire_returns_none() -> None:
    name = unique_mutex_name("watchdog-mutex")
    handle = watchdog._acquire_watchdog_mutex(name)
    assert handle is not None
    try:
        assert watchdog._acquire_watchdog_mutex(name) is None
    finally:
        watchdog._kernel32.CloseHandle(handle)


def test_gave_up_payload_entry_point_is_take_gave_up_event_payload() -> None:
    """模块属性与公开面都只认 take_gave_up_event_payload。"""
    assert not hasattr(watchdog, "claim_gave_up_report")
    assert "take_gave_up_event_payload" in watchdog.__all__


def test_claim_falls_back_when_report_field_type_is_wrong(tmp_path: Path) -> None:
    """报告里 failed_count 类型不符 → 按不可解析处理，claim 走兜底载荷。"""
    state_path = tmp_path / "run" / watchdog.STATE_FILENAME
    watchdog.write_state(
        state_path,
        {
            "pending_start": None,
            "failures": ["2026-10-25T07:50:00+00:00"],
            "gave_up_pending_report": True,
            "gave_up_report": cast(watchdog.GaveUpReport, {"failed_count": "3", "log_tail": []}),
        },
    )
    payload = watchdog.take_gave_up_event_payload(state_path)
    assert payload is not None
    assert payload["failed_count"] == 1
    assert payload["last_failure_at"] == "2026-10-25T07:50:00+00:00"
    assert payload["heartbeat"] is None
    assert payload["log_tail"] == []


def test_heartbeat_corrupt_json_is_read_as_none(tmp_path: Path) -> None:
    """心跳文件内容损坏 → 读成 None，不抛异常。"""
    heartbeat = tmp_path / "run" / watchdog.HEARTBEAT_FILENAME
    heartbeat.parent.mkdir(parents=True, exist_ok=True)
    heartbeat.write_text("{not json", encoding="utf-8")
    assert watchdog._read_json_object(heartbeat) is None


def test_core_log_tail_unreadable_latest_returns_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """最新核心日志存在但读不到 → 日志尾部为空数组。"""
    monkeypatch.setattr(watchdog, "_latest_core_log", lambda _logs_dir: tmp_path / "gone.jsonl")
    assert watchdog._core_log_tail(tmp_path / "logs") == []


def test_iso_seconds_normalizes_non_utc_and_microseconds() -> None:
    """非 UTC 时区与微秒都归一为 UTC 秒级；None 原样通过。"""
    moment = datetime(2026, 10, 25, 16, 0, 0, 250000, tzinfo=timezone(timedelta(hours=8)))
    assert watchdog._iso_seconds(moment) == "2026-10-25T08:00:00+00:00"
    assert watchdog._iso_seconds(None) is None
