"""gate 命令清单用例：契约检查、生成物一致性、文档链接、结构与白名单并入统一门禁。

轴清单的真源是 gate.AXES：commands() 与各档计划都从它派生，数量与顺序不对着文档
手抄。命令里出现的仓库脚本必须真实存在，路径笔误会让本地与 CI 跑出两套口径；
check_contracts 检查 docs 对契约的重复定义、gen_docs --check 检查 docs/_generated
生成物与代码事实一致、check_contract_spec 检查手写接口规格与 ROUTES 的操作集、
方法与路径参数名一致、以及事件 schema 的事件名与载荷键集一致、check_doc_links
检查相对链接目标与篇号一致性、check_structure
检查结构上限、check_project_structure 检查项目结构白名单，六者都排在
check_artifacts 之前。云端 CI 的 `.github/workflows/checks.yml` 只调
`python scripts/gate.py --static`，run 行文本由本文件锁住，不让轴清单在 workflow
里另抄一份。
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "gate.py"
_WORKFLOW_PATH = _REPO_ROOT / ".github" / "workflows" / "checks.yml"
_GATE_STATIC_STEP = "python scripts/gate.py --static"
_CHECKER_PROGRAMS = frozenset({"ruff", "mypy", "pytest", "lint-imports"})
_SHELL_SEPARATORS = re.compile(r"&&|\|\||[;|]")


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
GEN_TOKENS_CHECK = [sys.executable, "scripts/gen_tokens.py", "--check"]
CONTRACT_SPEC_CHECK = [sys.executable, "scripts/check_contract_spec.py"]
STRUCTURE_CHECK = [
    sys.executable,
    "scripts/check_structure.py",
    ".",
    "--allow",
    "structure-allow.txt",
]
PROJECT_STRUCTURE_CHECK = [sys.executable, "scripts/check_project_structure.py", "."]
ARTIFACT_CHECK = [sys.executable, "scripts/check_artifacts.py", "."]


def test_commands_one_per_axis() -> None:
    """命令条数与顺序都由 AXES 决定，不另抄一份清单。

    轴名重复时命令条数仍对得上，故同时钉住名称唯一。
    """
    assert len(gate.commands()) == len(gate.AXES)
    assert len({axis.name for axis in gate.AXES}) == len(gate.AXES)


def _static_axis_commands() -> list[list[str]]:
    return [gate._axis_command(axis) for axis in gate.AXES if not axis.takes_tests]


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


def test_token_check_axis_lands_in_docs_and_static_plans() -> None:
    """令牌轴只比对文件与产物，没有 .py 改动时结论不变，故并入 docs 档与 --static。"""
    assert GEN_TOKENS_CHECK in gate.commands()
    assert tuple(GEN_TOKENS_CHECK) in gate.axes(_selection("docs")).commands
    assert tuple(GEN_TOKENS_CHECK) in gate.axes(_selection("static")).commands


def test_contract_spec_axis_lands_in_docs_and_static_plans() -> None:
    """契约规格轴只比对文件与产物，没有 .py 改动时结论不变，故并入 docs 档与 --static。"""
    assert CONTRACT_SPEC_CHECK in gate.commands()
    assert tuple(CONTRACT_SPEC_CHECK) in gate.axes(_selection("docs")).commands
    assert tuple(CONTRACT_SPEC_CHECK) in gate.axes(_selection("static")).commands


def test_contract_spec_axis_follows_token_axis() -> None:
    """契约规格对账紧跟在令牌对账之后：先对令牌产物，再对接口规格。"""
    commands = gate.commands()
    assert commands.index(CONTRACT_SPEC_CHECK) == commands.index(GEN_TOKENS_CHECK) + 1
    docs = gate.axes(_selection("docs")).commands
    assert docs.index(tuple(CONTRACT_SPEC_CHECK)) == docs.index(tuple(GEN_TOKENS_CHECK)) + 1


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
    """pytest 轴吃宿主事件、实测接近默认预算，预算单独放宽到 900 秒；其余轴不要跟着松。"""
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
    assert len(plan.commands) == sum(1 for axis in gate.AXES if axis.in_docs)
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
    assert len(plan.commands) == len(gate.AXES)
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


def _printed_commands(output: str) -> list[str]:
    return [line[2:] for line in output.splitlines() if line.startswith("$ ")]


def test_dry_run_prints_commands_without_running(capsys: Any) -> None:
    assert gate.main(["--full", "--dry-run"]) == 0
    printed = capsys.readouterr().out
    assert _printed_commands(printed) == [" ".join(command) for command in gate.commands()]
    assert "门禁模式：full" in printed


def test_static_plan_is_every_axis_without_tests() -> None:
    plan = gate.build_plan(["--static"])
    assert plan.mode == "static"
    assert [list(command) for command in plan.commands] == _static_axis_commands()
    assert plan.skipped == tuple(axis.name for axis in gate.AXES if axis.takes_tests)


def test_static_dry_run_prints_static_axes_only(capsys: Any) -> None:
    assert gate.main(["--static", "--dry-run"]) == 0
    printed = capsys.readouterr().out
    assert _printed_commands(printed) == [" ".join(command) for command in _static_axis_commands()]


def _workflow_run_commands() -> list[str]:
    """取出 workflow 里每个 run 的 shell 命令行：内联值与块标量都算，注释行不算。

    只读文本不解析 YAML，编辑缩进、空行与注释都不影响结论。
    """
    commands: list[str] = []
    block_indent: int | None = None
    for raw in _WORKFLOW_PATH.read_text(encoding="utf-8").splitlines():
        indent = len(raw) - len(raw.lstrip())
        stripped = raw.strip()
        if block_indent is not None:
            if stripped and indent > block_indent:
                if not stripped.startswith("#"):
                    commands.append(stripped)
                continue
            block_indent = None
        if not stripped.startswith("run:"):
            continue
        value = stripped[len("run:") :].strip()
        if value in ("", "|", "|+", "|-", ">", ">+", ">-"):
            block_indent = indent
        else:
            commands.append(value.strip("'\""))
    return commands


def _shell_commands() -> list[str]:
    """把 run 行拆成单条命令并压掉多余空格，便于按命令而不是按整行比对。"""
    segments = (
        segment.strip()
        for command in _workflow_run_commands()
        for segment in _SHELL_SEPARATORS.split(command)
    )
    return [" ".join(segment.split()) for segment in segments if segment.strip()]


def _command_program(command: str) -> str:
    """一条 shell 命令实际调用的程序名：``python -m ruff`` 取 ``ruff``。"""
    tokens = command.split()
    if len(tokens) >= 3 and tokens[0] in ("python", "python3") and tokens[1] == "-m":
        return tokens[2]
    return tokens[0] if tokens else ""


def test_ci_workflow_calls_gate_static_without_hand_copied_checks() -> None:
    """云端 CI 只调 gate.py --static：轴清单真源在 gate.AXES，workflow 不另抄命令。"""
    assert _WORKFLOW_PATH.is_file()
    commands = _shell_commands()
    assert _GATE_STATIC_STEP in commands
    programs = {_command_program(command) for command in commands}
    assert programs & _CHECKER_PROGRAMS == set()
    referenced_scripts = {
        token for command in commands for token in command.split() if token.endswith(".py")
    }
    assert referenced_scripts <= {"scripts/gate.py"}
