"""调度端点输入边界：越界分钟数、巨大整数与非有限 JSON 的 400 拒绝
（docs/04-契约-接口.md POST /schedules）。

三类输入的崩核点都在 serve 循环的 ``supervisor.tick``：用例在进程内装配同一
循环路径（ServeLoop + 真实 Supervisor），断言「入口拒绝后循环完整跑完有界轮次」，
也不受机器级单实例互斥体被并行会话持有的影响；GET /settings 的可解析性按传输层
唯一序列化点 ``encode_json`` 的输出字节严格解析。进程内直调用例补同一端点其余
越界字段的 400 映射。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.api.app import ApiApp
from core.api.store import TOKEN_KEY, put_settings
from core.api.wire import ApiRequest, ApiResponse, encode_json
from core.clock import VirtualClock
from core.hostops.serve import HeartbeatWriter, ServeLoop, ServeLoopParts, ServeOptions
from core.jobs.run_service import JobRunService
from core.plugins.registry import PluginRegistry
from core.supervisor import Supervisor
from storage import migrate, open_database

NOW = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
TOKEN = "card108-token"
TEMPLATE_ID = "template-1"
MINIMAL = {"name": "边界复检", "kind": "cron", "expr": "0 4 * * *", "job_template_id": TEMPLATE_ID}


@dataclass(frozen=True, slots=True)
class Runtime:
    """进程内运行时：API 应用与 serve 循环共用同一文件库与虚拟时钟。"""

    app: ApiApp
    connection: sqlite3.Connection
    clock: VirtualClock
    data_root: Path

    def loop(self, max_ticks: int = 3) -> int:
        """装配真实 Supervisor 的 serve 循环，跑有界轮次并返回退出码。"""
        loop = ServeLoop(
            ServeLoopParts(
                Supervisor(self.connection, self.clock, PluginRegistry(), data_root=self.data_root),
                JobRunService(self.connection, self.clock),
                HeartbeatWriter(
                    path=self.data_root / "run" / "heartbeat.json",
                    started_at=NOW,
                    pid=1,
                    version="dev",
                ),
                ServeOptions(clock=self.clock, max_ticks=max_ticks, tick_interval_seconds=0.0),
            )
        )
        return loop.run()


@pytest.fixture
def runtime(tmp_path: Path) -> Iterator[Runtime]:
    """同一文件库上装配 API 应用与循环用的长连接。"""
    database = tmp_path / "backstop.sqlite"
    clock = VirtualClock(NOW)
    connection = open_database(database)
    migrate(connection)
    put_settings(connection, {TOKEN_KEY: TOKEN}, at=NOW)
    connection.execute(
        "INSERT INTO job_templates (id, name, plugin_id, environment_id, "
        "config_schema_version, verification_policy, recovery_policy, enabled, "
        "created_at, updated_at) VALUES (?, '日常', 'fake', 'env-1', '1', '{}', "
        "'{}', 1, ?, ?)",
        (TEMPLATE_ID, NOW.isoformat(), NOW.isoformat()),
    )
    connection.commit()
    try:
        yield Runtime(
            app=ApiApp(database, clock=clock),
            connection=connection,
            clock=clock,
            data_root=tmp_path,
        )
    finally:
        connection.close()


def _reject_non_finite(literal: str) -> float:
    raise ValueError(f"非有限 JSON 数值：{literal}")


def strict_loads(raw: bytes) -> Any:
    """按 JSON 规范严格解析；json.loads 默认会放行 NaN/Infinity 词法。"""
    return json.loads(raw.decode("utf-8"), parse_constant=_reject_non_finite)


@dataclass(frozen=True, slots=True)
class CallOptions:
    """call 的可选请求要素：JSON 体。"""

    body: dict[str, Any] | None = None


_DEFAULT_CALL_OPTIONS = CallOptions()


def call(
    runtime: Runtime,
    method: str,
    path: str,
    options: CallOptions = _DEFAULT_CALL_OPTIONS,
) -> ApiResponse:
    """进程内直调 API 应用；JSON 体由 dict 编码。"""
    payload = b"" if options.body is None else json.dumps(options.body).encode("utf-8")
    return _call_raw(runtime.app, method, path, payload)


def _call_raw(app: ApiApp, method: str, path: str, payload: bytes) -> ApiResponse:
    """进程内直调 API 应用；请求体按原样字节送达。"""
    headers = {"authorization": f"Bearer {TOKEN}"}
    return app.handle(ApiRequest(method, path, {}, headers, payload))


def body_of(response: ApiResponse) -> dict[str, Any]:
    assert isinstance(response.payload, dict)
    return response.payload


def response_code(response: ApiResponse) -> str:
    body = body_of(response)
    assert isinstance(body["error"], dict)
    return str(body["error"]["code"])


def test_zero_deadline_minutes_rejected(runtime: Runtime) -> None:
    """deadline_minutes=0 会让扫描线程崩核：入口必须 400，循环此后完整跑完。"""
    body = {**MINIMAL, "deadline_minutes": 0, "window_minutes": 0}
    response = call(runtime, "POST", "/api/v1/schedules", CallOptions(body=body))
    assert response.status == 400
    assert response_code(response) == "E_BAD_REQUEST"
    assert runtime.loop() == 0


def test_huge_deadline_minutes_rejected(runtime: Runtime) -> None:
    """10**15 分钟在建运行时溢出 C 整型崩核：入口必须 400，不落库，循环完整跑完。"""
    body = {**MINIMAL, "deadline_minutes": 10**15}
    response = call(runtime, "POST", "/api/v1/schedules", CallOptions(body=body))
    assert response.status == 400
    assert response_code(response) == "E_BAD_REQUEST"
    listing = call(runtime, "GET", "/api/v1/schedules")
    assert body_of(listing)["schedules"] == []
    assert runtime.loop() == 0


def test_non_finite_json_body_rejected(runtime: Runtime) -> None:
    """NaN 落库会让 GET /settings 回放非法 JSON：解码层必须 400 拒收非有限数。"""
    response = _call_raw(runtime.app, "PUT", "/api/v1/settings", b'{"repro.probe": NaN}')
    assert response.status == 400
    assert response_code(response) == "E_BAD_REQUEST"
    settings = call(runtime, "GET", "/api/v1/settings")
    parsed = strict_loads(encode_json(settings.payload))
    assert isinstance(parsed["settings"], dict)
    assert "repro.probe" not in parsed["settings"]


def test_interval_expr_over_limit_rejected(runtime: Runtime) -> None:
    """interval 的 every_minutes 同样进 timedelta：超过上限按 400 拒绝。"""
    response = call(
        runtime,
        "POST",
        "/api/v1/schedules",
        CallOptions(body={**MINIMAL, "kind": "interval", "expr": 525_601}),
    )
    assert response.status == 400
    assert response_code(response) == "E_BAD_REQUEST"


def test_priority_out_of_range_rejected(runtime: Runtime) -> None:
    """priority 落 SQLite INTEGER：超出 32 位有符号整型范围按 400 拒绝。"""
    too_big = call(
        runtime, "POST", "/api/v1/schedules", CallOptions(body={**MINIMAL, "priority": 2**31})
    )
    assert too_big.status == 400
    assert response_code(too_big) == "E_BAD_REQUEST"
    too_small = call(
        runtime,
        "POST",
        "/api/v1/schedules",
        CallOptions(body={**MINIMAL, "priority": -(2**31) - 1}),
    )
    assert too_small.status == 400
    assert response_code(too_small) == "E_BAD_REQUEST"


def test_put_out_of_range_minutes_rejected_and_row_kept(runtime: Runtime) -> None:
    """PUT 与 POST 共用同一套字段校验；拒绝后原行保持不变。"""
    created = call(runtime, "POST", "/api/v1/schedules", CallOptions(body=MINIMAL))
    assert created.status == 201
    schedule_id = str(body_of(created)["schedule"]["id"])
    rejected = call(
        runtime,
        "PUT",
        f"/api/v1/schedules/{schedule_id}",
        CallOptions(body={"deadline_minutes": 10**15}),
    )
    assert rejected.status == 400
    assert response_code(rejected) == "E_BAD_REQUEST"
    detail = call(runtime, "GET", f"/api/v1/schedules/{schedule_id}")
    assert detail.status == 200
    assert body_of(detail)["schedule"]["deadline_minutes"] == 180


def test_schedule_name_over_limit_returns_bad_request(runtime: Runtime) -> None:
    """调度名超 200 字符：400 E_BAD_REQUEST，消息含字段与上限；不落库。"""
    response = call(
        runtime, "POST", "/api/v1/schedules", CallOptions(body={**MINIMAL, "name": "名" * 500})
    )
    assert response.status == 400
    assert response_code(response) == "E_BAD_REQUEST"
    message = body_of(response)["error"]["message"]
    assert "name" in str(message)
    assert "200" in str(message)
    listing = call(runtime, "GET", "/api/v1/schedules")
    assert body_of(listing)["schedules"] == []


def test_interval_preheat_must_be_less_than_interval(runtime: Runtime) -> None:
    """interval 的预热窗口不得覆盖下一个发生点：preheat_minutes >= expr 拒绝保存。"""
    rejected = call(
        runtime,
        "POST",
        "/api/v1/schedules",
        CallOptions(body={**MINIMAL, "kind": "interval", "expr": 60, "preheat_minutes": 60}),
    )
    assert rejected.status == 400
    assert response_code(rejected) == "E_CONFIG"
    assert "preheat_minutes" in str(body_of(rejected)["error"]["message"])
    listing = call(runtime, "GET", "/api/v1/schedules")
    assert body_of(listing)["schedules"] == []
    accepted = call(
        runtime,
        "POST",
        "/api/v1/schedules",
        CallOptions(body={**MINIMAL, "kind": "interval", "expr": 60, "preheat_minutes": 59}),
    )
    assert accepted.status == 201
    schedule_id = str(body_of(accepted)["schedule"]["id"])
    put_rejected = call(
        runtime,
        "PUT",
        f"/api/v1/schedules/{schedule_id}",
        CallOptions(body={"preheat_minutes": 60}),
    )
    assert put_rejected.status == 400
    assert response_code(put_rejected) == "E_CONFIG"
    detail = call(runtime, "GET", f"/api/v1/schedules/{schedule_id}")
    assert body_of(detail)["schedule"]["preheat_minutes"] == 59


def test_put_rejected_keeps_next_run(runtime: Runtime) -> None:
    """保存校验被拒的编辑不留半写状态：字段、next_run_at 与 ETag 全不变。"""
    created = call(
        runtime,
        "POST",
        "/api/v1/schedules",
        CallOptions(body={**MINIMAL, "kind": "interval", "expr": 60, "preheat_minutes": 10}),
    )
    schedule_id = str(body_of(created)["schedule"]["id"])
    runtime.connection.execute(
        "UPDATE schedules SET next_run_at = ? WHERE id = ?",
        ((NOW + timedelta(hours=1)).isoformat(), schedule_id),
    )
    runtime.connection.commit()
    before = call(runtime, "GET", f"/api/v1/schedules/{schedule_id}")
    rejected = call(
        runtime,
        "PUT",
        f"/api/v1/schedules/{schedule_id}",
        CallOptions(body={"preheat_minutes": 60}),
    )
    assert rejected.status == 400
    assert response_code(rejected) == "E_CONFIG"
    after = call(runtime, "GET", f"/api/v1/schedules/{schedule_id}")
    assert body_of(after)["schedule"] == body_of(before)["schedule"]
    assert after.etag == before.etag
