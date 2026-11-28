"""导出端点：zip 条目、密钥不入包、文件名与错误口径（docs/04-契约-接口.md GET /export）。"""

from __future__ import annotations

import io
import json
import re
import sqlite3
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from core.api.app import ApiApp
from core.api.store import TOKEN_KEY, put_settings
from core.api.wire import ApiRequest, ApiResponse
from core.clock import VirtualClock
from storage import migrate, open_database

NOW = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
TOKEN = "secret-token"
NOTIFY_TOKEN = "SCT-secret-9x"
NOTIFY_URL = "https://ntfy.sh/topic-secret"
HEARTBEAT_URL = "https://hc-ping.com/secret-uuid"
ADVISOR_API_KEY = "advisor-secret-9x"
CANARY = "CANARY-126"
CANARY_NESTED = "K2-126"
EXPORT_PATH = "/api/v1/export"
FILENAME_PATTERN = r"lap-backstop-export-\d{8}-\d{6}\.zip"
ENTRY_NAMES = frozenset(
    {"settings.json", "plugins.json", "job-templates.json", "schedules.json", "runs.json"}
)
RUN_SUMMARY_FIELDS = frozenset(
    {
        "id",
        "template_id",
        "schedule_id",
        "scheduled_at",
        "created_at",
        "state",
        "started_at",
        "finished_at",
        "verdict_id",
        "error_code",
    }
)


def _seed_settings(connection: sqlite3.Connection) -> None:
    """写导出口径的设置行：凭据键都在库里，由导出负责过滤。"""
    put_settings(
        connection,
        {
            TOKEN_KEY: TOKEN,
            "notify.token": NOTIFY_TOKEN,
            "notify.url": NOTIFY_URL,
            "notify.heartbeat_url": HEARTBEAT_URL,
            "advisor.api_key": ADVISOR_API_KEY,
            "api.host": "127.0.0.1",
        },
        at=NOW,
    )


def _seed_plugin(connection: sqlite3.Connection) -> None:
    """导出条目 plugins.json 的一行：maa 6.20.1，启用。"""
    connection.execute(
        "INSERT INTO plugins (id, name, version, api_version, capabilities, "
        "config_schema, error_map, requirements, enabled, installed_at) VALUES "
        "('maa', 'MAA', '6.20.1', 1, '[]', '{}', '{}', '{}', 1, ?)",
        (NOW.isoformat(),),
    )


def _seed_template(connection: sqlite3.Connection) -> None:
    """导出条目 job-templates.json 的一行：日常，挂在 maa 与 env-1 上。"""
    connection.execute(
        "INSERT INTO job_templates (id, name, plugin_id, environment_id, "
        "config_schema_version, verification_policy, recovery_policy, enabled, "
        "created_at, updated_at) VALUES (?, '日常', 'maa', 'env-1', '1', '{}', "
        "'{}', 1, ?, ?)",
        ("template-1", NOW.isoformat(), NOW.isoformat()),
    )


def _seed_schedule(connection: sqlite3.Connection) -> None:
    """导出条目 schedules.json 的一行：每晨 cron，挂在 template-1 上。"""
    connection.execute(
        "INSERT INTO schedules (id, name, kind, expr, at, timezone, catch_up, "
        "window_minutes, coalesce, priority, deadline_minutes, preheat_minutes, "
        "keep_warm_minutes, job_template_id, enabled, next_run_at, created_at, "
        "updated_at) VALUES (?, '每晨', 'cron', '0 8 * * *', NULL, "
        "'Asia/Shanghai', 'run_once', 10, 1, 0, 60, 15, 0, 'template-1', 1, "
        "NULL, ?, ?)",
        ("schedule-1", NOW.isoformat(), NOW.isoformat()),
    )


