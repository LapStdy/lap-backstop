"""凭据判定与出口投影：单一真源的命中口径与三个纯函数（docs/05 密钥行）。"""

from __future__ import annotations

from typing import Any

from storage.repositories.credentials import (
    SECRET_SETTING_KEYS,
    is_credential_key,
    mask_null,
    restore_masked,
    strip_keys,
)

# 键名本身不命中规则、全靠 schema writeOnly 声明的样例字段
WRITE_ONLY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"custom_field": {"type": "string", "writeOnly": True}},
}


def test_five_semantic_keys_are_credentials() -> None:
    assert set(SECRET_SETTING_KEYS) == {
        "api.token",
        "notify.token",
        "notify.webhook",
        "notify.url",
        "notify.heartbeat_url",
    }
    for key in SECRET_SETTING_KEYS:
        assert is_credential_key(key), f"语义清单键 {key} 必须命中"


def test_name_rule_matches_credential_shapes() -> None:
    hits = [
        "token",
        "client_secret",
        "db_password",
        "user_passwd",
        "credentials",
        "authorization",
        "webhook",
        "webhook_label",
        "plugin.api_key",
        "access_key",
        "private_key",
        "secret_key",
        "api_token",
        "access_token",
        "auth_token",
        "bearer_token",
        "openaiApiKey",
        "X-Api-Key",
        "AccessToken",
    ]
    for key in hits:
        assert is_credential_key(key), f"凭据形态键 {key} 必须命中"


def test_name_rule_spares_non_credential_names() -> None:
    misses = [
        "key",
        "keys",
        "keyword",
        "tokenizer",
        "url",
        "path",
        "secretary",
        "api.host",
        "ui.timezone",
        "maa_dir",
        "adb_address",
        "game_package",
        "policy_id",
        "keep_warm_minutes",
    ]
    for key in misses:
        assert not is_credential_key(key), f"非凭据键 {key} 不应命中"


def test_write_only_masks_without_name_match() -> None:
    payload: dict[str, Any] = {"custom_field": "SECRET", "visible": "ok"}

    assert mask_null(payload, WRITE_ONLY_SCHEMA) == {"custom_field": None, "visible": "ok"}
    assert strip_keys(payload, WRITE_ONLY_SCHEMA) == {"visible": "ok"}
    assert not is_credential_key("custom_field")


def test_write_only_declares_inside_nested_objects_and_array_items() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "outer": {
                "type": "object",
                "properties": {"inner": {"type": "string", "writeOnly": True}},
            },
            "rows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"cell": {"type": "string", "writeOnly": True}},
                },
            },
        },
    }
    payload = {"outer": {"inner": "S", "keep": 1}, "rows": [{"cell": "C", "keep": 2}]}

    assert mask_null(payload, schema) == {
        "outer": {"inner": None, "keep": 1},
        "rows": [{"cell": None, "keep": 2}],
    }


def test_write_only_false_cannot_cancel_name_rule_hit() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"token": {"type": "string", "writeOnly": False}},
    }

    assert mask_null({"token": "T"}, schema) == {"token": None}
    assert strip_keys({"token": "T"}, schema) == {}


def test_missing_or_empty_schema_keeps_name_rule_only() -> None:
    payload = {"custom_field": "S", "token": "T", "nested": {"custom_field": "S2"}}
    schemas: list[dict[str, Any] | None] = [None, {}]

    for schema in schemas:
        assert mask_null(payload, schema) == {
            "custom_field": "S",
            "token": None,
            "nested": {"custom_field": "S2"},
        }


def test_mask_null_keeps_shape_order_and_array_length() -> None:
    payload: dict[str, Any] = {
        "b_key": 1,
        "token": "T",
        "rows": [{"api_key": "K", "name": "n"}, "plain", 3, None],
        "nested": {"webhook": "W", "deep": {"url": "u"}},
    }

    masked = mask_null(payload)
    assert list(masked) == ["b_key", "token", "rows", "nested"]
    assert masked["b_key"] == 1
    assert masked["rows"] == [{"api_key": None, "name": "n"}, "plain", 3, None]
    assert masked["nested"] == {"webhook": None, "deep": {"url": "u"}}


def test_strip_keys_removes_hit_keys_at_every_level() -> None:
    payload = {
        "token": "T",
        "stage": "1",
        "nested": {"api_key": "K", "keep": True},
        "rows": [{"token": "T2"}],
    }

    assert strip_keys(payload) == {"stage": "1", "nested": {"keep": True}, "rows": [{}]}


def test_restore_masked_replaces_null_placeholders_from_previous() -> None:
    previous: dict[str, Any] = {
        "token": "REAL",
        "stage": "1",
        "nested": {"api_key": "K2", "host": "old"},
        "rows": [{"token": "A"}],
    }
    masked = mask_null(previous)

    restored = restore_masked(masked, previous)
    assert restored == previous


def test_restore_masked_drops_placeholder_without_previous_value() -> None:
    restored = restore_masked({"token": None, "stage": "1"}, {"stage": "1"})

    assert restored == {"stage": "1"}


def test_restore_masked_keeps_explicit_new_value_and_non_credential_null() -> None:
    previous = {"token": "REAL", "stage": None, "nested": {"api_key": "K2"}}
    payload = {"token": "NEW", "stage": None, "nested": {"api_key": None, "host": None}}

    restored = restore_masked(payload, previous)
    assert restored == {"token": "NEW", "stage": None, "nested": {"api_key": "K2", "host": None}}


def test_restore_masked_restores_semantic_and_rule_keys_in_arrays() -> None:
    previous = {"notify.url": "https://ntfy.sh/t", "rows": [{"token": "A"}, {"token": "B"}]}
    payload = {
        "notify.url": None,
        "rows": [{"token": None}, {"token": None, "name": "b"}, {"token": None}],
    }

    restored = restore_masked(payload, previous)
    # 数组按位还原：位上有旧值则还原，扩位没有旧值则剔除该键
    assert restored == {
        "notify.url": "https://ntfy.sh/t",
        "rows": [{"token": "A"}, {"token": "B", "name": "b"}, {}],
    }
