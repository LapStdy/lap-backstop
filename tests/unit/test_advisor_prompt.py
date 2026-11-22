"""advisor prompt 模板：版本选择、未知版本回退与两版渲染差异。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from contracts import AdvisorRequest
from core.advisor.prompt import (
    CURRENT_VERSION,
    PromptText,
    render_prompt,
    resolve_prompt_version,
)

REQUEST = AdvisorRequest(
    kind="screen_triage",
    context={"phase": "verify", "expected": "主界面"},
    evidence=("advisor/call-1/screen.webp",),
)


class _RecordingLog:
    """记录结构化日志调用的桩；用例据此断言 WARN。"""

    def __init__(self) -> None:
        self.entries: list[Mapping[str, Any]] = []

    def debug(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(fields)

    def info(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(fields)

    def warn(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(fields)

    def error(self, fields: Mapping[str, Any]) -> None:
        self.entries.append(fields)


def warns_for(log: _RecordingLog, event: str) -> list[Mapping[str, Any]]:
    return [entry for entry in log.entries if entry.get("event") == event]


def test_default_version_is_current() -> None:
    assert resolve_prompt_version({}, _RecordingLog()) == "advisor/1"
    assert CURRENT_VERSION == "advisor/1"


def test_settings_override_selects_version() -> None:
    log = _RecordingLog()
    version = resolve_prompt_version({"advisor.prompt_version": "advisor/0"}, log)
    assert version == "advisor/0"
    assert warns_for(log, "advisor.prompt_version_unknown") == []


def test_prompt_versions_render_differently() -> None:
    current = render_prompt("advisor/1", REQUEST)
    previous = render_prompt("advisor/0", REQUEST)
    assert current.version == "advisor/1"
    assert previous.version == "advisor/0"
    assert current.text != previous.text
    for prompt in (current, previous):
        assert "screen_triage" in prompt.text


def test_render_embeds_request_fields() -> None:
    prompt = render_prompt("advisor/1", REQUEST)
    assert "主界面" in prompt.text
    assert "advisor/call-1/screen.webp" in prompt.text
    assert isinstance(prompt, PromptText)


def test_unknown_prompt_version_falls_back_with_warn() -> None:
    log = _RecordingLog()
    version = resolve_prompt_version({"advisor.prompt_version": "advisor/9"}, log)
    assert version == "advisor/1"
    warns = warns_for(log, "advisor.prompt_version_unknown")
    assert len(warns) == 1
    assert warns[0]["version"] == "advisor/9"
    assert warns[0]["fallback"] == "advisor/1"