def _seed_run(connection: sqlite3.Connection) -> None:
    """导出条目 runs.json 的一行：run-1，succeeded，带幂等键。"""
    connection.execute(
        "INSERT INTO job_runs (id, template_id, schedule_id, scheduled_at, "
        "created_at, idempotency_key, state, attempt, priority, deadline_at, "
        "started_at, finished_at, verdict_id, error_code, detail) VALUES "
        "('run-1', 'template-1', 'schedule-1', ?, ?, 'seed-export-1', "
        "'succeeded', 1, 0, NULL, ?, ?, NULL, NULL, '{}')",
        (
            NOW.isoformat(),
            NOW.isoformat(),
            NOW.isoformat(),
            NOW.isoformat(),
        ),
    )


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Path]:
    """导出种子库：migrate 后五张表各一行，覆盖全部导出条目。"""
    connection = open_database(tmp_path / "state.db")
    try:
        migrate(connection)
        _seed_settings(connection)
        _seed_plugin(connection)
        _seed_template(connection)
        _seed_schedule(connection)
        _seed_run(connection)
    finally:
        connection.close()
    yield tmp_path / "state.db"


@pytest.fixture
def app(database: Path) -> ApiApp:
    return ApiApp(database, clock=VirtualClock(NOW))


def call(app: ApiApp, method: str, path: str, *, token: str | None = TOKEN) -> ApiResponse:
    headers = {} if token is None else {"authorization": f"Bearer {token}"}
    return app.handle(ApiRequest(method=method, path=path, query={}, headers=headers, body=b""))


def entries_of(response: ApiResponse) -> dict[str, Any]:
    """按条目名解开导出 zip 的 JSON 载荷。"""
    assert response.binary is not None
    with zipfile.ZipFile(io.BytesIO(response.binary.data)) as archive:
        assert set(archive.namelist()) == set(ENTRY_NAMES)
        return {name: json.loads(archive.read(name).decode("utf-8")) for name in archive.namelist()}


def _zip_entries(response: ApiResponse, label: str) -> dict[str, bytes]:
    """把导出包按条目名解成解压后的字节；包打不开即判失败并给出侧别。"""
    assert response.binary is not None, f"{label}导出没有二进制正文"
    try:
        with zipfile.ZipFile(io.BytesIO(response.binary.data)) as archive:
            return {name: archive.read(name) for name in archive.namelist()}
    except zipfile.BadZipFile as error:
        raise AssertionError(f"{label}导出不是合法 zip：{error}") from error


def error_of(response: ApiResponse) -> dict[str, Any]:
    assert isinstance(response.payload, dict)
    error = response.payload["error"]
    assert isinstance(error, dict)
    return error


def test_export_returns_zip_with_documented_entries(app: ApiApp) -> None:
    response = call(app, "GET", EXPORT_PATH)

    assert response.status == 200
    assert response.binary is not None
    assert response.binary.content_type == "application/zip"
    assert response.binary.data.startswith(b"PK")
    filename = response.binary.filename
    assert filename is not None
    assert re.fullmatch(FILENAME_PATTERN, filename)


def test_export_entries_carry_seed_content(app: ApiApp) -> None:
    entries = entries_of(call(app, "GET", EXPORT_PATH))

    # settings 条目与 JSON 文件导出同一收集器：value 是落库 JSON 原文
    assert entries["settings.json"]["values"] == {"api.host": '"127.0.0.1"'}
    assert entries["plugins.json"]["plugins"] == [
        {"id": "maa", "version": "6.20.1", "enabled": True}
    ]
    assert [row["id"] for row in entries["job-templates.json"]["job_templates"]] == ["template-1"]
    assert [row["id"] for row in entries["schedules.json"]["schedules"]] == ["schedule-1"]
    runs = entries["runs.json"]["runs"]
    assert len(runs) == 1
    assert runs[0]["id"] == "run-1"
    assert runs[0]["state"] == "succeeded"
    # 摘要条目只带运行行字段，不带事件流
    assert set(runs[0]) == RUN_SUMMARY_FIELDS


def test_export_hides_token_and_credentials(app: ApiApp) -> None:
    response = call(app, "GET", EXPORT_PATH)

    entries = entries_of(response)
    assert TOKEN_KEY not in entries["settings.json"]["values"]
    assert "notify.token" not in entries["settings.json"]["values"]
    # ntfy 主题地址等同凭据，一并过滤
    assert "notify.url" not in entries["settings.json"]["values"]
    # dead-man 的 ping 地址同样即凭据，不入导出
    assert "notify.heartbeat_url" not in entries["settings.json"]["values"]
    # advisor 的模型密钥由键名规则命中，同样不入包
    assert "advisor.api_key" not in entries["settings.json"]["values"]
    assert response.binary is not None
    assert HEARTBEAT_URL.encode("utf-8") not in response.binary.data
    assert TOKEN.encode("utf-8") not in response.binary.data
    assert NOTIFY_TOKEN.encode("utf-8") not in response.binary.data
    assert NOTIFY_URL.encode("utf-8") not in response.binary.data
    assert ADVISOR_API_KEY.encode("utf-8") not in response.binary.data


