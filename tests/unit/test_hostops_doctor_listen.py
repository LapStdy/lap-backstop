"""doctor 第 15 项：API 监听配置核对的三态与读不出库兜底
（docs/07-行为-宿主与运维.md Tailscale 一节）。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from core.api.store import put_settings
from core.hostops import doctor, doctor_listen
from storage import migrate, open_database

NOW = datetime(2026, 10, 26, 9, 0, tzinfo=UTC)


def make_deps(tmp_path: Path) -> doctor.DoctorDeps:
    return doctor.DoctorDeps(data_root=tmp_path, app_root=tmp_path / "app", now=NOW)


def prepare(tmp_path: Path, values: dict[str, object]) -> None:
    """建库并写入监听配置；空字典只建表。"""
    connection = open_database(tmp_path / doctor.DATABASE_FILENAME)
    try:
        migrate(connection)
        put_settings(connection, values, at=NOW)
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("values", "level"),
    [
        ({"api.host": "0.0.0.0"}, doctor.Level.FAIL),
        ({"api.host": "::"}, doctor.Level.FAIL),
        ({"api.host": "localhost"}, doctor.Level.FAIL),
        ({"api.host": "192.168.1.9"}, doctor.Level.FAIL),
        ({"api.port": "oops"}, doctor.Level.FAIL),
        ({"api.port": 70000}, doctor.Level.FAIL),
        ({"api.remote_enabled": "yes"}, doctor.Level.FAIL),
        ({"api.host": "127.0.0.1", "api.port": 0, "api.remote_enabled": True}, doctor.Level.PASS),
        ({}, doctor.Level.PASS),
    ],
)
def test_check_api_listen_config_levels(
    tmp_path: Path, values: dict[str, object], level: doctor.Level
) -> None:
    prepare(tmp_path, values)
    result = doctor_listen.check_api_listen_config(make_deps(tmp_path))
    assert result.number == 15
    assert result.name == "API 监听配置"
    assert result.level is level


def test_check_api_listen_config_fail_detail_names_key_allowed_networks_and_fix(
    tmp_path: Path,
) -> None:
    prepare(tmp_path, {"api.host": "0.0.0.0"})
    result = doctor_listen.check_api_listen_config(make_deps(tmp_path))
    assert result.level is doctor.Level.FAIL
    assert "api.host" in result.detail
    assert "127.0.0.0/8" in result.detail
    assert "重启" in result.detail


def test_check_api_listen_config_warns_when_database_unreadable(tmp_path: Path) -> None:
    result = doctor_listen.check_api_listen_config(make_deps(tmp_path))
    assert result.level is doctor.Level.WARN
    assert "读不到" in result.detail

    (tmp_path / doctor.DATABASE_FILENAME).write_bytes(b"garbage bytes")
    result = doctor_listen.check_api_listen_config(make_deps(tmp_path))
    assert result.level is doctor.Level.WARN
    assert "读不到" in result.detail
