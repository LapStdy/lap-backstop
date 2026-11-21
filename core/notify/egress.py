"""通知出站目标的地址类别判定：只允许公网地址（docs/05 隔离、ADR 0017）。

判定在建立连接前进行：http(s) 形态、字面量地址类别与域名解析结果都查；
命中回环、私网、链路本地、CGNAT、ULA、未指定、组播或保留段的任何一类
都以同一失败形态拒绝。解析失败不算策略拒绝，交给既有网络失败路径收口。
"""

from __future__ import annotations

import ipaddress
import socket
import urllib.parse
from collections.abc import Callable, Collection
from typing import Final

Resolver = Callable[[str], Collection[str]]

_ALLOWED_SCHEMES: Final[tuple[str, ...]] = ("http", "https")

# 非公网地址类别表：先于 is_global 兜底判定，卡面点名的类别码与语义不随标准库漂移。
_V4_REJECTED: Final[tuple[tuple[str, ipaddress.IPv4Network], ...]] = (
    ("unspecified", ipaddress.IPv4Network("0.0.0.0/8")),
    ("loopback", ipaddress.IPv4Network("127.0.0.0/8")),
    ("private", ipaddress.IPv4Network("10.0.0.0/8")),
    ("cgnat", ipaddress.IPv4Network("100.64.0.0/10")),
    ("link_local", ipaddress.IPv4Network("169.254.0.0/16")),
    ("private", ipaddress.IPv4Network("172.16.0.0/12")),
    ("private", ipaddress.IPv4Network("192.168.0.0/16")),
    ("multicast", ipaddress.IPv4Network("224.0.0.0/4")),
)
_V6_REJECTED: Final[tuple[tuple[str, ipaddress.IPv6Network], ...]] = (
    ("unspecified", ipaddress.IPv6Network("::/128")),
    ("loopback", ipaddress.IPv6Network("::1/128")),
    ("ula", ipaddress.IPv6Network("fc00::/7")),
    ("link_local", ipaddress.IPv6Network("fe80::/10")),
    ("multicast", ipaddress.IPv6Network("ff00::/8")),
)

# 类别码到人可读文案：渠道拒绝 detail 的唯一来源；码只出自本模块，取不到按兜底文案。
CATEGORY_LABELS: Final[dict[str, str]] = {
    "scheme": "非 http(s) 地址",
    "userinfo": "地址带凭据段",
    "host": "地址缺主机",
    "port": "端口非法",
    "unspecified": "未指定地址",
    "loopback": "回环地址",
    "private": "私网地址",
    "cgnat": "运营商级 NAT 段地址",
    "link_local": "链路本地地址",
    "ula": "IPv6 内网地址",
    "multicast": "组播地址",
    "reserved": "保留段地址",
}


def _resolve_host(host: str) -> tuple[str, ...]:
    """默认解析器：getaddrinfo 返回的全部地址字面量；失败按 OSError 上抛。"""
    infos = socket.getaddrinfo(host, None)
    return tuple(str(info[4][0]) for info in infos)


def _host_category(host: str, resolve: Resolver) -> str | None:
    """主机名的类别码：localhost 名字、字面量地址、域名解析三层判定。"""
    bare = host.rstrip(".")
    if bare == "localhost" or bare.endswith(".localhost"):
        return "loopback"
    try:
        address = ipaddress.ip_address(bare)
    except ValueError:
        return _resolved_category(bare, resolve)
    return _ip_category(address)


def _resolved_category(host: str, resolve: Resolver) -> str | None:
    """按解析结果判：任一解析地址非公网即拒绝（含公网私网混排）；解析失败不算策略拒绝。"""
    try:
        resolved = resolve(host)
    except (OSError, UnicodeError):
        return None
    for raw in resolved:
        try:
            category = _ip_category(ipaddress.ip_address(raw))
        except ValueError:
            continue
        if category is not None:
            return category
    return None


def _ip_category(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str | None:
    """单个地址的类别码；公网返回 None。IPv4 映射地址先解包再按 IPv4 判。"""
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped
        if mapped is not None:
            return _ipv4_category(mapped)
        for category, network in _V6_REJECTED:
            if ip in network:
                return category
    else:
        return _ipv4_category(ip)
    if not ip.is_global:
        return "reserved"
    return None


def _ipv4_category(ip: ipaddress.IPv4Address) -> str | None:
    for category, network in _V4_REJECTED:
        if ip in network:
            return category
    if not ip.is_global:
        return "reserved"
    return None


def reject_reason(url: str, *, resolve: Resolver = _resolve_host) -> str | None:
    """出站目标是否被拒绝：返回类别码，公网目标返回 None。

    形态与类别都判：非 http(s)、带 userinfo、无主机、端口非法、非公网
    字面量或解析到非公网地址都拒绝；解析失败不算策略拒绝（返回 None）。

    Args:
        url: 出站目标的完整地址。
        resolve: 域名解析器注入点；缺省走 getaddrinfo，测试注入假解析器。

    Returns:
        类别码（进 meta.category），公网目标为 None。
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in _ALLOWED_SCHEMES:
        return "scheme"
    if parts.username is not None or parts.password is not None:
        return "userinfo"
    host = parts.hostname
    if not host:
        return "host"
    try:
        _ = parts.port
    except ValueError:
        return "port"
    return _host_category(host, resolve)


__all__ = ["CATEGORY_LABELS", "reject_reason"]