def test_export_twice_returns_valid_zips(app: ApiApp) -> None:
    first = call(app, "GET", EXPORT_PATH)
    second = call(app, "GET", EXPORT_PATH)

    assert first.status == 200 and second.status == 200
    # 压缩字节与 zip 元数据（条目时间戳）随导出时刻变化，不代表导出内容；
    # 两次导出各是合法 zip、条目名与解压后的内容一致即等价（docs/04-契约-接口.md 资源与导出）。
    first_entries = _zip_entries(first, "第一次")
    second_entries = _zip_entries(second, "第二次")
    only_first = sorted(set(first_entries) - set(second_entries))
    only_second = sorted(set(second_entries) - set(first_entries))
    assert not only_first and not only_second, (
        f"两次导出的条目名不同：第一次多 {only_first}，第二次多 {only_second}"
    )
    assert set(first_entries) == set(ENTRY_NAMES), f"导出条目不是文档口径：{sorted(first_entries)}"
    different = sorted(
        name for name in first_entries if first_entries[name] != second_entries[name]
    )
    assert not different, f"两次导出的解压内容不同：{different}"


def test_export_requires_token(app: ApiApp) -> None:
    missing = call(app, "GET", EXPORT_PATH, token=None)
    wrong = call(app, "GET", EXPORT_PATH, token="wrong")

    assert missing.status == 401
    assert wrong.status == 401
    assert error_of(wrong)["code"] == "E_AUTH"


def test_export_database_failure_maps_to_500(app: ApiApp, database: Path) -> None:
    connection = open_database(database)
    try:
        connection.execute("DROP TABLE job_runs")
    finally:
        connection.close()

    response = call(app, "GET", EXPORT_PATH)

    assert response.status == 500
    assert error_of(response)["code"] == "E_STORAGE"
    assert "数据库" in error_of(response)["message"]


def test_export_strips_template_config_credentials(app: ApiApp, database: Path) -> None:
    connection = open_database(database)
    try:
        connection.execute(
            "INSERT INTO job_templates (id, name, plugin_id, environment_id, config, "
            "config_schema_version, verification_policy, recovery_policy, enabled, "
            "created_at, updated_at) VALUES (?, '凭据模板', 'maa', 'env-1', ?, '1', "
            "'{}', '{}', 1, ?, ?)",
            (
                "template-secret",
                json.dumps({"token": CANARY, "stage": "1-7", "nested": {"api_key": CANARY_NESTED}}),
                NOW.isoformat(),
                NOW.isoformat(),
            ),
        )
    finally:
        connection.close()

    entries = entries_of(call(app, "GET", EXPORT_PATH))
    rows = entries["job-templates.json"]["job_templates"]
    row = next(item for item in rows if item["id"] == "template-secret")

    assert "token" not in row["config"], "凭据键整键剔除"
    assert "api_key" not in row["config"]["nested"]
    assert row["config"]["stage"] == "1-7", "非凭据键仍在"
    response = call(app, "GET", EXPORT_PATH)
    assert response.binary is not None
    assert CANARY.encode("utf-8") not in response.binary.data
    assert CANARY_NESTED.encode("utf-8") not in response.binary.data


def test_export_hides_rule_matched_setting_keys(app: ApiApp, database: Path) -> None:
    connection = open_database(database)
    try:
        put_settings(connection, {"plugin.api_key": CANARY}, at=NOW)
    finally:
        connection.close()

    entries = entries_of(call(app, "GET", EXPORT_PATH))

    assert "plugin.api_key" not in entries["settings.json"]["values"], "规则命中键不入包"
    assert entries["settings.json"]["values"]["api.host"] == '"127.0.0.1"'
    response = call(app, "GET", EXPORT_PATH)
    assert response.binary is not None
    assert CANARY.encode("utf-8") not in response.binary.data
