"""受管数字 gate_axes 的机械对账：基线值必须等于 gate.py 的 commands() 条数。

轴数已经随卡158 漂移过一次（七条轴升到八条），文档与基线各改各的就会再漂；
本用例把 baselines.toml 的 gate_axes 钉在 commands() 上，轴清单再变时这里先红，
提醒同一笔改动同步基线与 docs/13-工程-门禁与交付.md 的命令清单。
"""

from __future__ import annotations

import importlib.util
import sys
import tomllib
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "gate.py"
_BASELINE_PATH = _REPO_ROOT / "docs" / "evidence" / "baselines.toml"


def _load_gate() -> Any:
    spec = importlib.util.spec_from_file_location("gate_axes_under_test", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # importlib 加载的模块先注册进 sys.modules，避免机制按名回查时找不到。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_baseline_matches_gate_commands() -> None:
    gate = _load_gate()
    baseline = tomllib.loads(_BASELINE_PATH.read_text(encoding="utf-8"))
    assert baseline["gate_axes"] == len(gate.commands())
