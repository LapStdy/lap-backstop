"""MaaVerifier 的 screen 档画面证据与 dual 档合成（docs/plugins/maa.md 验证节）。

帧源全部用假件：判定输入按冻结样本 manifest 把裁片重建为 1280×720 满帧；判定器
缺依赖与模板缺失经 monkeypatch 收口，不真装缺依赖的环境。用例只写文件、不碰进程。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

import cv2
import numpy as np
import pytest

from contracts import CheckStatus, RunContext, Verdict, VerdictStatus
from plugins.maa.capabilities.verifier import DEFAULT_POLICY_ID, EVIDENCE_LOG_NAME, MaaVerifier
from plugins.maa.capabilities.verify_screen import SCREEN_NOTE_NAME
from plugins.maa.logparse import GUI_LOG_NAME
from plugins.maa.session import SessionMarker, write_marker
from plugins.maa.vision.frames import Frame, FrameOrigin, FrameSource
from tests.maa_vision_support import fixture_frame, load_manifest

NOW = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
COMPLETED_LINES = (
    "2026-11-08 03:05:00.000 INF 开始任务: 开始唤醒",
    "2026-11-08 03:05:10.000 INF 完成任务: 开始唤醒",
    "2026-11-08 03:06:00.000 INF 任务已全部完成！",
)


class _Clock:
    """虚拟时钟：时间恒定，测试不读系统时间。"""

    def monotonic(self) -> float:
        return 0.0

    def utc_now(self) -> datetime:
        return NOW


class _CancelFlag:
    """取消令牌假件：永不取消。"""

    def is_cancelled(self) -> bool:
        return False


class _Logger:
    """结构化日志假件：全部丢弃。"""

    def debug(self, fields: Mapping[str, Any]) -> None:
        return None

    def info(self, fields: Mapping[str, Any]) -> None:
        return None

    def warn(self, fields: Mapping[str, Any]) -> None:
        return None

    def error(self, fields: Mapping[str, Any]) -> None:
        return None


class _FakeFrames:
    """按序列返回预置帧的假帧源；耗尽后返回 None 并记录截帧次数。"""

    def __init__(self, frames: Sequence[Frame | None]) -> None:
        self._frames = list(frames)
        self.captures = 0

    def capture(self) -> Frame | None:
        self.captures += 1
        return self._frames.pop(0) if self._frames else None


class _RaisingFrames:
    """截帧抛异常的假帧源：模拟帧源实现内部的意外异常（如超时事件写入口不可用）。"""

    def capture(self) -> Frame | None:
        raise RuntimeError("截帧实现内部异常")


def _context(maa_dir: Path, *, config_extra: Mapping[str, Any] | None = None) -> RunContext:
    """构造上下文；证据登记回调核对文件确实落在证据目录里。"""
    evidence = maa_dir / "evidence"
    config: dict[str, Any] = {"maa_dir": str(maa_dir)}
    if config_extra is not None:
        config.update(config_extra)

    def record(kind: str, path: Path, summary: str) -> str:
        target = path if path.is_absolute() else evidence / path
        assert target.is_file(), f"证据文件不存在：{target}"
        return f"evidence:{path.name}"

    return RunContext(
        run_id="run-1",
        attempt=1,
        template_id="template-1",
        plugin_id="maa",
        environment_id="env-1",
        config=config,
        work_dir=maa_dir,
        evidence_dir=evidence,
        deadline_at=NOW + timedelta(minutes=5),
        cancel=_CancelFlag(),
        clock=_Clock(),
        secrets={},
        log=_Logger(),
        emit=lambda event, payload: None,
        record_evidence=record,
    )


def _verify(tmp_path: Path, frames: FrameSource, mode: str) -> Verdict:
    """按指定档位跑一次验证：画面侧用注入帧源，脚本侧按 tmp_path 的日志现状。"""
    return MaaVerifier(frames=frames).verify(_context(tmp_path, config_extra={"verify_mode": mode}))


def _frozen_frame(expected: str) -> Frame:
    """按冻结样本 manifest 取第一张期望页面的满帧：expected 是 home 或 other。"""
    entry = next(item for item in load_manifest()["frames"] if item["expected"] == expected)
    return fixture_frame(entry)


def _sized_frame(width: int, height: int) -> Frame:
    """纯黑合成帧：分辨率核对用，内容不参与判定。"""
    image = np.zeros((height, width, 3), np.uint8)
    ok, encoded = cv2.imencode(".png", image)
    assert ok, "合成画布编码 PNG 失败"
    data = encoded.tobytes()
    return Frame(
        image=image,
        width=width,
        height=height,
        captured_at=NOW,
        sha256=hashlib.sha256(data).hexdigest(),
        source=FrameOrigin.ADB,
        png=data,
    )


def _screen_evidence(tmp_path: Path, frame: Frame) -> tuple[Path, Path]:
    """这一帧的验证证据：截图 PNG 与判定 JSON 按帧摘要定位在证据目录。"""
    stem = f"maa-verify-screen-{frame.sha256[:12]}"
    evidence = tmp_path / "evidence"
    return evidence / f"{stem}.png", evidence / f"{stem}.json"


def app_log(maa_dir: Path, lines: tuple[str, ...]) -> None:
    """向 debug/gui.log 追加行；目录不存在时先建。"""
    path = maa_dir / "debug" / GUI_LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        for line in lines:
            stream.write(line + "\n")


def mark_run(maa_dir: Path) -> None:
    """按当前日志大小写会话标记，等价脚本刚启动的时刻。"""
    path = maa_dir / "debug" / GUI_LOG_NAME
    offset = path.stat().st_size if path.exists() else 0
    write_marker(maa_dir, SessionMarker(gui_offset=offset, asst_offset=0))


def test_screen_home_frame_completed(tmp_path: Path) -> None:
    """冻结主界面帧：screen 档判 completed，检查项 ok，截图与判定证据落盘；不读脚本日志。"""
    mark_run(tmp_path)
    app_log(tmp_path, COMPLETED_LINES)
    frame = _frozen_frame("home")
    verdict = _verify(tmp_path, _FakeFrames([frame]), "screen")
    assert verdict.status is VerdictStatus.COMPLETED
    assert verdict.confidence == 0.9
    assert "主界面" in verdict.reason
    assert verdict.policy_id == DEFAULT_POLICY_ID
    assert [check.name for check in verdict.checks] == ["maa-screen"]
    assert verdict.checks[0].status is CheckStatus.OK
    assert verdict.evidence_ids == verdict.checks[0].evidence_ids
    assert len(verdict.evidence_ids) == 2
    png, probe = _screen_evidence(tmp_path, frame)
    assert png.read_bytes() == frame.png
    payload = json.loads(probe.read_text(encoding="utf-8"))
    assert payload["frame_sha256"] == frame.sha256
    assert payload["handover_hit"] is True
    assert not (tmp_path / "evidence" / EVIDENCE_LOG_NAME).exists()


def test_screen_non_home_frame_unknown(tmp_path: Path) -> None:
    """冻结非主界面帧：screen 档记 unknown，不降级为 completed，证据仍留截图与判定。"""
    frame = _frozen_frame("other")
    verdict = _verify(tmp_path, _FakeFrames([frame]), "screen")
    assert verdict.status is VerdictStatus.UNKNOWN
    assert verdict.confidence == 0.0
    assert "非主界面" in verdict.reason
    assert [check.name for check in verdict.checks] == ["maa-screen"]
    assert verdict.checks[0].status is CheckStatus.UNKNOWN
    assert len(verdict.evidence_ids) == 2
    png, probe = _screen_evidence(tmp_path, frame)
    assert png.is_file()
    payload = json.loads(probe.read_text(encoding="utf-8"))
    assert payload["handover_hit"] is False


def test_dual_screen_unknown_downgrades(tmp_path: Path) -> None:
    """dual 档：脚本完成而画面非主界面，完成压成 unknown 并补画面检查项。"""
    mark_run(tmp_path)
    app_log(tmp_path, COMPLETED_LINES)
    frame = _frozen_frame("other")
    verdict = _verify(tmp_path, _FakeFrames([frame]), "dual")
    assert verdict.status is VerdictStatus.UNKNOWN
    assert verdict.confidence == 0.0
    assert "脚本证据判定完成" in verdict.reason
    assert "画面证据未判成主界面" in verdict.reason
    assert [check.name for check in verdict.checks] == [
        "maa-script-log",
        "maa-task-set",
        "maa-screen",
    ]
    assert verdict.checks[-1].status is CheckStatus.UNKNOWN
    assert (tmp_path / "evidence" / EVIDENCE_LOG_NAME).is_file()
    png, _probe = _screen_evidence(tmp_path, frame)
    assert png.is_file()


def test_dual_screen_ok_keeps_script(tmp_path: Path) -> None:
    """dual 档：脚本完成且画面判成主界面，保持 completed，三件检查项齐全。"""
    mark_run(tmp_path)
    app_log(tmp_path, COMPLETED_LINES)
    frame = _frozen_frame("home")
    verdict = _verify(tmp_path, _FakeFrames([frame]), "dual")
    assert verdict.status is VerdictStatus.COMPLETED
    assert verdict.confidence == 0.9
    assert "脚本证据判定完成" in verdict.reason
    assert [check.name for check in verdict.checks] == [
        "maa-script-log",
        "maa-task-set",
        "maa-screen",
    ]
    assert verdict.checks[-1].status is CheckStatus.OK
    assert len(verdict.evidence_ids) == 3
    png, _probe = _screen_evidence(tmp_path, frame)
    assert png.read_bytes() == frame.png


def test_screen_capture_failure_unknown(tmp_path: Path) -> None:
    """帧源返回 None：screen 档记 unknown 带原因与说明证据，不抛异常也不判完成。"""
    frames = _FakeFrames([None])
    verdict = _verify(tmp_path, frames, "screen")
    assert verdict.status is VerdictStatus.UNKNOWN
    assert "截帧失败" in verdict.reason
    assert frames.captures == 1
    assert (tmp_path / "evidence" / SCREEN_NOTE_NAME).is_file()


def test_screen_capture_exception_unknown(tmp_path: Path) -> None:
    """帧源抛异常：screen 档按截帧失败收口记 unknown，不把异常抛给调用方。"""
    verdict = _verify(tmp_path, _RaisingFrames(), "screen")
    assert verdict.status is VerdictStatus.UNKNOWN
    assert "截帧异常" in verdict.reason
    assert (tmp_path / "evidence" / SCREEN_NOTE_NAME).is_file()


def test_screen_resolution_mismatch_unknown(tmp_path: Path) -> None:
    """1920x1080 帧：screen 档记 unknown 带原因，截图与判定证据照写不缩放。"""
    frame = _sized_frame(1920, 1080)
    verdict = _verify(tmp_path, _FakeFrames([frame]), "screen")
    assert verdict.status is VerdictStatus.UNKNOWN
    assert "1920x1080" in verdict.reason
    assert "1280x720" in verdict.reason
    assert verdict.checks[0].status is CheckStatus.UNKNOWN
    png, probe = _screen_evidence(tmp_path, frame)
    assert png.read_bytes() == frame.png
    payload = json.loads(probe.read_text(encoding="utf-8"))
    assert payload["error_code"] == "E_ENV_RESOLUTION"


def test_screen_judge_deps_missing_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """判定器缺视觉依赖：screen 档按 unknown 收口留说明证据，且不再截帧。"""

    def _raise_deps() -> NoReturn:
        raise RuntimeError("缺少视觉依赖，请先安装：pip install -e .[maa-vision]")

    frames = _FakeFrames([_frozen_frame("home")])
    monkeypatch.setattr("plugins.maa.capabilities.verify_screen.HomeJudge", _raise_deps)
    verdict = _verify(tmp_path, frames, "screen")
    assert verdict.status is VerdictStatus.UNKNOWN
    assert "判定器不可用" in verdict.reason
    assert frames.captures == 0
    assert (tmp_path / "evidence" / SCREEN_NOTE_NAME).is_file()


def test_screen_template_missing_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """判定模板缺失：screen 档按 unknown 收口留说明证据，不抛异常。"""

    def _raise_template() -> NoReturn:
        raise FileNotFoundError("模板缺失：plugins/maa/templates/home.png")

    frames = _FakeFrames([_frozen_frame("home")])
    monkeypatch.setattr("plugins.maa.capabilities.verify_screen.HomeJudge", _raise_template)
    verdict = _verify(tmp_path, frames, "screen")
    assert verdict.status is VerdictStatus.UNKNOWN
    assert "判定模板不可用" in verdict.reason
    assert (tmp_path / "evidence" / SCREEN_NOTE_NAME).is_file()
