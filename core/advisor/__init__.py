"""AI 建议服务（Advisor）的内核侧：配置解析、调用编排与降级。

docs/08-行为-AI介入.md Advisor 能力的内核侧实现；由 settings 的 advisor.* 配置，缺省关闭。
"""

from __future__ import annotations

from core.advisor.config import AdvisorConfig, resolve_config

__all__ = [
    "AdvisorConfig",
    "resolve_config",
]
