"""监听配置取值域：api.host / api.port / api.remote_enabled 的判定与文案
（docs/04-契约-接口.md 鉴权与网络）。"""

from __future__ import annotations

import pytest

from core.listen_policy import (
    API_HOST_KEY,
    API_PORT_KEY,
    REMOTE_ENABLED_KEY,
    is_allowed_listen_host,
    is_valid_listen_port,
    settings_problem,
)


@pytest.mark.parametrize(
    "value",
    ["0.0.0.0", "::", "localhost", "192.168.1.9", "203.0.113.7", "", None, 123, True],
)
def test_is_allowed_listen_host_rejects_out_of_policy(value: object) -> None:
    """非回环非 tailnet 的字面值与类型不符值都算越界。"""
    assert is_allowed_listen_host(value) is False


@pytest.mark.parametrize("value", ["127.0.0.1", "127.0.0.2", "100.64.0.5"])
def test_is_allowed_listen_host_accepts_loopback_and_tailnet(value: object) -> None:
    assert is_allowed_listen_host(value) is True


@pytest.mark.parametrize("value", ["oops", 70000, True, False, None, -1, 65536, "8787"])
def test_is_valid_listen_port_rejects_bad_values(value: object) -> None:
    assert is_valid_listen_port(value) is False


def test_is_valid_listen_port_accepts_zero_to_max() -> None:
    assert is_valid_listen_port(0) is True
    assert is_valid_listen_port(65535) is True


def test_listen_host_problem_names_key_and_allowed_networks() -> None:
    problem = settings_problem({API_HOST_KEY: "192.168.1.9"})
    assert problem is not None
    assert "api.host" in problem
    assert "127.0.0.0/8" in problem
    assert "100.64.0.0/10" in problem
    assert "192.168.1.9" not in problem


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({API_HOST_KEY: "0.0.0.0", "notify.channel": "dingtalk"}, "api.host"),
        ({API_PORT_KEY: 70000}, "api.port"),
        ({API_PORT_KEY: True}, "api.port"),
        ({REMOTE_ENABLED_KEY: "yes"}, "api.remote_enabled"),
        ({API_HOST_KEY: "127.0.0.2", API_PORT_KEY: 0, REMOTE_ENABLED_KEY: True}, None),
        ({"notify.channel": "dingtalk"}, None),
        ({}, None),
    ],
)
def test_settings_problem_reports_first_bad_listen_key(
    values: dict[str, object], expected: str | None
) -> None:
    problem = settings_problem(values)
    if expected is None:
        assert problem is None
    else:
        assert problem is not None and expected in problem
