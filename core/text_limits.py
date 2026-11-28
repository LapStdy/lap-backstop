"""人读文本字段的长度上限：一处定义，各写入边界消费（docs/04-契约-接口.md HTTP 总则）。

上限是文档口径，随部署漂移会让同一插件在不同机器上行为不同，所以是固定常量、
不做配置。本模块只做常量与越界检查，不认识错误码；拒绝语义按通道分流——
HTTP 入口折成 E_BAD_REQUEST，插件提交按 ValueError 兜底收口成 E_PLUGIN。
"""

from __future__ import annotations

from typing import Final

NAME_MAX_CHARS: Final = 200
CANCEL_REASON_MAX_CHARS: Final = 200
EVIDENCE_SUMMARY_MAX_CHARS: Final = 4096
VERDICT_REASON_MAX_CHARS: Final = 4096


class TextTooLong(ValueError):
    """人读文本超过上限；消息含字段名与上限。"""


def check_length(field: str, value: str, limit: int) -> str:
    """人读文本超限时抛 ``TextTooLong``，未超限原样返回。

    Args:
        field: 消息里点名的字段路径，如 ``schedules.name``。
        value: 待检查的文本。
        limit: 允许的最大字符数。

    Returns:
        原样返回 ``value``，便于在赋值处内联使用。

    Raises:
        TextTooLong: ``value`` 超过 ``limit`` 字符。
    """
    if len(value) > limit:
        raise TextTooLong(f"字段 {field} 超过上限 {limit} 字符（当前 {len(value)}）")
    return value


__all__ = [
    "CANCEL_REASON_MAX_CHARS",
    "EVIDENCE_SUMMARY_MAX_CHARS",
    "NAME_MAX_CHARS",
    "VERDICT_REASON_MAX_CHARS",
    "TextTooLong",
    "check_length",
]
