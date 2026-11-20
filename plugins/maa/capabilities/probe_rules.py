"""probe 判定规则：实例先判、窗口缺失、分辨率解析与探测结果构造（docs/plugins/maa.md 环境节）。

``MaaEnvironment.probe`` 按实例 → 窗口 → adb → 前台 → 分辨率的顺序取用这些规则，
拼出环境状态与说明；规则只读、可重复，不做任何环境动作。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from contracts import EnvironmentProbe, EnvironmentState, RunContext
from plugins.maa.mumu_instance import MumuInstance
from plugins.maa.windows_host import ScreenSize

_DEFAULT_SCREEN_SIZE = "1280x720"


def probe_result(ctx: RunContext, state: EnvironmentState, detail: str) -> EnvironmentProbe:
    """构造带注入时钟时间戳的探测结果。"""
    return EnvironmentProbe(state=state, detail=detail, observed_at=ctx.clock.utc_now())


def instance_verdict(
    instance: MumuInstance | None,
    index: int,
) -> tuple[EnvironmentState, str] | None:
    """实例状态先判：未启动、Android 未启动完成都轮不到窗口与 adb 判据。"""
    if instance is None:
        return None
    if not instance.is_process_started:
        return EnvironmentState.OFF, f"模拟器实例未启动：index {index}（{instance.name}）"
    if not instance.is_android_started:
        return EnvironmentState.BOOTING, f"实例 index {index} 已启动，Android 未启动完成"
    return None


def window_missing_probe(
    ctx: RunContext,
    index: int,
    instance: MumuInstance | None,
    needle: str,
) -> EnvironmentProbe:
    """窗口不在时的状态：实例已在启动判 booting，否则判 off。

    控制窗口在实例关闭时也留着，只按窗口会把「实例没起来」判成正在启动，所以先看实例。
    """
    if instance is not None:
        return probe_result(ctx, EnvironmentState.BOOTING, f"实例 index {index} 已启动，窗口未出现")
    return probe_result(
        ctx, EnvironmentState.OFF, f"模拟器窗口不存在：未找到标题含「{needle}」的窗口"
    )


def expected_size(config: Mapping[str, Any]) -> ScreenSize:
    """解析「宽x高」形式的分辨率；写法非法时退回默认值，避免探测因配置崩掉。"""
    text = str(config.get("screen_size", _DEFAULT_SCREEN_SIZE))
    width_text, separator, height_text = text.partition("x")
    if not separator:
        return default_size()
    try:
        width, height = int(width_text), int(height_text)
    except ValueError:
        return default_size()
    if width <= 0 or height <= 0:
        return default_size()
    return ScreenSize(width=width, height=height)


def default_size() -> ScreenSize:
    """默认分辨率：方舟横屏 1280x720。"""
    return ScreenSize(width=1280, height=720)
