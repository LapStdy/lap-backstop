"""MAA 配置注入面的契约回归：game_package 与 adb 地址的 schema pattern 与 adb 参数白名单。

docs/05 配置 schema 一节与 docs/04-契约-接口.md PUT /plugins/{id}/config 的保存校验是第一道
闸；emulator_host 构造 adb 参数前的字符白名单是 schema 被绕过时的第二道闸，
两层对同一载荷都要给出拒绝。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from core.plugins.config_validation import validate_config
from plugins.maa import emulator_host
from plugins.maa.emulator_host import WindowsEmulatorHost

PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins" / "maa"


def load_schema() -> dict[str, Any]:
    return json.loads((PLUGIN_DIR / "config.schema.json").read_text(encoding="utf-8"))


def test_game_package_pattern_rejects_injection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """注入载荷不过 schema pattern，也进不了 adb 参数；合法包名照常放行。"""
    schema = load_schema()
    payload = "com.hypergryph.arknights; id > /data/local/tmp/pwned"
    package_errors = validate_config({"game_package": payload}, schema)
    address_errors = validate_config({"adb_address": "127.0.0.1:1; id"}, schema)
    assert any(error.startswith("game_package") for error in package_errors)
    assert validate_config({"game_package": "com.hypergryph.arknights"}, schema) == []
    assert any(error.startswith("adb_address") for error in address_errors)
    assert validate_config({"adb_address": "127.0.0.1:16384"}, schema) == []

    issued: list[list[str]] = []

    def _record_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        issued.append(args)
        return subprocess.CompletedProcess(args, 1, b"", b"")

    monkeypatch.setattr(emulator_host.subprocess, "run", _record_run)
    host = WindowsEmulatorHost(mumu_dir=tmp_path, adb_address="127.0.0.1:16384")
    for action in (host.is_package_running, host.launch_package, host.stop_package):
        with pytest.raises(OSError):
            action(payload)
    with pytest.raises(OSError):
        WindowsEmulatorHost(mumu_dir=tmp_path, adb_address="127.0.0.1:16384 ; id").connect_adb()
    assert issued == []
    # 合法包名放行并真的发出一次 adb 调用：核对不误伤正常配置。
    assert host.is_package_running("com.hypergryph.arknights") is False
    assert len(issued) == 1
