"""预算闸门：按 advisor_calls 既有行核对运行层与自然日层上限。

四个维度按序核对：运行次数、运行金额、日次数、日金额；任一达到配置
上限即拒收本次调用。日界由服务层按时区换算成 UTC 窗口传入，本模块
只读表、不做任何写入。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from core.advisor.config import AdvisorConfig
from storage.repositories.advisor_calls import AdvisorCallRepository


@dataclass(frozen=True, slots=True)
class BudgetExhaustion:
    """命中的上限：scope 标明层与维度，limit 是对应配置值。"""

    scope: str
    limit: int | float


def check_budget(
    calls: AdvisorCallRepository,
    config: AdvisorConfig,
    *,
    run_id: str | None,
    day_window: tuple[datetime, datetime],
) -> BudgetExhaustion | None:
    """核对四层上限，命中即返回第一处；run_id 为空时跳过运行层。

    Args:
        calls: advisor_calls 仓储，提供次数与费用累计。
        config: 生效的 advisor 配置，提供四项上限。
        run_id: 本次运行的 id；None 表示无运行归属，只核对日层。
        day_window: 当前自然日的 UTC 起止（左闭右开）。

    Returns:
        None 表示预算未用尽；否则给出命中的 scope 与 limit。
    """
    if run_id is not None:
        exhausted = _run_exhaustion(calls, config, run_id)
        if exhausted is not None:
            return exhausted
    start, end = day_window
    if calls.count_in_window(start, end) >= config.max_calls_per_day:
        return BudgetExhaustion(scope="day_calls", limit=config.max_calls_per_day)
    if calls.cost_in_window(start, end) >= config.max_cost_per_day:
        return BudgetExhaustion(scope="day_cost", limit=config.max_cost_per_day)
    return None


def _run_exhaustion(
    calls: AdvisorCallRepository,
    config: AdvisorConfig,
    run_id: str,
) -> BudgetExhaustion | None:
    """运行层两维度：次数与金额各自累计核对。"""
    if calls.count_for_run(run_id) >= config.max_calls_per_run:
        return BudgetExhaustion(scope="run_calls", limit=config.max_calls_per_run)
    if calls.cost_for_run(run_id) >= config.max_cost_per_run:
        return BudgetExhaustion(scope="run_cost", limit=config.max_cost_per_run)
    return None


__all__ = ["BudgetExhaustion", "check_budget"]
