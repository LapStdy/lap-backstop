"""默认值文件与加载器：唯一真源可读、缺键报错。"""

from __future__ import annotations

import pytest

from storage.defaults import DEFAULTS_PATH, default, load_defaults


def test_defaults_file_is_present_and_parsed() -> None:
    assert DEFAULTS_PATH.is_file()
    data = load_defaults()
    assert data["worker"]["max_observations"] == 10
    assert data["recovery"]["max_attempts"] == 3


def test_default_returns_section_value() -> None:
    assert default("leases", "renew_interval_seconds") == 60


def test_host_section_matches_watchdog_baseline() -> None:
    assert default("host", "heartbeat_interval_seconds") == 60
    assert default("host", "stale_seconds") == 300
    assert default("host", "acceptance_seconds") == 120
    assert default("host", "give_up_window_minutes") == 30
    assert default("host", "give_up_max_failures") == 3
    assert default("host", "clock_skew_seconds") == 30
    assert default("host", "clock_jump_seconds") == 120


def test_backup_section_carries_evidence_mirror_threshold() -> None:
    assert default("backup", "evidence_mirror_threshold_gb") == 20


def test_retention_batch_keys_are_pinned() -> None:
    assert default("retention", "purge_batch_runs") == 500
    assert default("retention", "purge_batch_rows") == 5000
    for key in ("purge_batch_runs", "purge_batch_rows"):
        assert 1 <= int(default("retention", key)) <= 32766


def test_unknown_key_reports_section_and_key() -> None:
    with pytest.raises(KeyError) as excinfo:
        default("worker", "does_not_exist")
    assert "worker.does_not_exist" in str(excinfo.value)
