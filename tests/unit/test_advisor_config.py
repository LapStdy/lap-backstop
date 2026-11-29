"""advisor.* 配置解析：缺省关闭、逐键覆盖、非法拒绝点名键、公网判定（docs/08-行为-AI介入.md）。"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import pytest

from contracts import ContractError, ErrorCode
from core.advisor.config import resolve_config
from core.notify.egress import CATEGORY_LABELS, Resolver
from storage.defaults import DEFAULTS
from storage.repositories.credentials import is_credential_key

VALID_REGION: dict[str, int] = {"x": 10, "y": 20, "w": 300, "h": 200}


def _resolving_to(addresses: list[str]) -> Resolver:
    """假解析器：任何域名都解析成给定地址列表，公网判定用它注入。"""

    def resolve(host: str) -> Collection[str]:
        return addresses

    return resolve


def test_defaults_disabled_and_filled() -> None:
    config = resolve_config({})
    defaults = DEFAULTS["advisor"]

    assert not config.enabled
    assert not config.configured
    assert config.base_url == defaults["base_url"] == ""
    assert config.api_key == defaults["api_key"] == ""
    assert config.model == defaults["model"]
    assert config.timeout_ms == defaults["timeout_ms"]
    assert config.max_calls_per_run == defaults["max_calls_per_run"]
    assert config.max_calls_per_day == defaults["max_calls_per_day"]
    assert config.max_cost_per_run == defaults["max_cost_per_run"]
    assert config.max_cost_per_day == defaults["max_cost_per_day"]
    assert config.confidence_min == defaults["confidence_min"]
    assert config.forbidden_regions == ()
    assert config.cache_ttl_hours == defaults["cache_ttl_hours"]


def test_settings_override_each_key() -> None:
    config = resolve_config(
        {
            "advisor.enabled": True,
            "advisor.base_url": "https://api.deepseek.com",
            "advisor.api_key": "sk-secret",
            "advisor.model": "deepseek-flash",
            "advisor.timeout_ms": 30000,
            "advisor.max_calls_per_run": 5,
            "advisor.max_calls_per_day": 20,
            "advisor.max_cost_per_run": 0.5,
            "advisor.max_cost_per_day": 2.0,
            "advisor.confidence_min": 0.8,
            "advisor.forbidden_regions": [VALID_REGION, {"x": 0, "y": 0, "w": 1, "h": 1}],
            "advisor.cache_ttl_hours": 12,
        },
        resolve=_resolving_to(["8.8.8.8"]),
    )

    assert config.enabled
    assert config.configured
    assert config.base_url == "https://api.deepseek.com"
    assert config.api_key == "sk-secret"
    assert config.model == "deepseek-flash"
    assert config.timeout_ms == 30000
    assert config.max_calls_per_run == 5
    assert config.max_calls_per_day == 20
    assert config.max_cost_per_run == 0.5
    assert config.max_cost_per_day == 2.0
    assert config.confidence_min == 0.8
    assert config.forbidden_regions == ((10, 20, 300, 200), (0, 0, 1, 1))
    assert config.cache_ttl_hours == 12


def test_unmentioned_keys_fall_back_to_defaults() -> None:
    config = resolve_config({"advisor.enabled": True})
    defaults = DEFAULTS["advisor"]

    assert config.enabled
    assert not config.configured
    assert config.base_url == defaults["base_url"]
    assert config.api_key == defaults["api_key"]
    assert config.model == defaults["model"]
    assert config.timeout_ms == defaults["timeout_ms"]
    assert config.max_calls_per_run == defaults["max_calls_per_run"]
    assert config.max_calls_per_day == defaults["max_calls_per_day"]
    assert config.max_cost_per_run == defaults["max_cost_per_run"]
    assert config.max_cost_per_day == defaults["max_cost_per_day"]
    assert config.confidence_min == defaults["confidence_min"]
    assert config.forbidden_regions == ()
    assert config.cache_ttl_hours == defaults["cache_ttl_hours"]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("advisor.enabled", "yes"),
        ("advisor.enabled", 1),
        ("advisor.base_url", 123),
        ("advisor.api_key", None),
        ("advisor.model", ["deepseek-flash"]),
        ("advisor.timeout_ms", "20"),
        ("advisor.timeout_ms", 20000.5),
        ("advisor.max_calls_per_run", True),
        ("advisor.max_calls_per_run", 8.0),
        ("advisor.max_calls_per_day", "40"),
        ("advisor.max_cost_per_run", "0.3"),
        ("advisor.max_cost_per_day", True),
        ("advisor.confidence_min", "0.7"),
        ("advisor.cache_ttl_hours", 24.0),
    ],
)
def test_invalid_types_rejected(key: str, value: object) -> None:
    with pytest.raises(ContractError) as excinfo:
        resolve_config({key: value})
    assert excinfo.value.code is ErrorCode.CONFIG_INVALID
    assert key in excinfo.value.message


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("advisor.timeout_ms", 0),
        ("advisor.timeout_ms", 120001),
        ("advisor.max_calls_per_run", 0),
        ("advisor.max_calls_per_run", 101),
        ("advisor.max_calls_per_day", 0),
        ("advisor.max_cost_per_run", -1),
        ("advisor.max_cost_per_run", 1001),
        ("advisor.max_cost_per_day", -0.5),
        ("advisor.confidence_min", 1.5),
        ("advisor.confidence_min", -0.1),
        ("advisor.cache_ttl_hours", 0),
        ("advisor.cache_ttl_hours", 169),
    ],
)
def test_out_of_range_values_rejected(key: str, value: object) -> None:
    with pytest.raises(ContractError) as excinfo:
        resolve_config({key: value})
    assert excinfo.value.code is ErrorCode.CONFIG_INVALID
    assert key in excinfo.value.message


@pytest.mark.parametrize(
    "value",
    [
        "[]",
        {"x": 0},
        [5],
        [{"x": 10, "y": 20, "w": 100}],
        [{"x": 10, "y": 20, "h": 50}],
        [{"x": "10", "y": 20, "w": 100, "h": 50}],
        [{"x": 1.5, "y": 20, "w": 100, "h": 50}],
        [{"x": True, "y": 20, "w": 100, "h": 50}],
        [{"x": -1, "y": 20, "w": 100, "h": 50}],
        [{"x": 10, "y": 20, "w": 0, "h": 50}],
        [{"x": 10, "y": 20, "w": -5, "h": 50}],
        [{"x": 10, "y": 20, "w": 100, "h": 0}],
    ],
)
def test_forbidden_regions_shape_rejected(value: object) -> None:
    with pytest.raises(ContractError) as excinfo:
        resolve_config({"advisor.forbidden_regions": value})
    assert excinfo.value.code is ErrorCode.CONFIG_INVALID
    assert "advisor.forbidden_regions" in excinfo.value.message


def test_forbidden_regions_valid_array_parsed() -> None:
    config = resolve_config({"advisor.forbidden_regions": [VALID_REGION]})

    assert config.forbidden_regions == ((10, 20, 300, 200),)


@pytest.mark.parametrize(
    ("base_url", "category"),
    [
        ("http://127.0.0.1:8080", "loopback"),
        ("http://192.168.1.5:8000", "private"),
        ("https://internal.example.com", "private"),
        ("ftp://api.example.com", "scheme"),
        ("https://user:pass@api.example.com", "userinfo"),
    ],
)
def test_private_base_url_rejected(base_url: str, category: str) -> None:
    with pytest.raises(ContractError) as excinfo:
        resolve_config({"advisor.base_url": base_url}, resolve=_resolving_to(["192.168.1.1"]))

    assert excinfo.value.code is ErrorCode.CONFIG_INVALID
    assert "advisor.base_url" in excinfo.value.message
    assert CATEGORY_LABELS[category] in excinfo.value.message


@pytest.mark.parametrize(
    "base_url",
    [
        "http://[::1",
        "http://[",
        "https://exa\u2100mple.com",
    ],
)
def test_malformed_base_url_rejected(base_url: str) -> None:
    """urlsplit 形态错误（未闭合 IPv6、NFKC 非法字符）与类别拒绝同一契约收口。"""
    with pytest.raises(ContractError) as excinfo:
        resolve_config({"advisor.base_url": base_url}, resolve=_resolving_to(["192.168.1.1"]))

    assert excinfo.value.code is ErrorCode.CONFIG_INVALID
    assert "advisor.base_url" in excinfo.value.message


def test_public_base_url_accepted() -> None:
    config = resolve_config(
        {
            "advisor.base_url": "https://api.deepseek.com",
            "advisor.api_key": "sk-secret",
            "advisor.model": "deepseek-flash",
        },
        resolve=_resolving_to(["8.8.8.8", "1.1.1.1"]),
    )

    assert config.enabled is False
    assert config.configured
    assert config.base_url == "https://api.deepseek.com"


def test_empty_base_url_skips_egress_check() -> None:
    config = resolve_config({"advisor.base_url": ""}, resolve=_resolving_to(["192.168.1.1"]))

    assert config.base_url == ""
    assert not config.configured


def test_enabled_without_credentials_is_not_error() -> None:
    config = resolve_config({"advisor.enabled": True})

    assert config.enabled
    assert not config.configured


def test_advisor_api_key_is_credential_key() -> None:
    assert is_credential_key("advisor.api_key")


def test_resolve_is_pure_and_repeatable() -> None:
    settings: dict[str, Any] = {
        "advisor.enabled": True,
        "advisor.base_url": "https://api.deepseek.com",
        "advisor.api_key": "sk-secret",
        "advisor.model": "deepseek-flash",
        "advisor.forbidden_regions": [VALID_REGION],
        "advisor.timeout_ms": 5000,
    }
    snapshot = dict(settings)

    first = resolve_config(settings, resolve=_resolving_to(["8.8.8.8"]))
    second = resolve_config(settings, resolve=_resolving_to(["8.8.8.8"]))

    assert settings == snapshot, "解析不得修改输入快照"
    assert first == second
    with pytest.raises(ContractError) as excinfo:
        resolve_config({"advisor.timeout_ms": 0})
    assert excinfo.value.code is ErrorCode.CONFIG_INVALID
