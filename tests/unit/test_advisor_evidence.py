"""advisor 证据组装：截图压缩、日志尾、事件摘要、预算裁剪与脱敏。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from contracts import EventType, EvidenceKind, EvidenceSource
from core.advisor.evidence import (
    AssemblerServices,
    Cv2ScreenshotEncoder,
    EvidenceAssembler,
    PromptText,
    redact_mapping,
    redact_text,
)
from core.clock import VirtualClock
from core.events.evidence import EvidenceDraft, EvidenceService
from core.jobs.run_service import JobRunService
from storage import migrate, open_database
from storage.repositories.events import EventLog
from storage.repositories.job_runs import NewRun

NOW = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)
RUN_ID = "run-1"
CALL_ID = "call-1"
TEMPLATE_ID = "template-1"
PROMPT = PromptText(text="判断当前画面。", version="advisor/1")
KIB = 1024


class _RecordingLog:
    """记录结构化日志调用的桩；用例据此断言 WARN/ERROR。"""

    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    def debug(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(dict(fields))

    def info(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(dict(fields))

    def warn(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(dict(fields))

    def error(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(dict(fields))


class _FixedEncoder:
    """按配置大小返回伪 WebP 字节；fail=True 模拟压缩失败。"""

    def __init__(self, size: int = 128, fail: bool = False) -> None:
        self.size = size
        self.fail = fail

    def encode(self, source: bytes) -> bytes | None:
        if self.fail:
            return None
        return b"\x00" * self.size


class _Harness:
    """一条运行的组装环境：真实库、真实证据服务与可注入的编码器。"""

    def __init__(self, tmp_path: Path, encoder: _FixedEncoder) -> None:
        self.tmp_path = tmp_path
        self.clock = VirtualClock(NOW)
        self.connection = open_database(tmp_path / "state.db")
        migrate(self.connection)
        self.connection.execute(
            "INSERT INTO job_templates (id, name, plugin_id, environment_id, config, "
            "config_schema_version, verification_policy, recovery_policy, enabled, "
            "created_at, updated_at) VALUES (?, '日常', 'fake', 'env-1', '{}', '1', "
            "'{}', '{}', 1, ?, ?)",
            (TEMPLATE_ID, NOW.isoformat(), NOW.isoformat()),
        )
        record, _ = JobRunService(self.connection, self.clock).create_scheduled(
            NewRun(
                template_id=TEMPLATE_ID,
                schedule_id=None,
                scheduled_at=None,
                created_at=NOW,
                idempotency_key=RUN_ID,
                priority=0,
                deadline_at=None,
            )
        )
        self.run_id = record.id
        self.evidence = EvidenceService(self.connection, tmp_path / "evidence", self.clock)
        self.events = EventLog(self.connection)
        self.log = _RecordingLog()
        self.assembler = EvidenceAssembler(
            AssemblerServices(
                evidence=self.evidence,
                events=self.events,
                evidence_dir=tmp_path / "evidence" / self.run_id,
                encoder=encoder,
                log=self.log,
            )
        )

    def register(
        self,
        name: str,
        kind: EvidenceKind,
        data: bytes,
    ) -> str:
        """登记一份运行证据源文件；时钟推进让 created_at 保持有序。"""
        run_dir = self.tmp_path / "evidence" / self.run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        target = run_dir / name
        target.write_bytes(data)
        self.clock.advance(timedelta(seconds=1))
        return self.evidence.record(
            self.run_id,
            EvidenceDraft(kind=kind, path=target, summary=f"源证据 {name}"),
        )

    def append_event(self, index: int) -> None:
        self.clock.advance(timedelta(seconds=1))
        self.events.append_run(
            self.run_id,
            EventType.RUN_SIGNAL,
            {"kind": "step", "payload": {"index": index, "note": f"第 {index} 步"}},
            at=self.clock.utc_now(),
        )

    def warns(self, event: str) -> list[dict[str, Any]]:
        return [entry for entry in self.log.entries if entry.get("event") == event]

    def total_request_bytes(self, paths: tuple[str, ...], context: Mapping[str, Any]) -> int:
        """按 docs/04 口径复核随请求的总输入字节数。"""
        evidence_root = self.tmp_path / "evidence"
        files = sum((evidence_root / self.run_id / path).stat().st_size for path in paths)
        payload = len(json.dumps(dict(context), ensure_ascii=False).encode("utf-8"))
        return files + payload + len(PROMPT.text.encode("utf-8"))


def test_two_screenshots_become_webp_with_optional_frame(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, _FixedEncoder(size=128))
    harness.register("a.png", EvidenceKind.SCREENSHOT, b"frame-one")
    second = harness.register("b.png", EvidenceKind.SCREENSHOT, b"frame-two")
    assembled = harness.assembler.assemble(harness.run_id, CALL_ID, {}, PROMPT)
    assert len(assembled.paths) == 2
    assert any(path.endswith("screen.webp") for path in assembled.paths)
    assert any(path.endswith("frame.webp") for path in assembled.paths)
    rows = {row.id: row for row in harness.evidence.for_run(harness.run_id)}
    assert assembled.cache_key == rows[second].sha256


def test_same_sha_screenshots_keep_single_webp(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, _FixedEncoder(size=128))
    harness.register("a.png", EvidenceKind.SCREENSHOT, b"same-bytes")
    harness.register("b.png", EvidenceKind.SCREENSHOT, b"same-bytes")
    assembled = harness.assembler.assemble(harness.run_id, CALL_ID, {}, PROMPT)
    assert len(assembled.paths) == 1
    assert assembled.paths[0].endswith("screen.webp")


def test_no_screenshot_still_assembles(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, _FixedEncoder(size=128))
    assembled = harness.assembler.assemble(harness.run_id, CALL_ID, {"phase": "verify"}, PROMPT)
    assert assembled.paths == ()
    assert assembled.cache_key == ""
    assert assembled.context["phase"] == "verify"
    assert assembled.context["prompt"] == PROMPT.text
    assert assembled.context["prompt_version"] == "advisor/1"
    recent = assembled.context["recent_events"]
    assert len(recent) == 1
    assert recent[0].startswith("run.created:")


def test_log_tail_50_lines_and_recent_events_20(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, _FixedEncoder(size=128))
    log_text = "\n".join(f"line-{index:03d}" for index in range(60))
    harness.register("gui.log", EvidenceKind.LOG, log_text.encode("utf-8"))
    for index in range(25):
        harness.append_event(index)
    assembled = harness.assembler.assemble(harness.run_id, CALL_ID, {}, PROMPT)
    tail_path = tmp_path / "evidence" / harness.run_id / "advisor" / CALL_ID / "tail.txt"
    lines = tail_path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "line-010"
    assert lines[-1] == "line-059"
    assert len(lines) == 50
    recent = assembled.context["recent_events"]
    assert len(recent) == 20
    assert recent[0].startswith("run.signal:")
    assert "note=第 5 步" in recent[0]
    assert "note=第 24 步" in recent[-1]


def test_total_input_under_256kib_and_trim_order(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, _FixedEncoder(size=100 * KIB))
    harness.register("a.png", EvidenceKind.SCREENSHOT, b"full-screen")
    harness.register("b.png", EvidenceKind.SCREENSHOT, b"recent-frame")
    tail_line = "x" * (6 * KIB)
    log_text = "\n".join(f"{tail_line}-{index:03d}" for index in range(50))
    harness.register("big.log", EvidenceKind.LOG, log_text.encode("utf-8"))
    for index in range(3):
        harness.append_event(index)
    assembled = harness.assembler.assemble(harness.run_id, CALL_ID, {}, PROMPT)
    assert harness.total_request_bytes(assembled.paths, assembled.context) <= 256 * KIB
    assert assembled.paths == ("advisor/call-1/tail.txt",)
    stages = [entry["stage"] for entry in harness.warns("advisor.evidence_trimmed")]
    assert stages[0] == "recent_frame"
    assert stages[1] == "full_screen"
    assert stages[2:] == ["log_tail"] * 8
    assert len(stages) == 10


def test_redaction_removes_tokens_cookies_and_absolute_paths(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, _FixedEncoder(size=128))
    log_text = (
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig\n"
        "GET https://api.example.com/v1/session_id=abc12345 done\n"
    )
    harness.register("gui.log", EvidenceKind.LOG, log_text.encode("utf-8"))
    base = {
        "credentials": {"Token": "sk-abc123", "cookie": "SID=xyz123"},
        "note": "日志在 D:\\data\\evidence\\run-1\\shot.png",
    }
    prompt = PromptText(text="检查 D:\\data\\secret\\plan.png", version="advisor/1")
    assembled = harness.assembler.assemble(harness.run_id, CALL_ID, base, prompt)
    serialized = json.dumps(assembled.context, ensure_ascii=False) + "".join(assembled.paths)
    for secret in ("sk-abc123", "SID=xyz123", "eyJhbGciOiJIUzI1NiJ9", "abc12345", "D:\\data"):
        assert secret not in serialized
    assert "shot.png" in serialized
    assert "plan.png" in serialized
    assert assembled.context["credentials"] == {"Token": "***", "cookie": "***"}


def test_evidence_paths_are_relative_and_registered(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, _FixedEncoder(size=128))
    harness.register("a.png", EvidenceKind.SCREENSHOT, b"frame")
    harness.register("gui.log", EvidenceKind.LOG, b"log line")
    assembled = harness.assembler.assemble(harness.run_id, CALL_ID, {}, PROMPT)
    for path in assembled.paths:
        assert "\\" not in path
        assert not path.startswith("/")
        assert ":" not in path
        assert path.startswith(f"advisor/{CALL_ID}/")
    stored = {row.path for row in harness.evidence.for_run(harness.run_id)}
    for path in assembled.paths:
        assert f"{harness.run_id}/{path}" in stored
    kernels = [
        row
        for row in harness.evidence.for_run(harness.run_id)
        if row.source is EvidenceSource.KERNEL
    ]
    assert len(kernels) == 2


def test_codec_failure_falls_back_without_screenshot(tmp_path: Path) -> None:
    harness = _Harness(tmp_path, _FixedEncoder(size=128, fail=True))
    harness.register("a.png", EvidenceKind.SCREENSHOT, b"frame")
    harness.register("gui.log", EvidenceKind.LOG, b"log line")
    assembled = harness.assembler.assemble(harness.run_id, CALL_ID, {}, PROMPT)
    assert assembled.paths == ("advisor/call-1/tail.txt",)
    assert assembled.cache_key == ""
    assert assembled.context["prompt"] == PROMPT.text
    fallbacks = harness.warns("advisor.evidence_fallback")
    assert len(fallbacks) == 1
    assert fallbacks[0]["run_id"] == harness.run_id


def test_cv2_encoder_rejects_garbage(tmp_path: Path) -> None:
    assert Cv2ScreenshotEncoder().encode(b"not-an-image") is None


def test_redact_helpers() -> None:
    assert redact_text("Bearer abc123") == "Bearer ***"
    assert redact_text("见 /var/data/gui.log 末行") == "见 gui.log 末行"
    assert redact_mapping({"Token": "v", "note": "/tmp/x.png"}) == {
        "Token": "***",
        "note": "x.png",
    }
