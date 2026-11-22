"""advisor_calls 仓储：建议调用审计行的写入与预算累计查询。

行由内核 Advisor 服务在调用收口时写入；预算与日累计只读本表，
不新建表、不加迁移（docs/03）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from storage.repositories.iso_time import format_at
from storage.repositories.json_columns import dump_json


@dataclass(frozen=True, slots=True)
class AdvisorCallRow:
    """一行调用审计：purpose 是五个能力之一，result 是七键审计 JSON。"""

    id: str
    run_id: str | None
    purpose: str
    model: str
    tokens: int
    cost: float
    result: Mapping[str, object]
    created_at: datetime


class AdvisorCallRepository:
    """advisor_calls 表写入与预算累计；写点只有内核 Advisor 服务。"""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def insert(self, row: AdvisorCallRow) -> None:
        """写入一行审计；run_id 为空表示无运行上下文。

        Raises:
            sqlite3.Error: 写入失败，含 run_id 不存在的外键约束。
        """
        self._connection.execute(
            "INSERT INTO advisor_calls (id, run_id, purpose, model, tokens, cost, "
            "result, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row.id,
                row.run_id,
                row.purpose,
                row.model,
                row.tokens,
                row.cost,
                dump_json(row.result),
                format_at(row.created_at),
            ),
        )

    def count_for_run(self, run_id: str) -> int:
        """某次运行已发生的调用次数。"""
        return _count(self._connection, "run_id = ?", (run_id,))

    def cost_for_run(self, run_id: str) -> float:
        """某次运行已累计的费用（元）。"""
        return _sum_cost(self._connection, "run_id = ?", (run_id,))

    def count_in_window(self, start: datetime, end: datetime) -> int:
        """created_at 落在 [start, end) 的调用次数，用于自然日累计。"""
        return _count(
            self._connection,
            "created_at >= ? AND created_at < ?",
            (format_at(start), format_at(end)),
        )

    def cost_in_window(self, start: datetime, end: datetime) -> float:
        """created_at 落在 [start, end) 的累计费用，用于自然日累计。"""
        return _sum_cost(
            self._connection,
            "created_at >= ? AND created_at < ?",
            (format_at(start), format_at(end)),
        )


def _count(connection: sqlite3.Connection, where: str, parameters: tuple[object, ...]) -> int:
    """按条件计数；空表返回 0。"""
    row = connection.execute(
        f"SELECT COUNT(*) FROM advisor_calls WHERE {where}", parameters
    ).fetchone()
    return int(row[0]) if row is not None else 0


def _sum_cost(connection: sqlite3.Connection, where: str, parameters: tuple[object, ...]) -> float:
    """按条件求费用和；无行返回 0。"""
    row = connection.execute(
        f"SELECT COALESCE(SUM(cost), 0) FROM advisor_calls WHERE {where}", parameters
    ).fetchone()
    return float(row[0]) if row is not None else 0.0


__all__ = ["AdvisorCallRepository", "AdvisorCallRow"]
