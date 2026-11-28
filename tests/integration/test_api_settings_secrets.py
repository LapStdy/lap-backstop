"""settings 端点的凭据遮蔽：GET/PUT 应答不回显凭据值（docs/04-契约-接口.md：token 不回显）。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from core.api.app import ApiApp
from core.api.store import TOKEN_KEY, all_settings, put_settings
from core.api.wire import ApiRequest, ApiResponse
from core.clock import VirtualClock
from core.notify.config import resolve_config
from storage import migrate, open_database

NOW = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)
TOKEN = "secret-token"
# settings 出口应遮蔽的凭据键种子：前五个与 SECRET_SETTING_KEYS 一字不差，
# advisor.api_key 由键名规则命中（storage/repositories/credentials.py 的组合段规则）；
# 各键值互不相同，正文子串断言才能定位到具体键。
SECRET_VALUES: dict[str, str] = {
    TOKEN_KEY: TOKEN,
    "notify.token": "SCT-secret-9x",
    "notify.webhook": "https://oapi.dingtalk.com/robot/send?access_token=secret-abc",
    "notify.url": "https://ntfy.sh/topic-secret",
    "notify.heartbeat_url": "https://hc-ping.com/secret-uuid",
    "advisor.api_key": "advisor-secret-9x",
}
PLAIN_KEY = "ui.timezone"
PLAIN_VALUE = "Asia/Shanghai"
# dingtalk 渠道的必填项正好是 webhook：内部读取证明用它走 resolve_config 的真实校验路径
CHANNEL_KEYS: dict[str, Any] = {"notify.enabled": True, "notify.channel": "dingtalk"}
SETTINGS_PATH = "/api/v1/settings"
NEW_TOKEN = "token-1a2b3c"
NEW_WEBHOOK = "https://oapi.dingtalk.com/robot/send?access_token=new-secret"
CANARY = "CANARY-126"
NEW_SECRET = "NEW-126"


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Path]:
    """凭据键与非凭据键都已落库的临时库；api.token 即鉴权 TOKEN。"""
    connection = open_database(tmp_path / "state.db")
    try:
        migrate(connection)
        put_settings(
            connection,
            {**SECRET_VALUES, **CHANNEL_KEYS, PLAIN_KEY: PLAIN_VALUE},
            at=NOW,
        )
    finally:
        connection.close()
    yield tmp_path / "state.db"


@pytest.fixture
def app(database: Path) -> ApiApp:
    return ApiApp(database, clock=VirtualClock(NOW))


def call(app: ApiApp, method: str, path: str, *, token: str = TOKEN) -> ApiResponse:
    headers = {"authorization": f"Bearer {token}"}
    return app.handle(ApiRequest(method=method, path=path, query={}, headers=headers, body=b""))


def write_settings(app: ApiApp, values: dict[str, Any], *, token: str = TOKEN) -> ApiResponse:
    """PUT /settings 的便捷封装：请求体按 JSON 编码。"""
    headers = {"authorization": f"Bearer {token}"}
    body = json.dumps(values).encode("utf-8")
    return app.handle(
        ApiRequest(method="PUT", path=SETTINGS_PATH, query={}, headers=headers, body=body)
    )


def settings_of(response: ApiResponse) -> dict[str, Any]:
    assert response.status == 200
    assert isinstance(response.payload, dict)
    return response.payload["settings"]


def test_get_settings_masks_secret_keys(app: ApiApp) -> None:
    payload = settings_of(call(app, "GET", SETTINGS_PATH))

    for key in SECRET_VALUES:
        assert payload[key] is None, f"凭据键 {key} 只应回键名，值为 null"
    assert payload[PLAIN_KEY] == PLAIN_VALUE


def test_get_settings_body_has_no_secret_substring(app: ApiApp) -> None:
    response = call(app, "GET", SETTINGS_PATH)
    text = json.dumps(response.payload, ensure_ascii=False, sort_keys=True)

    for key, value in SECRET_VALUES.items():
        assert value not in text, f"{key} 的值换任何键名回显都会被这条断言抓住"


def test_put_settings_response_is_masked(app: ApiApp) -> None:
    payload = settings_of(write_settings(app, {TOKEN_KEY: NEW_TOKEN}))
    assert payload[TOKEN_KEY] is None

    again = settings_of(call(app, "GET", SETTINGS_PATH, token=NEW_TOKEN))
    assert again[TOKEN_KEY] is None


def test_new_token_authorizes_after_writeback(app: ApiApp) -> None:
    assert write_settings(app, {TOKEN_KEY: NEW_TOKEN}).status == 200

    old = call(app, "GET", SETTINGS_PATH, token=TOKEN)
    assert old.status == 401
    assert isinstance(old.payload, dict)
    error = old.payload["error"]
    assert isinstance(error, dict)
    assert error["code"] == "E_AUTH"
    assert call(app, "GET", SETTINGS_PATH, token=NEW_TOKEN).status == 200


def test_put_roundtrip_preserves_masked_secret_values(app: ApiApp, database: Path) -> None:
    """GET 结果原样 PUT 回去是安全往返：遮蔽用的 null 不落库，token 保持有效。"""
    snapshot = settings_of(call(app, "GET", SETTINGS_PATH))

    response = write_settings(app, snapshot)
    assert response.status == 200
    # 往返值稳定：回读应答与 GET 快照一致
    assert settings_of(response) == snapshot
    # 原 token 仍然有效（null 没有覆盖落库的 api.token）
    assert call(app, "GET", SETTINGS_PATH, token=TOKEN).status == 200

    connection = open_database(database)
    try:
        raw = all_settings(connection)
    finally:
        connection.close()
    assert raw[TOKEN_KEY] == TOKEN


def test_put_null_non_secret_key_still_written(app: ApiApp, database: Path) -> None:
    """null 语义只对凭据键生效：非凭据键的 null 照常落库。"""
    assert write_settings(app, {PLAIN_KEY: None}).status == 200

    connection = open_database(database)
    try:
        raw = all_settings(connection)
    finally:
        connection.close()
    assert raw[PLAIN_KEY] is None


def test_internal_settings_readers_see_raw_values(app: ApiApp, database: Path) -> None:
    assert write_settings(app, {"notify.webhook": NEW_WEBHOOK}).status == 200

    connection = open_database(database)
    try:
        raw = all_settings(connection)
    finally:
        connection.close()

    assert raw["notify.webhook"] == NEW_WEBHOOK
    # notify 投递的配置解析（core.notify.service 的读取口径）拿到写回后的真实 webhook
    assert resolve_config(raw).webhook == NEW_WEBHOOK
    for key, value in SECRET_VALUES.items():
        if key != "notify.webhook":
            assert raw[key] == value, f"内部读取路径必须拿到 {key} 的真实值"


def seed_rule_matched_key(database: Path) -> None:
    """写入五键清单之外的凭据样键：判定必须由键名规则接住，不能只认五键。"""
    connection = open_database(database)
    try:
        put_settings(connection, {"plugin.api_key": CANARY}, at=NOW)
    finally:
        connection.close()


def test_get_settings_masks_rule_matched_extra_key(app: ApiApp, database: Path) -> None:
    seed_rule_matched_key(database)

    payload = settings_of(call(app, "GET", SETTINGS_PATH))
    text = json.dumps(call(app, "GET", SETTINGS_PATH).payload, ensure_ascii=False, sort_keys=True)

    assert payload["plugin.api_key"] is None, "规则命中键只回键名、值为 null"
    assert CANARY not in text, "应答正文任何位置都不得出现其值"
    assert payload[PLAIN_KEY] == PLAIN_VALUE, "非凭据键原样"
    for key in SECRET_VALUES:
        assert payload[key] is None, "既有五键行为不变"


def test_put_roundtrip_preserves_rule_matched_extra_key(app: ApiApp, database: Path) -> None:
    seed_rule_matched_key(database)
    snapshot = settings_of(call(app, "GET", SETTINGS_PATH))

    response = write_settings(app, snapshot)
    assert response.status == 200

    connection = open_database(database)
    try:
        raw = all_settings(connection)
    finally:
        connection.close()
    assert raw["plugin.api_key"] == CANARY, "GET 应答的 null 占位回写不落库"

    assert write_settings(app, {"plugin.api_key": NEW_SECRET}).status == 200
    connection = open_database(database)
    try:
        raw = all_settings(connection)
    finally:
        connection.close()
    assert raw["plugin.api_key"] == NEW_SECRET, "显式给字符串可覆盖"
