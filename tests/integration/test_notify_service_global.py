"""通知服务的全局事件映射：看门狗停手、自动登录自检与 Tailscale 未运行。

这些事件都没有运行归属，簿记走 core.event；fixtures（connection、stub、
service_factory）与运行内事件映射的用例同源，见 tests/integration/conftest.py。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from contracts import EventType, NotificationLevel
from core.hostops.serve import AUTOLOGON_CHECKED_EVENT
from core.hostops.tailscale import TAILSCALE_DOWN_EVENT
from core.hostops.watchdog import WATCHDOG_GAVE_UP_EVENT
from tests.notify_support import (
    append_global_event,
    core_events,
    record_outcomes_within,
    run_event_payloads,
)


def test_watchdog_gave_up_notifies_without_run(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    service = service_factory()
    append_global_event(
        connection,
        EventType.HOST_EVENT,
        {
            "event": WATCHDOG_GAVE_UP_EVENT,
            "detail": "30 分钟内 3 次验收失败",
            "failed_count": 3,
            "last_failure_at": "2026-10-25T07:50:00+00:00",
            "heartbeat": {"pid": 4242},
            "log_tail": ["first line"],
        },
    )
    service.poll()
    assert stub.delivered.wait(2.0)
    notification = stub.sent[0]
    assert notification.level is NotificationLevel.ERROR
    assert notification.title == "看门狗停手"
    assert "30 分钟内 3 次验收失败" in notification.body
    # 正文只取 detail，四个证据字段留在事件 payload 里，不进通知正文
    assert "first line" not in notification.body
    assert record_outcomes_within(service, lambda: len(core_events(connection, "notify.sent")) == 1)
    assert core_events(connection, "notify.sent")[0]["payload"]["channel"] == "serverchan"
    assert run_event_payloads(connection, EventType.NOTIFY_SENT) == []


def test_autologon_failure_notifies_as_warn(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    service = service_factory()
    append_global_event(
        connection,
        EventType.HOST_EVENT,
        {
            "event": AUTOLOGON_CHECKED_EVENT,
            "detail": "AutoAdminLogon=0，DefaultUserName=；重启后会停在登录界面",
            "ok": False,
        },
    )
    service.poll()
    assert stub.delivered.wait(2.0)
    notification = stub.sent[0]
    assert notification.level is NotificationLevel.WARN
    assert notification.title == "自动登录自检未通过"
    assert "AutoAdminLogon=0" in notification.body
    assert record_outcomes_within(service, lambda: len(core_events(connection, "notify.sent")) == 1)
    assert run_event_payloads(connection, EventType.NOTIFY_SENT) == []


def test_autologon_success_is_silent(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    service = service_factory()
    append_global_event(
        connection,
        EventType.HOST_EVENT,
        {
            "event": AUTOLOGON_CHECKED_EVENT,
            "detail": "AutoAdminLogon=1，DefaultUserName=backstop",
            "ok": True,
        },
    )
    service.poll()
    service.poll()
    assert stub.sent == []


def test_tailscale_down_notifies_without_run(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    service = service_factory()
    append_global_event(
        connection,
        EventType.HOST_EVENT,
        {"event": TAILSCALE_DOWN_EVENT, "detail": "NeedsLogin"},
    )
    service.poll()
    assert stub.delivered.wait(2.0)
    notification = stub.sent[0]
    assert notification.level is NotificationLevel.WARN
    assert notification.title == "Tailscale 未运行"
    assert "NeedsLogin" in notification.body
    assert record_outcomes_within(service, lambda: len(core_events(connection, "notify.sent")) == 1)
    assert run_event_payloads(connection, EventType.NOTIFY_SENT) == []


def test_tailscale_down_is_silent_when_channel_disabled(
    connection: sqlite3.Connection,
    stub: Any,
    service_factory: Callable[..., Any],
) -> None:
    service = service_factory(settings={"notify.enabled": False})
    append_global_event(
        connection,
        EventType.HOST_EVENT,
        {"event": TAILSCALE_DOWN_EVENT, "detail": "Stopped"},
    )
    service.poll()
    assert stub.sent == []
