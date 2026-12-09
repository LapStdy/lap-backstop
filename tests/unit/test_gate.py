"""gate 命令清单用例：契约检查、生成物一致性、文档链接、结构与白名单并入统一门禁。

判据是 docs/13-工程-门禁与交付.md 门禁一节的命令清单：十一条命令按文档给出的顺序合并进
commands()，其中 check_contracts 检查 docs 对契约的重复定义、gen_docs
--check 检查 docs/_generated 生成物与代码事实一致、check_doc_links 检查相对链接目标
与篇号一致性、check_structure 检查结构上限、check_project_structure 检查项目结构
白名单，五者都排在 check_artifacts 之前；命令里出现的仓库脚本必须真实存在，路径笔误
会让本地与 CI 跑出两套口径。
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
DOC_LINK_CHECK = [sys.executable, "scripts/check_doc_links.py"]
GEN_DOCS_CHECK = [sys.executable, "scripts/gen_docs.py", "--check"]
GEN_DOCS_WRITE = [sys.executable, "scripts/gen_docs.py"]
STRUCTURE_CHECK = [
    sys.executable,
    "scripts/check_structure.py",
    ".",
    "--allow",
    "structure-allow.txt",
]
PROJECT_STRUCTURE_CHECK = [sys.executable, "scripts/check_project_structure.py", "."]
ARTIFACT_CHECK = [sys.executable, "scripts/check_artifacts.py", "."]


def test_commands_run_eleven_checks() -> None:
    assert len(gate.commands()) == 11


def test_gendocs_check_runs_before_artifact_check() -> None:
    commands = gate.commands()
    assert GEN_DOCS_CHECK in commands
    assert DOC_LINK_CHECK in commands
    assert commands.index(CONTRACT_CHECK) < commands.index(GEN_DOCS_CHECK)
    assert commands.index(GEN_DOCS_CHECK) < commands.index(DOC_LINK_CHECK)
    assert commands.index(DOC_LINK_CHECK) < commands.index(STRUCTURE_CHECK)
    assert commands.index(STRUCTURE_CHECK) < commands.index(PROJECT_STRUCTURE_CHECK)
    assert commands.index(PROJECT_STRUCTURE_CHECK) < commands.index(ARTIFACT_CHECK)


def test_docs_mode_includes_gendocs_check() -> None:
    plan = gate.axes(_selection("docs"))
    assert tuple(GEN_DOCS_CHECK) in plan.commands
    assert tuple(DOC_LINK_CHECK) in plan.commands
    joined = [" ".join(command) for command in plan.commands]
    assert not any("ruff" in command or "mypy" in command for command in joined)
    assert all("gen_docs" not in item for item in plan.skipped)


def test_gendocs_check_axis_does_not_write() -> None:
    assert GEN_DOCS_CHECK in gate.commands()
    assert GEN_DOCS_WRITE not in gate.commands()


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


def test_full_mode_plan_runs_all_axes() -> None:
    plan = gate.axes(_selection("full"))
    assert plan.mode == "full"
    assert [list(command) for command in plan.commands] == gate.commands()
    assert plan.skipped == ()


def test_docs_mode_plan_skips_static_axes_and_runs_doc_checks() -> None:
    doc_tests = ("tests/contract/test_api_docs.py", "tests/unit/test_requirement_trace.py")
    plan = gate.axes(_selection("docs", doc_tests))
    assert plan.mode == "docs"
    assert len(plan.commands) == 6
    assert plan.commands[0] == (sys.executable, "-m", "pytest", "-q", *doc_tests)
    assert tuple(CONTRACT_CHECK) in plan.commands
    assert tuple(GEN_DOCS_CHECK) in plan.commands
    assert tuple(DOC_LINK_CHECK) in plan.commands
    assert plan.commands.index(tuple(CONTRACT_CHECK)) < plan.commands.index(tuple(GEN_DOCS_CHECK))
    assert plan.commands.index(tuple(GEN_DOCS_CHECK)) < plan.commands.index(tuple(DOC_LINK_CHECK))
    assert plan.commands.index(tuple(DOC_LINK_CHECK)) < plan.commands.index(
        tuple(PROJECT_STRUCTURE_CHECK)
    )
    assert plan.commands.index(tuple(PROJECT_STRUCTURE_CHECK)) < plan.commands.index(
        tuple(ARTIFACT_CHECK)
    )
    assert any("mypy" in item for item in plan.skipped)


def test_affected_mode_plan_passes_selected_tests_to_pytest() -> None:
    selected = ("tests/unit/test_clock.py", "tests/unit/test_gate.py")
    plan = gate.axes(_selection("affected", selected))
    assert plan.mode == "affected"
    assert len(plan.commands) == 11
    pytest_axis = plan.commands[3]
    assert pytest_axis[-2:] == selected
    assert "pytest 未选中的用例" in plan.skipped


def _pytest_axis(tests: tuple[str, ...] = ()) -> tuple[str, ...]:
    return (sys.executable, "-m", "pytest", "-q", *tests)


def test_plans_share_one_axis_definition() -> None:
    """三档共用同一份轴清单：某个轴只出现在一档里，说明清单又被抄成了两处。

    分档与全量各自枚举时，漏改一侧不会报错，只会让某个检查在某一档里静默消失。
    """
    full = [tuple(command) for command in gate.commands()]
    docs = [tuple(command) for command in gate.axes(_selection("docs")).commands]
    selected = ("tests/unit/test_gate.py",)
    affected = [tuple(command) for command in gate.axes(_selection("affected", selected)).commands]
    assert set(docs) <= set(full)
    assert [c for c in affected if c != _pytest_axis(selected)] == [
        c for c in full if c != _pytest_axis()
    ]


def test_build_plan_honours_full_flag() -> None:
    assert gate.build_plan(["--full"]).mode == "full"


def test_dry_run_prints_commands_without_running(capsys: Any) -> None:
    assert gate.main(["--full", "--dry-run"]) == 0
    printed = capsys.readouterr().out
    assert "$ " + " ".join(gate.commands()[0]) in printed
    assert "门禁模式：full" in printed
