"""监听配置取值域：保存期与启动期共用同一判定与文案（docs/04-契约-接口.md 鉴权与网络）。

监听面只允许回环与 tailnet：api.host 收字面 IPv4，api.port 收 0..65535 整数，
api.remote_enabled 收布尔。坏值在 PUT /settings 被整批拒绝；手工改库或旧版本
写入绕过保存期时，serve 启动按同一判定拒启。100.64.0.0/10 的定义点在本模块，
tailscale 探测与 doctor 防火墙核对复用同一网段，不出现第二份定义。
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping

API_HOST_KEY = "api.host"
API_PORT_KEY = "api.port"
REMOTE_ENABLED_KEY = "api.remote_enabled"

LOOPBACK_IPV4_NETWORK = ipaddress.IPv4Network("127.0.0.0/8")
# tailnet 地址的固定网段（docs/07-行为-宿主与运维.md）：只认这段里的 IPv4，局域网与公网地址不监听。
TAILNET_IPV4_NETWORK = ipaddress.IPv4Network("100.64.0.0/10")
_ALLOWED_HOST_NETWORKS = (LOOPBACK_IPV4_NETWORK, TAILNET_IPV4_NETWORK)


def is_allowed_listen_host(value: object) -> bool:
    """api.host 是否落在允许集合：回环或 tailnet 的字面 IPv4；非字符串与空串都算越界。"""
    if not isinstance(value, str) or not value:
        return False
    try:
        address = ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return any(address in network for network in _ALLOWED_HOST_NETWORKS)


def is_valid_listen_port(value: object) -> bool:
    """api.port 是否合法：0..65535 的整数，布尔不算整数。"""
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 65535


def listen_host_problem(value: object) -> str | None:
    """api.host 的坏值文案：键名与允许集合一起给出；合法返回 None。"""
    if is_allowed_listen_host(value):
        return None
    if not isinstance(value, str) or not value:
        return f"{API_HOST_KEY} 必须是非空字符串"
    return f"{API_HOST_KEY} 必须是回环（127.0.0.0/8）或 tailnet（100.64.0.0/10）的字面 IPv4"


def listen_port_problem(value: object) -> str | None:
    """api.port 的坏值文案：键名与合法范围一起给出；合法返回 None。"""
    if is_valid_listen_port(value):
        return None
    return f"{API_PORT_KEY} 必须是 0 到 65535 的整数"


def listen_remote_enabled_problem(value: object) -> str | None:
    """api.remote_enabled 的坏值文案；合法返回 None。"""
    if isinstance(value, bool):
        return None
    return f"{REMOTE_ENABLED_KEY} 必须是布尔值"


def settings_problem(values: Mapping[str, object]) -> str | None:
    """整批配置里监听三键的第一个坏值文案；没有监听键或取值都合法返回 None。

    只看批内出现的键：缺席键按合法处理，缺省值由启动期装配决定。
    """
    judges = (
        (API_HOST_KEY, listen_host_problem),
        (API_PORT_KEY, listen_port_problem),
        (REMOTE_ENABLED_KEY, listen_remote_enabled_problem),
    )
    for key, judge in judges:
        if key in values:
            problem = judge(values[key])
            if problem is not None:
                return problem
    return None


__all__ = [
    "API_HOST_KEY",
    "API_PORT_KEY",
    "LOOPBACK_IPV4_NETWORK",
    "REMOTE_ENABLED_KEY",
    "TAILNET_IPV4_NETWORK",
    "is_allowed_listen_host",
    "is_valid_listen_port",
    "listen_host_problem",
    "listen_port_problem",
    "listen_remote_enabled_problem",
    "settings_problem",
]
