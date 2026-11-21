"""保留清理的分批删除：按截止时间与 id 集合删行，单事务工作量与占位符个数有界。

批次上限同时压住两件事：一次到点清理在单事务里的删除工作量，和一条 DELETE 的
绑定参数个数（SQLite 实测 32766，超出报 too many SQL variables 并让整个事务回滚）。
retention.py 负责编排事务、日期键与结果事件；这里的函数不写事件、不写日期键。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

from contracts import TERMINAL_RUN_STATES, Clock
from storage.repositories.iso_time import format_at

TERMINAL_STATES: Final = tuple(state.value for state in TERMINAL_RUN_STATES)
TERMINAL_MARKS: Final = ",".join("?" for _ in TERMINAL_STATES)


@dataclass(frozen=True, slots=True)
class BatchCut:
    """按行数封顶的一批删除：deleted 是本批实际删除行数，deferred 表示可能还有剩余。"""

    deleted: int = 0
    deferred: bool = False


@dataclass(frozen=True, slots=True)
class RunTreeCut:
    """整棵删一批终态运行的结果：子行随运行一起清，deferred 表示还有超期运行。"""

    run_events: int = 0
    run_phases: int = 0
    verdicts: int = 0
    runs: int = 0
    advisor: int = 0
    deferred: bool = False


def delete_old_runs(connection: sqlite3.Connection, cutoff: str, *, limit: int) -> RunTreeCut:
    """按外键顺序整棵删掉最多 limit 个超期终态运行：先断 job_runs.verdict_id，再清子表。"""
    ids = terminal_run_ids(connection, cutoff, limit=limit)
    if not ids:
        return RunTreeCut()
    marks = ",".join("?" for _ in ids)
    # job_runs.verdict_id 反向引用 verdicts：不先置空，删 verdicts 会撞外键。
    connection.execute(f"UPDATE job_runs SET verdict_id = NULL WHERE id IN ({marks})", ids)
    delete_rows(connection, "evidence", "run_id", ids)
    verdicts = delete_rows(connection, "verdicts", "run_id", ids)
    events = delete_rows(connection, "run_events", "run_id", ids)
    phases = delete_rows(connection, "run_phases", "run_id", ids)
    delete_rows(connection, "request_idempotency", "run_id", ids)
    delete_rows(connection, "notifications", "run_id", ids)
    delete_rows(connection, "resource_leases", "run_id", ids)
    # advisor_calls 也引用 job_runs：不按 run id 清掉，删 job_runs 会撞外键。
    advisor = delete_rows(connection, "advisor_calls", "run_id", ids)
    runs = delete_rows(connection, "job_runs", "id", ids)
    return RunTreeCut(
        run_events=events,
        run_phases=phases,
        verdicts=verdicts,
        runs=runs,
        advisor=advisor,
        deferred=len(ids) >= limit,
    )


def terminal_run_ids(connection: sqlite3.Connection, cutoff: str, *, limit: int) -> tuple[str, ...]:
    """早于 cutoff 的终态运行 id，最多取 limit 个。"""
    rows = connection.execute(
        f"SELECT id FROM job_runs WHERE state IN ({TERMINAL_MARKS}) AND created_at < ? LIMIT ?",
        (*TERMINAL_STATES, cutoff, limit),
    ).fetchall()
    return tuple(str(row[0]) for row in rows)


def delete_rows(
    connection: sqlite3.Connection, table: str, column: str, ids: tuple[str, ...]
) -> int:
    """按列值集合删行，返回删除行数；表名与列名只来自本模块与调用方常量。"""
    marks = ",".join("?" for _ in ids)
    cursor = connection.execute(f"DELETE FROM {table} WHERE {column} IN ({marks})", ids)
    return int(cursor.rowcount)


def delete_by_run_query(
    connection: sqlite3.Connection, table: str, cutoff: str, *, limit: int
) -> BatchCut:
    """删早于 cutoff 的终态运行在 table 里的行，按行数封顶。

    先按 limit 选主键再删：DELETE ... LIMIT 依赖编译开关，并非所有 SQLite 都带，
    先选后删在两边都可移植，且占位符个数随 limit 封顶。
    """
    rows = connection.execute(
        f"SELECT id FROM {table} WHERE run_id IN "
        f"(SELECT id FROM job_runs WHERE state IN ({TERMINAL_MARKS}) AND created_at < ?) LIMIT ?",
        (*TERMINAL_STATES, cutoff, limit),
    ).fetchall()
    ids = tuple(str(row[0]) for row in rows)
    if not ids:
        return BatchCut()
    deleted = delete_rows(connection, table, "id", ids)
    return BatchCut(deleted=deleted, deferred=len(ids) >= limit)


def delete_old_advisor(
    connection: sqlite3.Connection, days: int, clock: Clock, *, limit: int
) -> BatchCut:
    """删早于保留期限的 advisor_calls 行，按行数封顶。"""
    cutoff = format_at(clock.utc_now() - timedelta(days=days))
    rows = connection.execute(
        "SELECT id FROM advisor_calls WHERE created_at < ? LIMIT ?", (cutoff, limit)
    ).fetchall()
    ids = tuple(str(row[0]) for row in rows)
    if not ids:
        return BatchCut()
    deleted = delete_rows(connection, "advisor_calls", "id", ids)
    return BatchCut(deleted=deleted, deferred=len(ids) >= limit)


__all__ = [
    "TERMINAL_MARKS",
    "TERMINAL_STATES",
    "BatchCut",
    "RunTreeCut",
    "delete_by_run_query",
    "delete_old_advisor",
    "delete_old_runs",
    "delete_rows",
    "terminal_run_ids",
]
