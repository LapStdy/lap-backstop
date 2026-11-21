"""保留清理的分批口径：批次截断、次日续删、占位符上限与按表分批。

造数与断言辅助与 test_retention.py 共用；本文件只盯「单次 pass 删除量有界」
这一族约束（docs/03 保留与备份）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.clock import VirtualClock
from core.hostops.retention import RetentionOptions, RetentionRunner
from storage import migrate, open_database
from storage.repositories.iso_time import format_at
from tests.integration.test_retention import (
    NOW,
    TEMPLATE_ID,
    _RecordingLogger,
    count,
    local_moment,
    policy_with,
    pruned_on,
    pruned_payloads,
    seed_run,
)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = open_database(tmp_path / "backstop.sqlite")
    try:
        migrate(connection)
        connection.execute(
            "INSERT INTO job_templates (id, name, plugin_id, environment_id, "
            "config_schema_version, verification_policy, recovery_policy, enabled, "
            "created_at, updated_at) VALUES (?, '日常', 'fake', 'env-1', '1', '{}', '{}', 1, ?, ?)",
            (TEMPLATE_ID, NOW.isoformat(), NOW.isoformat()),
        )
        yield connection
    finally:
        connection.close()


def seed_run_events(
    connection: sqlite3.Connection, run_id: str, total: int, *, at: datetime = NOW
) -> None:
    """给一条运行插 total 条事件；分批用例靠行数上限断言每批删多少。"""
    for seq in range(1, total + 1):
        connection.execute(
            "INSERT INTO run_events (id, run_id, seq, type, ts, payload) "
            "VALUES (?, ?, ?, 'run.created', ?, '{}')",
            (f"r:{run_id}:{seq}", run_id, seq, format_at(at)),
        )


def deferred_logs(logger: _RecordingLogger) -> list[dict[str, Any]]:
    return [fields for fields in logger.warns if fields.get("event") == "retention.batch_deferred"]


def test_pass_deletes_at_most_batch_and_logs_deferred(
    database: sqlite3.Connection, tmp_path: Path
) -> None:
    """单次到点清理最多删一个批次的终态运行；没删完记 WARN，剩余行留在库里。"""
    clock = VirtualClock(local_moment(3, 30))
    for index in range(120):
        seed_run(database, f"run-{index:03d}", created_at=NOW - timedelta(days=120))
    logger = _RecordingLogger()
    runner = RetentionRunner(
        database,
        clock,
        data_root=tmp_path,
        options=RetentionOptions(log=logger, policy=policy_with(purge_batch_runs=50)),
    )

    outcome = runner.run_once()

    assert outcome is not None
    assert outcome.runs_deleted == 50
    assert count(database, "job_runs") == 70
    assert deferred_logs(logger) == [
        {"event": "retention.batch_deferred", "table": "job_runs", "limit": 50, "deleted": 50}
    ]
    assert pruned_on(database) is not None


def test_deferred_rows_are_deleted_on_following_day_passes(
    database: sqlite3.Connection, tmp_path: Path
) -> None:
    """没删完的行由次日的到点清理继续删；结果事件每天一条，detail 键不变。"""
    clock = VirtualClock(local_moment(3, 30))
    for index in range(120):
        seed_run(database, f"run-{index:03d}", created_at=NOW - timedelta(days=120))
    runner = RetentionRunner(
        database,
        clock,
        data_root=tmp_path,
        options=RetentionOptions(policy=policy_with(purge_batch_runs=50)),
    )

    deleted: list[int] = []
    for _ in range(3):
        outcome = runner.run_once()
        assert outcome is not None
        deleted.append(outcome.runs_deleted)
        clock.advance(timedelta(days=1))

    assert deleted == [50, 50, 20]
    assert count(database, "job_runs") == 0
    payloads = pruned_payloads(database)
    assert len(payloads) == 3
    assert set(payloads[0]["detail"]) == {
        "date",
        "evidence_files_deleted",
        "evidence_bytes_freed",
        "evidence_bytes_after",
        "run_events_deleted",
        "run_phases_deleted",
        "verdicts_deleted",
        "runs_deleted",
        "advisor_deleted",
        "log_files_deleted",
    }


def test_batch_bound_keeps_placeholders_under_sqlite_limit(
    database: sqlite3.Connection, tmp_path: Path
) -> None:
    """一条 DELETE 的绑定参数随批次上限封顶；SQLite 实测参数上限 32766 不再可达。"""
    clock = VirtualClock(local_moment(3, 30))
    for index in range(120):
        seed_run(database, f"run-{index:03d}", created_at=NOW - timedelta(days=120))
    deletes: list[str] = []

    def record(statement: str) -> None:
        if statement.lstrip().upper().startswith("DELETE"):
            deletes.append(statement)

    database.set_trace_callback(record)
    try:
        runner = RetentionRunner(
            database,
            clock,
            data_root=tmp_path,
            options=RetentionOptions(policy=policy_with(purge_batch_runs=50)),
        )
        outcome = runner.run_once()
    finally:
        database.set_trace_callback(None)

    assert outcome is not None
    assert outcome.runs_deleted == 50
    assert deletes
    for statement in deletes:
        assert statement.count("?") <= 50, statement


def test_events_cut_deletes_at_most_rows_per_table(
    database: sqlite3.Connection, tmp_path: Path
) -> None:
    """事件行按 purge_batch_rows 分批删：一次 pass 一张表最多一批，次日继续直到删净。"""
    clock = VirtualClock(local_moment(3, 30))
    for index in range(20):
        run_id = f"run-{index:02d}"
        seed_run(database, run_id, created_at=NOW - timedelta(days=40))
        seed_run_events(database, run_id, 3)
    runner = RetentionRunner(
        database,
        clock,
        data_root=tmp_path,
        options=RetentionOptions(policy=policy_with(purge_batch_rows=5)),
    )

    totals: list[int] = []
    for _ in range(15):
        outcome = runner.run_once()
        assert outcome is not None
        assert outcome.run_events_deleted <= 5
        totals.append(outcome.run_events_deleted)
        if count(database, "run_events") == 0:
            break
        clock.advance(timedelta(days=1))

    assert count(database, "run_events") == 0
    assert sum(totals) == 60
    assert count(database, "job_runs") == 20
