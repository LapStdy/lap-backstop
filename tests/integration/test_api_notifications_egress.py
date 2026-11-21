"""测试端点对被拒出站目标的应答：200、E_NOTIFY、不回显目标地址、不写通知事件。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from core.api.app import ApiApp
from core.api.store import TOKEN_KEY, put_settings
from core.api.wire import ApiRequest, ApiResponse
from core.clock import VirtualClock
from core.logging import JsonLineLogger
from storage import migrate, open_database
from tests.notify_support import NOW

TOKEN = "secret-token"
TEST_PATH = "/api/v1/notifications/test"
WEBHOOK = "http://127.0.0.1:9/robot"
SETTINGS: dict[str, Any] = {
    "notify.enabled": True,
    "notify.channel": "dingtalk",
    "notify.webhook": WEBHOOK,
}


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Path]:
    connection = open_database(tmp_path / "state.db")
    try:
        migrate(connection)
        put_settings(connection, {TOKEN_KEY: TOKEN}, at=NOW)
    finally:
        connection.close()
    yield tmp_path / "state.db"


@pytest.fixture
def log_path(tmp_path: Path) -> Path:
    return tmp_path / "logs" / "core.jsonl"


@pytest.fixture
def app(database: Path, log_path: Path) -> ApiApp:
    return ApiApp(
        database,
        clock=VirtualClock(NOW),
        log=JsonLineLogger(log_path, clock=VirtualClock(NOW)),
    )


def call(app: ApiApp, method: str, path: str) -> ApiResponse:
    headers = {"authorization": f"Bearer {TOKEN}"}
    return app.handle(ApiRequest(method=method, path=path, query={}, headers=headers, body=b""))


def payload_of(response: ApiResponse) -> dict[str, Any]:
    assert isinstance(response.payload, dict)
    return response.payload


def write_settings(database: Path, values: dict[str, Any]) -> None:
    """从独立连接写入 settings；API 每请求现开连接，写后即可见。"""
    connection = open_database(database)
    try:
        put_settings(connection, values, at=NOW)
    finally:
        connection.close()


def notify_event_rows(database: Path) -> list[tuple[str, str]]:
    """两张事件表里 notify 投递簿记的落点清单（表名, 事件标识）。"""
    rows: list[tuple[str, str]] = []
    connection = open_database(database)
    try:
        for row in connection.execute(
            "SELECT type FROM run_events WHERE type IN ('notify.sent', 'notify.failed')"
        ):
            rows.append(("run_events", str(row["type"])))
        for row in connection.execute(
            "SELECT payload FROM events_global WHERE type = 'core.event'"
        ):
            payload = json.loads(str(row["payload"]))
            if payload.get("event") in ("notify.sent", "notify.failed"):
                rows.append(("events_global", str(payload["event"])))
    finally:
        connection.close()
    return rows


def test_test_endpoint_reports_rejected_target(app: ApiApp, database: Path, log_path: Path) -> None:
    write_settings(database, SETTINGS)

    response = call(app, "POST", TEST_PATH)

    assert response.status == 200
    payload = payload_of(response)
    assert payload["ok"] is False
    assert payload["error_code"] == "E_NOTIFY"
    assert str(payload["detail"]).startswith("目标地址被拒绝：")
    assert notify_event_rows(database) == []
    rendered = json.dumps(response.payload, ensure_ascii=False)
    assert WEBHOOK not in rendered
    logs = log_path.read_text(encoding="utf-8")
    assert WEBHOOK not in logs
