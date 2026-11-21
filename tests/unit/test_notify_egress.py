"""通知出站目标判定：回环、私网、域名解析、形态与公网放行（docs/05 隔离、ADR 0017）。

拒绝必须发生在建立连接前：正例与反例都走真实渠道（未监听端口 9），
返回策略拒绝而不是连接失败；域名解析一律注入假解析器，不连真实网络。
"""

from __future__ import annotations

import socket
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from contracts import Notification, NotificationLevel, RunContext
from core.clock import SystemClock
from core.logging import NullLogger
from core.notify import channels as notify_channels
from core.notify.channels import DingTalkChannel
from core.notify.egress import reject_reason
from core.worker.executor import CancelFlag

FORBIDDEN_URL = "http://127.0.0.1:9/robot"


def _message() -> Notification:
    return Notification(level=NotificationLevel.INFO, title="标题", body="正文")


def _ctx(tmp_path: Path) -> RunContext:
    """渠道不消费上下文，这里给最小合法实例。"""
    return RunContext(
        run_id="notify:test",
        attempt=0,
        template_id="",
        plugin_id="",
        environment_id="",
        config={},
        work_dir=tmp_path,
        evidence_dir=tmp_path,
        deadline_at=datetime.now(UTC) + timedelta(seconds=30),
        cancel=CancelFlag(),
        clock=SystemClock(),
        secrets={},
        log=NullLogger(),
        emit=lambda event, fields: None,
        record_evidence=lambda kind, path, summary: "",
    )


def _forbidden_open(*args: object, **kwargs: object) -> object:
    raise AssertionError("出站判定未挡住目标，不该发起连接")


@pytest.mark.parametrize(
    ("webhook", "category"),
    [
        ("http://127.0.0.1:9/robot", "loopback"),
        ("http://[::1]:9/robot", "loopback"),
        ("http://localhost:9/robot", "loopback"),
        ("http://LOCALHOST.:9/robot", "loopback"),
        ("http://10.1.2.3:9/robot", "private"),
        ("http://172.16.5.5:9/robot", "private"),
        ("http://192.168.1.10:9/robot", "private"),
        ("http://169.254.9.9:9/robot", "link_local"),
        ("http://100.64.0.13:9/robot", "cgnat"),
        ("http://[fc00::1]:9/robot", "ula"),
        ("http://[fe80::1]:9/robot", "link_local"),
        ("http://[::ffff:127.0.0.1]:9/robot", "loopback"),
    ],
)
def test_loopback_and_private_targets_are_rejected(
    webhook: str, category: str, tmp_path: Path
) -> None:
    channel = DingTalkChannel(webhook=webhook)
    result = channel.send(_ctx(tmp_path), _message())
    assert not result.ok
    assert result.error_code == "E_NOTIFY"
    assert result.detail.startswith("目标地址被拒绝：")
    assert result.meta["reason"] == "target_rejected"
    assert result.meta["category"] == category


def test_channel_send_reports_rejected_target(tmp_path: Path) -> None:
    channel = DingTalkChannel(webhook=FORBIDDEN_URL)
    result = channel.send(_ctx(tmp_path), _message())
    assert not result.ok
    assert result.error_code == "E_NOTIFY"
    assert result.detail.startswith("目标地址被拒绝：")
    assert result.meta["reason"] == "target_rejected"
    assert result.meta["category"] == "loopback"


def test_hostname_resolving_to_private_is_rejected() -> None:
    loopback = reject_reason("http://internal.example/robot", resolve=lambda host: ("127.0.0.1",))
    private = reject_reason("http://internal.example/robot", resolve=lambda host: ("192.168.0.7",))
    mixed = reject_reason(
        "http://internal.example/robot", resolve=lambda host: ("8.8.8.8", "192.168.0.7")
    )
    assert loopback == "loopback"
    assert private == "private"
    assert mixed == "private"


def test_unresolvable_hostname_is_not_a_policy_rejection() -> None:
    def unresolvable(host: str) -> tuple[str, ...]:
        raise socket.gaierror(11001, "getaddrinfo failed")

    reason = reject_reason("http://missing.example/robot", resolve=unresolvable)
    assert reason is None


@pytest.mark.parametrize(
    ("webhook", "category"),
    [
        ("file:///etc/passwd", "scheme"),
        ("ftp://example.com/robot", "scheme"),
        ("http://user:pass@example.com/robot", "userinfo"),
        ("http:///robot", "host"),
        ("http://example.com:notaport/robot", "port"),
        ("http://example.com:70000/robot", "port"),
    ],
)
def test_non_http_or_malformed_target_is_rejected(
    webhook: str, category: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", _forbidden_open)
    monkeypatch.setattr(notify_channels._NO_PROXY_OPENER, "open", _forbidden_open)
    channel = DingTalkChannel(webhook=webhook)
    result = channel.send(_ctx(tmp_path), _message())
    assert not result.ok
    assert result.error_code == "E_NOTIFY"
    assert result.detail.startswith("目标地址被拒绝：")
    assert result.meta["reason"] == "target_rejected"
    assert result.meta["category"] == category


def test_public_targets_are_allowed() -> None:
    literal_v4 = reject_reason("http://8.8.8.8/robot")
    literal_v6 = reject_reason("http://[2606:4700::1111]/robot")
    resolved_v4 = reject_reason(
        "http://public.example/robot", resolve=lambda host: ("93.184.216.34",)
    )
    resolved_v6 = reject_reason(
        "http://public.example/robot", resolve=lambda host: ("2001:4860:4860::8888",)
    )
    assert literal_v4 is None
    assert literal_v6 is None
    assert resolved_v4 is None
    assert resolved_v6 is None
