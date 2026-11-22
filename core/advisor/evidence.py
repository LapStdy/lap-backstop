"""advisor 证据组装：截图压缩、日志尾、事件摘要、256 KiB 预算与脱敏。

只从运行已登记的证据读取（docs/04 输入约束），产出写回运行证据目录
``advisor/<call_id>/`` 并经 EvidenceService 登记。cv2 是可选依赖：缺失或压缩
失败丢弃该截图，请求照常组装，不按建议缺席以外的任何形态收口。
"""

from __future__ import annotations

import importlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

from contracts import EvidenceKind, EvidenceSource, Logger
from core.advisor.prompt import PromptText
from core.events.evidence import EvidenceDraft, EvidenceService
from storage.repositories.events import EventLog
from storage.repositories.evidence import EvidenceRow

INPUT_BUDGET_BYTES: Final = 256 * 1024
LOG_TAIL_LINES: Final = 50
RECENT_EVENTS_LIMIT: Final = 20
EVENT_SUMMARY_MAX_CHARS: Final = 512
# 日志尾只读文件末端，防止超大日志把组装内存拉爆；截断处开始的残行不进摘要。
LOG_READ_CAP_BYTES: Final = 1024 * 1024
ADVISOR_DIR: Final = "advisor"

_TOKEN_KEYS: Final[frozenset[str]] = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "token",
        "api_key",
        "api-key",
        "secret",
        "password",
        "passwd",
        "session_id",
    }
)
_SECRET_TEXT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(?P<key>authorization|cookie|set-cookie|token|api[_-]key|secret|password|passwd|"
    r"session[_-]id)\b(?P<sep>\s*[\"']?\s*[:=]\s*[\"']?)"
    r"(?P<value>\"[^\"]*\"|'[^']*'|(?:bearer\s+\S+)|[^\s,;}\]]+)"
)
_BEARER_RE: Final[re.Pattern[str]] = re.compile(r"(?i)\bbearer\s+\S+")
# 绝对路径：盘符或根斜杠开头；lookbehind 挡住 scheme:// 之后被 \w 或 / 领头的路径段，
# URL 不受影响。全角标点与右括号视为路径结束。
_ABSOLUTE_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w:/\\])"
    r"(?P<path>(?:[A-Za-z]:[\\/]|[/\\])(?:[^\s\"'`<>，。；：,;)\]}]+[/\\])*"
    r"[^\s\"'`<>，。；：,;)\]}]+)"
)


@dataclass(frozen=True, slots=True)
class AssemblerServices:
    """证据组装的协作者：证据服务、事件日志、运行证据目录、编码器与日志出口。"""

    evidence: EvidenceService
    events: EventLog
    evidence_dir: Path
    encoder: ScreenshotEncoder
    log: Logger


@dataclass(frozen=True, slots=True)
class AssembledEvidence:
    """组装产物：请求 evidence 的相对路径、脱敏后的 context 与主截图缓存键。"""

    paths: tuple[str, ...]
    context: dict[str, Any]
    cache_key: str


class ScreenshotEncoder(Protocol):
    """截图编码器：源图字节转 WebP 字节；失败返回 None，不抛异常。"""

    def encode(self, source: bytes) -> bytes | None:
        """把一份源图压成 WebP；无法解码或编码失败返回 None。"""
        ...


class EvidenceAssemblerLike(Protocol):
    """证据组装的协议形态；网关依赖它，测试可注入替身。"""

    def assemble(
        self,
        run_id: str,
        call_id: str,
        base_context: Mapping[str, Any],
        prompt: PromptText,
    ) -> AssembledEvidence:
        """组装一次请求的证据与 context 覆盖，产物路径相对运行证据目录。"""
        ...


class Cv2ScreenshotEncoder:
    """缺省编码器：懒加载 cv2（可选依赖），解码与编码失败统一返回 None。"""

    def encode(self, source: bytes) -> bytes | None:
        cv2 = _load_cv2()
        if cv2 is None:
            return None
        try:
            return _encode_with_cv2(cv2, source)
        except Exception:
            # cv2 对坏帧可能抛任意异常：与解不出帧同样按压缩失败丢弃。
            return None


@dataclass(slots=True)
class _Shot:
    """编码后待随请求的截图：按裁剪优先序排（先丢最近帧，再丢全屏）。"""

    name: str
    data: bytes
    source_sha: str


def redact_text(text: str) -> str:
    """文本脱敏：令牌键值与 Bearer 替换为 ***，绝对路径收敛为文件基名。"""
    text = _SECRET_TEXT_RE.sub(lambda match: f"{match.group('key')}{match.group('sep')}***", text)
    text = _BEARER_RE.sub("Bearer ***", text)
    return _ABSOLUTE_PATH_RE.sub(lambda match: _basename(match.group("path")), text)


def redact_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    """深拷贝并脱敏映射：令牌类键的值整体替换 ***，字符串值过 ``redact_text``。"""
    redacted = _redact_value(value)
    return redacted if isinstance(redacted, dict) else {}


