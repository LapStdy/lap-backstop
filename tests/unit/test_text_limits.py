"""人读文本上限：单一定义点的常量与越界检查（docs/04-契约-接口.md HTTP 总则）。"""

from __future__ import annotations

import pytest

from core.text_limits import (
    CANCEL_REASON_MAX_CHARS,
    EVIDENCE_SUMMARY_MAX_CHARS,
    NAME_MAX_CHARS,
    VERDICT_REASON_MAX_CHARS,
    TextTooLong,
    check_length,
)


def test_limit_values_are_pinned() -> None:
    assert NAME_MAX_CHARS == 200
    assert CANCEL_REASON_MAX_CHARS == 200
    assert EVIDENCE_SUMMARY_MAX_CHARS == 4096
    assert VERDICT_REASON_MAX_CHARS == 4096


def test_check_length_rejects_over_limit_with_field_and_limit() -> None:
    with pytest.raises(TextTooLong) as raised:
        check_length("schedules.name", "名" * 201, NAME_MAX_CHARS)
    message = str(raised.value)
    assert "schedules.name" in message
    assert "200" in message


def test_check_length_returns_value_within_limit() -> None:
    value = "名" * 200
    assert check_length("schedules.name", value, NAME_MAX_CHARS) == value


def test_text_too_long_is_value_error() -> None:
    """插件侧靠 ValueError 兜底收口：TextTooLong 必须是它的子类。"""
    assert issubclass(TextTooLong, ValueError)
