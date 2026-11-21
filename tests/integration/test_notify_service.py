"""通知服务集成：关键事件映射、投递结果簿记与同运行去重。

事件在建服务之后追加（游标从当前末尾起算，不重推历史）；
落库断言用 record_outcomes_within 反复 poll，规避工作线程入队竞态。
fixtures（connection、stub、service_factory）见同目录 conftest.py。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from contracts import EventType, EvidenceKind, EvidenceSource, NotificationLevel
from contracts.types import DeliveryResult
from core.clock import VirtualClock
from core.notify.service import NotifyOptions, NotifyService
from storage.repositories.evidence import EvidenceRepository, EvidenceRow
from tests.notify_support import (
    NOW,
    append_global_event,
    append_run_event,
    create_run,
    record_outcomes_within,
    run_event_payloads,
    wait_until,
)


def test_run_finished_success_notifies_and_records_sent(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    run_id = create_run(connection, "notify:main")
    service = service_factory()
    append_run_event(
        connection,
        run_id,
        EventType.RUN_FINISHED,
        {"run_id": run_id, "status": "succeeded", "duration_ms": 65000},
    )
    service.poll()
    assert stub.delivered.wait(2.0)
    notification = stub.sent[0]
    assert notification.level is NotificationLevel.INFO
    assert "运行成功" in notification.title
    assert "日常" in notification.title
    assert f"运行：{run_id}" in notification.body
    assert "耗时：1 分 5 秒" in notification.body
    assert f"证据：evidence/{run_id}" in notification.body
    assert record_outcomes_within(
        service, lambda: len(run_event_payloads(connection, EventType.NOTIFY_SENT)) == 1
    )
    payload = run_event_payloads(connection, EventType.NOTIFY_SENT)[0]
    assert payload == {"run_id": run_id, "channel": "serverchan", "result": "ok"}


def test_failed_run_carries_error_code_and_evidence_ids(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    run_id = create_run(connection, "notify:failed")
    connection.execute("UPDATE job_runs SET error_code = 'E_DEADLINE' WHERE id = ?", (run_id,))
    EvidenceRepository(connection).insert(
        EvidenceRow(
            id="ev-1",
            run_id=run_id,
            kind=EvidenceKind.LOG,
            source=EvidenceSource.KERNEL,
            path="runs/ev-1.log",
            sha256="0" * 64,
            summary="",
            created_at=NOW,
        )
    )
    service = service_factory()
    append_run_event(
        connection,
        run_id,
        EventType.RUN_FINISHED,
        {"run_id": run_id, "status": "failed", "duration_ms": 1500},
    )
    service.poll()
    assert stub.delivered.wait(2.0)
    notification = stub.sent[0]
    assert notification.level is NotificationLevel.ERROR
    assert "运行失败" in notification.title
    assert "错误码：E_DEADLINE" in notification.body
    assert notification.evidence_ids == ("ev-1",)


def test_unknown_run_notifies_as_warn_and_cancelled_is_skipped(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    service = service_factory()
    unknown_run = create_run(connection, "notify:unknown")
    append_run_event(
        connection,
        unknown_run,
        EventType.RUN_FINISHED,
        {"run_id": unknown_run, "status": "unknown", "duration_ms": None},
    )
    cancelled_run = create_run(connection, "notify:cancelled")
    append_run_event(
        connection,
        cancelled_run,
        EventType.RUN_FINISHED,
        {"run_id": cancelled_run, "status": "cancelled", "duration_ms": None},
    )
    service.poll()
    assert record_outcomes_within(
        service, lambda: len(run_event_payloads(connection, EventType.NOTIFY_SENT)) == 1
    )
    assert len(stub.sent) == 1
    assert stub.sent[0].level is NotificationLevel.WARN
    assert "结果未知" in stub.sent[0].title


def test_exhausted_recovery_dedupes_with_run_end(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    run_id = create_run(connection, "notify:main")
    service = service_factory()
    append_run_event(
        connection,
        run_id,
        EventType.RUN_FINISHED,
        {"run_id": run_id, "status": "failed", "duration_ms": 1000},
    )
    append_run_event(
        connection,
        run_id,
        EventType.RECOVERY_FINISHED,
        {"run_id": run_id, "action": "abort", "result": "exhausted"},
    )
    service.poll()
    assert record_outcomes_within(
        service, lambda: len(run_event_payloads(connection, EventType.NOTIFY_SENT)) == 1
    )
    assert len(stub.sent) == 1
    assert "运行失败" in stub.sent[0].title


def test_failed_recovery_action_pushes_once(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    run_id = create_run(connection, "notify:main")
    connection.execute(
        "UPDATE job_runs SET started_at = ?, finished_at = ? WHERE id = ?",
        ("2026-10-26T11:58:00+00:00", "2026-10-26T12:00:00+00:00", run_id),
    )
    service = service_factory()
    append_run_event(
        connection,
        run_id,
        EventType.RECOVERY_FINISHED,
        {"run_id": run_id, "action": "restart_script", "result": "failed"},
    )
    append_run_event(
        connection,
        run_id,
        EventType.RUN_FINISHED,
        {"run_id": run_id, "status": "failed", "duration_ms": 1000},
    )
    service.poll()
    assert record_outcomes_within(
        service, lambda: len(run_event_payloads(connection, EventType.NOTIFY_SENT)) == 1
    )
    assert len(stub.sent) == 1
    assert "恢复停手" in stub.sent[0].title
    assert "已停手" in stub.sent[0].body
    assert "耗时：2 分 0 秒" in stub.sent[0].body


def test_exhausted_delivery_records_notify_failed(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    run_id = create_run(connection, "notify:main")
    stub.results = [DeliveryResult(ok=False, error_code="E_NOTIFY", detail="HTTP 500")] * 3
    waits: list[float] = []
    service = service_factory(waits=waits)
    append_run_event(
        connection,
        run_id,
        EventType.RUN_FINISHED,
        {"run_id": run_id, "status": "failed", "duration_ms": 1000},
    )
    service.poll()
    assert wait_until(lambda: len(stub.sent) == 3 and len(waits) == 2)
    assert waits == [5.0, 30.0]
    assert record_outcomes_within(
        service, lambda: len(run_event_payloads(connection, EventType.NOTIFY_FAILED)) == 1
    )
    payload = run_event_payloads(connection, EventType.NOTIFY_FAILED)[0]
    assert payload["run_id"] == run_id
    assert payload["attempts"] == 3
    assert "HTTP 500" in payload["error"]
    assert run_event_payloads(connection, EventType.NOTIFY_SENT) == []


def test_channel_exception_records_notify_failed(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    """渠道违背契约抛异常时按失败尝试记账：命中上限落 notify.failed，投递线程继续可用。"""
    run_id = create_run(connection, "notify:raise")
    calls: list[str] = []

    def broken(_ctx: Any, _message: Any) -> Any:
        calls.append("send")
        raise RuntimeError("渠道实现缺陷")

    stub.send = broken
    waits: list[float] = []
    service = service_factory(waits=waits)
    append_run_event(
        connection,
        run_id,
        EventType.RUN_FINISHED,
        {"run_id": run_id, "status": "failed", "duration_ms": 1000},
    )
    service.poll()
    assert wait_until(lambda: len(calls) == 3 and len(waits) == 2)
    assert record_outcomes_within(
        service, lambda: len(run_event_payloads(connection, EventType.NOTIFY_FAILED)) == 1
    )
    payload = run_event_payloads(connection, EventType.NOTIFY_FAILED)[0]
    assert payload["run_id"] == run_id
    assert payload["attempts"] == 3
    assert "渠道异常" in payload["error"]
    assert "渠道实现缺陷" in payload["error"]


def test_environment_failed_notifies(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    service = service_factory()
    append_global_event(
        connection,
        EventType.ENV_STATE_CHANGED,
        {
            "environment_id": "env-1",
            "from_state": "ready",
            "to_state": "failed",
            "probe": {"detail": "adb 掉线"},
        },
    )
    service.poll()
    assert stub.delivered.wait(2.0)
    notification = stub.sent[0]
    assert notification.title == "环境失败：env-1"
    assert "adb 掉线" in notification.body


def test_environment_degraded_does_not_notify(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    service = service_factory()
    append_global_event(
        connection,
        EventType.ENV_STATE_CHANGED,
        {"environment_id": "env-1", "from_state": "ready", "to_state": "degraded"},
    )
    service.poll()
    assert stub.sent == []


def test_successful_delivery_records_pending_then_sent(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    run_id = create_run(connection, "notify:ledger-sent")
    service = service_factory()
    append_run_event(
        connection,
        run_id,
        EventType.RUN_FINISHED,
        {"run_id": run_id, "status": "succeeded", "duration_ms": 1000},
    )
    service.poll()
    rows = _ledger_rows(connection)
    assert len(rows) == 1
    assert rows[0]["run_id"] == run_id
    assert rows[0]["channel"] == "serverchan"
    assert rows[0]["status"] == "pending"
    assert rows[0]["attempts"] == 0
    assert rows[0]["sent_at"] is None
    assert rows[0]["error"] is None
    assert stub.delivered.wait(2.0)
    assert record_outcomes_within(service, lambda: _ledger_status(connection) == "sent")
    row = _ledger_rows(connection)[0]
    assert row["status"] == "sent"
    assert row["attempts"] == 1
    assert row["sent_at"] is not None
    assert row["error"] is None


def test_exhausted_delivery_records_failed_row(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    run_id = create_run(connection, "notify:ledger-failed")
    stub.results = [DeliveryResult(ok=False, error_code="E_NOTIFY", detail="HTTP 500")] * 3
    waits: list[float] = []
    service = service_factory(waits=waits)
    append_run_event(
        connection,
        run_id,
        EventType.RUN_FINISHED,
        {"run_id": run_id, "status": "failed", "duration_ms": 1000},
    )
    service.poll()
    assert wait_until(lambda: len(stub.sent) == 3 and len(waits) == 2)
    assert record_outcomes_within(service, lambda: _ledger_status(connection) == "failed")
    row = _ledger_rows(connection)[0]
    assert row["status"] == "failed"
    assert row["attempts"] == 3
    assert "HTTP 500" in str(row["error"])
    assert row["sent_at"] is None


def test_disabled_notify_writes_no_ledger_rows(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    service = service_factory(settings={"notify.enabled": False})
    run_id = create_run(connection, "notify:ledger-off")
    append_run_event(
        connection,
        run_id,
        EventType.RUN_FINISHED,
        {"run_id": run_id, "status": "succeeded", "duration_ms": 1000},
    )
    service.poll()
    service.poll()
    assert stub.sent == []
    assert _ledger_rows(connection) == []


def test_events_after_close_write_no_ledger_rows(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    service = service_factory()
    service.poll()
    service.close()
    run_id = create_run(connection, "notify:after-close")
    append_run_event(
        connection,
        run_id,
        EventType.RUN_FINISHED,
        {"run_id": run_id, "status": "succeeded", "duration_ms": 1000},
    )
    service.poll()
    assert _ledger_rows(connection) == []
    assert stub.sent == []


def _ledger_rows(connection: sqlite3.Connection) -> list[sqlite3.Row]:
    return connection.execute("SELECT * FROM notifications ORDER BY id").fetchall()


def _ledger_status(connection: sqlite3.Connection) -> str | None:
    row = connection.execute("SELECT status FROM notifications").fetchone()
    return None if row is None else str(row["status"])


def _has_failed_record(connection: sqlite3.Connection, *, rows: int, events: int) -> bool:
    records = connection.execute("SELECT id FROM notifications").fetchall()
    payloads = run_event_payloads(connection, EventType.NOTIFY_FAILED)
    return len(records) == rows and len(payloads) == events


# 真实渠道打未监听的回环目标：attempts 收敛为 2，退避为零等待。
_EGRESS_SETTINGS: dict[str, Any] = {
    "notify.enabled": True,
    "notify.channel": "dingtalk",
    "notify.webhook": "http://127.0.0.1:9/robot",
    "notify.attempts": 2,
    "notify.backoff_seconds": [0, 0],
}
_REJECTED_ERROR = "E_NOTIFY：目标地址被拒绝：回环地址"


def _append_succeeded_run(connection: sqlite3.Connection, key: str) -> str:
    run_id = create_run(connection, key)
    append_run_event(
        connection,
        run_id,
        EventType.RUN_FINISHED,
        {"run_id": run_id, "status": "succeeded", "duration_ms": 1000},
    )
    return run_id


def test_rejected_target_records_failed_row_and_notify_failed(
    connection: sqlite3.Connection,
) -> None:
    """真实渠道打回环目标：拒绝按普通失败落账目与事件，服务继续推进（ADR 0017）。"""
    service = NotifyService(
        connection,
        VirtualClock(NOW),
        data_root=Path("data"),
        options=NotifyOptions(
            settings_reader=lambda: dict(_EGRESS_SETTINGS),
            wait=lambda seconds: None,
        ),
    )
    try:
        run_id = _append_succeeded_run(connection, "notify:egress")
        assert record_outcomes_within(
            service, lambda: _has_failed_record(connection, rows=1, events=1)
        )
        payload = run_event_payloads(connection, EventType.NOTIFY_FAILED)[0]
        assert payload == {
            "run_id": run_id,
            "channel": "dingtalk",
            "error": _REJECTED_ERROR,
            "attempts": 2,
        }
        record = connection.execute(
            "SELECT status, error, attempts FROM notifications WHERE run_id = ?", (run_id,)
        ).fetchone()
        assert str(record["status"]) == "failed"
        assert str(record["error"]) == _REJECTED_ERROR
        assert int(record["attempts"]) == 2
        _append_succeeded_run(connection, "notify:egress-next")
        assert record_outcomes_within(
            service, lambda: _has_failed_record(connection, rows=2, events=2)
        )
    finally:
        service.close()
