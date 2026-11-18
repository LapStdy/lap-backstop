"""gate 命令清单用例：契约检查并入统一门禁。

判据是 docs/12 门禁一节的命令清单：七条命令按文档给出的顺序合并进
commands()，其中 check_contracts 检查 docs 对契约的重复定义，排在
check_artifacts 之前；命令里出现的仓库脚本必须真实存在，路径笔误会让
本地与 CI 跑出两套口径。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "gate.py"


def _load_gate() -> Any:
    spec = importlib.util.spec_from_file_location("gate_under_test", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # importlib 加载的模块先注册进 sys.modules，避免机制按名回查时找不到。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gate = _load_gate()

CONTRACT_CHECK = [sys.executable, "scripts/check_contracts.py"]
ARTIFACT_CHECK = [sys.executable, "scripts/check_artifacts.py", "."]


def test_commands_run_seven_checks() -> None:
    assert len(gate.commands()) == 7


def test_contract_check_runs_before_artifact_check() -> None:
    commands = gate.commands()
    assert CONTRACT_CHECK in commands
    assert commands.index(CONTRACT_CHECK) < commands.index(ARTIFACT_CHECK)


def test_commands_reference_existing_repo_scripts() -> None:
    for command in gate.commands():
        for part in command:
            if part.startswith("scripts/"):
                assert (_REPO_ROOT / part).is_file(), part


def test_pytest_axis_gets_wider_budget() -> None:
    """pytest 轴实测 654 秒贴 600 秒上限，预算单独放宽到 900 秒；其余轴不要跟着松。"""
    pytest_command = [sys.executable, "-m", "pytest", "-q"]
    assert gate.TIMEOUT_SECONDS == 600
    assert gate.PYTEST_TIMEOUT_SECONDS == 900
    assert gate.timeout_for(pytest_command) == 900
    for command in gate.commands():
        if command != pytest_command:
            assert gate.timeout_for(command) == 600


def _selection(mode: str, tests: tuple[str, ...] = ()) -> object:
    return gate._selection.Selection(mode, "用例构造", tests)


def test_full_mode_plan_runs_all_seven_axes() -> None:
    plan = gate.axes(_selection("full"))
    assert plan.mode == "full"
    assert [list(command) for command in plan.commands] == gate.commands()
    assert plan.skipped == ()


def test_docs_mode_plan_skips_static_axes_and_runs_doc_checks() -> None:
    doc_tests = ("tests/contract/test_api_docs.py", "tests/unit/test_requirement_trace.py")
    plan = gate.axes(_selection("docs", doc_tests))
    assert plan.mode == "docs"
    assert len(plan.commands) == 3
    assert plan.commands[0] == (sys.executable, "-m", "pytest", "-q", *doc_tests)
    assert tuple(CONTRACT_CHECK) in plan.commands
    assert plan.commands.index(tuple(CONTRACT_CHECK)) < plan.commands.index(tuple(ARTIFACT_CHECK))
    assert any("mypy" in item for item in plan.skipped)


def test_affected_mode_plan_passes_selected_tests_to_pytest() -> None:
    selected = ("tests/unit/test_clock.py", "tests/unit/test_structure_limits.py")
    plan = gate.axes(_selection("affected", selected))
    assert plan.mode == "affected"
    assert len(plan.commands) == 7
    pytest_axis = plan.commands[3]
    assert pytest_axis[-2:] == selected
    assert "pytest 未选中的用例" in plan.skipped


def test_build_plan_honours_full_flag() -> None:
    assert gate.build_plan(["--full"]).mode == "full"


def test_dry_run_prints_commands_without_running(capsys: Any) -> None:
    assert gate.main(["--full", "--dry-run"]) == 0
    printed = capsys.readouterr().out
    assert "$ " + " ".join(gate.commands()[0]) in printed
    assert "门禁模式：full" in printed