def _redact_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            key: "***" if _is_secret_key(str(key)) else _redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_redact_value(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def _is_secret_key(key: str) -> bool:
    return key.strip().lower() in _TOKEN_KEYS


def _basename(path: str) -> str:
    return re.split(r"[/\\]", path)[-1]


def _load_cv2() -> Any | None:
    try:
        return importlib.import_module("cv2")
    except Exception:
        # cv2 未安装或其原生库加载失败都按缺依赖处理，不再向上冒泡。
        return None


def _encode_with_cv2(cv2: Any, source: bytes) -> bytes | None:
    import numpy

    frame = cv2.imdecode(numpy.frombuffer(source, dtype=numpy.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        return None
    ok, encoded = cv2.imencode(".webp", frame)
    return bytes(encoded) if ok else None


class EvidenceAssembler:
    """一次 advisor 调用的证据组装；run_id 与 call_id 走方法参数。"""

    def __init__(self, services: AssemblerServices) -> None:
        self._services = services

    def assemble(
        self,
        run_id: str,
        call_id: str,
        base_context: Mapping[str, Any],
        prompt: PromptText,
    ) -> AssembledEvidence:
        """组装一次请求的证据与 context；超预算按固定顺序降级，不因超限缺席。"""
        shots = self._encoded_shots(run_id)
        tail = self._log_tail(run_id)
        context = self._context(run_id, base_context, tail, prompt)
        fixed_bytes = _fixed_bytes(context, prompt)
        kept_shots, kept_tail = _fit(shots, tail, fixed_bytes, self._on_trim(run_id))
        paths = self._persist(run_id, call_id, kept_shots, kept_tail)
        cache_key = kept_shots[0].source_sha if kept_shots else ""
        return AssembledEvidence(paths=paths, context=context, cache_key=cache_key)

    def _on_trim(self, run_id: str) -> Callable[[str, str], None]:
        """预算降级每步的 WARN 出口；stage 形态见 _drop_one。"""

        def on_trim(stage: str, name: str) -> None:
            self._warn(run_id, "advisor.evidence_trimmed", {"stage": stage, "name": name})

        return on_trim

    def _encoded_shots(self, run_id: str) -> list[_Shot]:
        """全屏与最近帧两张候选，编码失败丢弃；同哈希只留全屏。"""
        rows = self._by_kind(run_id, EvidenceKind.SCREENSHOT)
        if not rows:
            return []
        full = self._encode_one(run_id, rows[-1], "screen.webp")
        frame: _Shot | None = None
        if len(rows) >= 2 and rows[-2].sha256 != rows[-1].sha256:
            frame = self._encode_one(run_id, rows[-2], "frame.webp")
        return [shot for shot in (full, frame) if shot is not None]

    def _encode_one(self, run_id: str, row: EvidenceRow, name: str) -> _Shot | None:
        """读源图并压成 WebP；读取或编码失败丢弃该截图并记 advisor.evidence_fallback。"""
        try:
            source = self._read_source(run_id, row)
            data = self._services.encoder.encode(source)
            if data is None:
                raise ValueError("webp 编码失败")
        except Exception as error:
            self._warn(
                run_id,
                "advisor.evidence_fallback",
                {"evidence_id": row.id, "error": type(error).__name__},
            )
            return None
        return _Shot(name=name, data=data, source_sha=row.sha256)

    def _read_source(self, run_id: str, row: EvidenceRow) -> bytes:
        opened = self._services.evidence.open_file(run_id, row.id)
        if opened is None:
            raise FileNotFoundError(row.path)
        try:
            return opened.stream.read()
        finally:
            opened.stream.close()

    def _log_tail(self, run_id: str) -> list[str]:
        """最后一条 log 证据的尾部 50 行，逐行脱敏；无日志返回空。"""
        rows = self._by_kind(run_id, EvidenceKind.LOG)
        if not rows:
            return []
        return [redact_text(line) for line in self._read_tail_lines(run_id, rows[-1])]

    def _read_tail_lines(self, run_id: str, row: EvidenceRow) -> list[str]:
        opened = self._services.evidence.open_file(run_id, row.id)
        if opened is None:
            return []
        try:
            start = max(0, opened.size - LOG_READ_CAP_BYTES)
            opened.stream.seek(start)
            data = opened.stream.read(LOG_READ_CAP_BYTES)
        finally:
            opened.stream.close()
        return data.decode("utf-8", errors="replace").splitlines()[-LOG_TAIL_LINES:]

    def _context(
        self,
        run_id: str,
        base_context: Mapping[str, Any],
        tail: list[str],
        prompt: PromptText,
    ) -> dict[str, Any]:
        """脱敏后的请求 context：调用方键保留，recent_events/prompt/prompt_version 覆盖。"""
        context = dict(redact_mapping(base_context))
        context["recent_events"] = self._recent_events(run_id)
        context["prompt"] = redact_text(prompt.text)
        context["prompt_version"] = prompt.version
        return context

    def _recent_events(self, run_id: str) -> list[str]:
        """运行事件最后 20 条的摘要，先脱敏再截断到单条上限。"""
        events = self._services.events.events_for_run(run_id)[-RECENT_EVENTS_LIMIT:]
        summaries = [f"{event.type}: {_scalar_fields(event.payload)}" for event in events]
        return [redact_text(summary)[:EVENT_SUMMARY_MAX_CHARS] for summary in summaries]

    def _persist(
        self,
        run_id: str,
        call_id: str,
        shots: list[_Shot],
        tail: list[str],
    ) -> tuple[str, ...]:
        """保留的证据写入 advisor/<call_id>/ 并登记，返回相对运行证据目录的 posix 路径。"""
        directory = self._services.evidence_dir / ADVISOR_DIR / call_id
        directory.mkdir(parents=True, exist_ok=True)
        paths: list[str] = []
        for shot in shots:
            target = directory / shot.name
            target.write_bytes(shot.data)
            paths.append(
                self._register(run_id, EvidenceKind.SCREENSHOT, target, f"advisor 截图 {shot.name}")
            )
        if tail:
            target = directory / "tail.txt"
            target.write_text("\n".join(tail), encoding="utf-8")
            paths.append(self._register(run_id, EvidenceKind.LOG, target, "advisor 日志尾"))
        return tuple(paths)

    def _register(self, run_id: str, kind: EvidenceKind, path: Path, summary: str) -> str:
        self._services.evidence.record(
            run_id,
            EvidenceDraft(kind=kind, path=path, summary=summary, source=EvidenceSource.KERNEL),
        )
        return path.relative_to(self._services.evidence_dir).as_posix()

    def _warn(self, run_id: str, event: str, fields: Mapping[str, Any]) -> None:
        self._services.log.warn({"event": event, "run_id": run_id, **fields})

    def _by_kind(self, run_id: str, kind: EvidenceKind) -> list[EvidenceRow]:
        """运行证据里指定 kind 的行，按登记（created_at）升序。"""
        return [row for row in self._services.evidence.for_run(run_id) if row.kind is kind]


def _fixed_bytes(context: Mapping[str, Any], prompt: PromptText) -> int:
    """随请求但不随降级变化的字节：context 序列化 + prompt（docs/04 口径，prompt 双计偏保守）。"""
    payload = len(json.dumps(dict(context), ensure_ascii=False).encode("utf-8"))
    return payload + len(prompt.text.encode("utf-8"))


def _fit(
    shots: list[_Shot],
    tail: list[str],
    fixed_bytes: int,
    on_trim: Callable[[str, str], None],
) -> tuple[list[_Shot], list[str]]:
    """降到预算内：丢最近帧 → 丢全屏 → 逐行裁日志尾；无可降级项超限也照常组装。"""
    kept_shots = list(shots)
    kept_tail = list(tail)
    while _total_bytes(kept_shots, kept_tail, fixed_bytes) > INPUT_BUDGET_BYTES:
        if not _drop_one(kept_shots, kept_tail, on_trim):
            return kept_shots, kept_tail
    return kept_shots, kept_tail


def _drop_one(shots: list[_Shot], tail: list[str], on_trim: Callable[[str, str], None]) -> bool:
    """按固定顺序丢一项并经 on_trim 记 WARN；已无可丢项返回 False。"""
    if shots:
        dropped = shots.pop()
        stage = "recent_frame" if dropped.name == "frame.webp" else "full_screen"
        on_trim(stage, dropped.name)
        return True
    if tail:
        tail.pop(0)
        on_trim("log_tail", "")
        return True
    return False


def _total_bytes(shots: list[_Shot], tail: list[str], fixed_bytes: int) -> int:
    """随请求的总输入：证据文件字节 + 固定字节（context 序列化与 prompt）。"""
    evidence = sum(len(shot.data) for shot in shots)
    evidence += len("\n".join(tail).encode("utf-8"))
    return evidence + fixed_bytes


def _scalar_fields(payload: Mapping[str, object]) -> str:
    """载荷标量拼成 k=v；嵌套对象下钻一层，再深的与长文本不进摘要。"""
    parts: list[str] = []
    for key, value in payload.items():
        if isinstance(value, Mapping):
            parts.extend(
                f"{key}.{sub}={sub_value}"
                for sub, sub_value in value.items()
                if isinstance(sub_value, str | int | float | bool)
            )
        elif isinstance(value, str | int | float | bool):
            parts.append(f"{key}={value}")
    return " ".join(parts)


__all__ = [
    "ADVISOR_DIR",
    "EVENT_SUMMARY_MAX_CHARS",
    "INPUT_BUDGET_BYTES",
    "LOG_TAIL_LINES",
    "RECENT_EVENTS_LIMIT",
    "AssembledEvidence",
    "AssemblerServices",
    "Cv2ScreenshotEncoder",
    "EvidenceAssembler",
    "PromptText",
    "ScreenshotEncoder",
    "redact_mapping",
    "redact_text",
]
