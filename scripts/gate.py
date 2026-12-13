"""门禁命令的统一入口。

默认按改动面选轴：只改文档时只跑文档对账，改到代码时用 import 闭包收窄 pytest。
计划执行前先跑文档红线 ratchet，红线数上涨即失败。``--full`` 跑满全部轴，是交付
与推送前的判据；``--static`` 只跑不含 pytest 的静态轴，云端 CI 用它执行同一份轴
清单；分档模式只用于中途迭代。口径见 docs/13-工程-门禁与交付.md 的门禁一节。
"""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, OSError):
    pass

LINT_IMPORTS_FALLBACK = "from importlinter.cli import lint_imports_command; lint_imports_command()"
TIMEOUT_SECONDS = 600
USAGE = """用法：python scripts/gate.py [--full] [--static] [--dry-run]

不带参数按改动面选轴；--full 跑满全部轴（交付与推送前的判据）；--static 只跑不含
pytest 的静态轴；--dry-run 只打印计划不执行。"""
# pytest 轴要等真实宿主的超时、心跳与端口探测，耗时随宿主负载漂移，
# 与照抄一份就结束的 lint 轴共用一个预算，会把贴线跑动压成假红。
PYTEST_TIMEOUT_SECONDS = 900
DOCS_MODE = "docs"
AFFECTED_MODE = "affected"
FULL_MODE = "full"
STATIC_MODE = "static"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

_selection = importlib.import_module("test_selection")


@dataclass(frozen=True, slots=True)
class Plan:
    """一次门禁计划：要跑的轴、模式、理由与明确跳过的检查。"""

    commands: tuple[tuple[str, ...], ...]
    mode: str
    reason: str
    skipped: tuple[str, ...]
    names: tuple[str, ...] = ()


def _env() -> dict[str, str]:
    """子进程统一用 UTF-8，并剥掉继承的 ``GIT_*``。

    提交钩子里跑门禁时 git 会设置 GIT_DIR/GIT_WORK_TREE；照搬给 pytest 会让依赖
    「当前仓库」的用例看到别的仓库路径。编码部分避免中文路径与配置在 GBK 下报错。
    """
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return {**environment, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def _lint_imports_command() -> list[str]:
    executable = shutil.which("lint-imports")
    if executable is not None:
        return [executable]
    return [sys.executable, "-c", LINT_IMPORTS_FALLBACK]


def _axis_ruff() -> list[str]:
    return [sys.executable, "-m", "ruff", "check", "."]


def _axis_ruff_format() -> list[str]:
    return [sys.executable, "-m", "ruff", "format", "--check", "."]


def _axis_mypy() -> list[str]:
    return [sys.executable, "-m", "mypy"]


def _axis_contracts() -> list[str]:
    return [sys.executable, "scripts/check_contracts.py"]


def _axis_gen_docs_check() -> list[str]:
    """生成物一致性轴：带 ``--check`` 只重算比对，门禁不许改写工作区。"""
    return [sys.executable, "scripts/gen_docs.py", "--check"]


def _axis_gen_tokens_check() -> list[str]:
    """令牌对账轴：CSS 自定义属性与 Compose 主题两件产物必须等于真源的重算结果。"""
    return [sys.executable, "scripts/gen_tokens.py", "--check"]


def _axis_contract_spec() -> list[str]:
    """契约规格对账轴：手写规格的操作集、方法与路径参数名必须等于 ROUTES；事件 schema 的事件名与载荷键集必须等于事件契约。"""
    return [sys.executable, "scripts/check_contract_spec.py"]


def _axis_doc_links() -> list[str]:
    """文档链接轴：相对链接目标必须存在，篇号式链接文本必须与目标篇首同号。"""
    return [sys.executable, "scripts/check_doc_links.py"]


def _axis_artifacts() -> list[str]:
    return [sys.executable, "scripts/check_artifacts.py", "."]


def _axis_structure() -> list[str]:
    """结构上限轴：函数、参数、类与模块规模；既有欠账只许在允许清单里缩。"""
    return [
        sys.executable,
        "scripts/check_structure.py",
        ".",
        "--allow",
        "structure-allow.txt",
    ]


def _axis_project_structure() -> list[str]:
    """项目结构轴：顶层目录与根文件白名单、ADR 命名与编号、scripts/ 平铺。"""
    return [sys.executable, "scripts/check_project_structure.py", "."]


def _axis_doc_redlines() -> list[str]:
    """文档红线 ratchet：三个文档检查器的红线数只许降不许升，故先于计划执行。"""
    return [sys.executable, "scripts/check_doc_redlines.py"]


def pytest_command(tests: tuple[str, ...] = ()) -> list[str]:
    """pytest 轴命令：``tests`` 为空时跑全量，给出选择器时只跑选中的路径。"""
    return [sys.executable, "-m", "pytest", "-q", *tests]


@dataclass(frozen=True, slots=True)
class Axis:
    """一条门禁轴：``name`` 标身份并进 docs 档的跳过提示，``build`` 给出默认命令。

    ``in_docs`` 决定是否并入 docs 档；``takes_tests`` 的轴在分档时要换成选中的用例路径，
    命令只能由分档处按选择结果生成。
    """

    name: str
    build: Callable[[], list[str]]
    in_docs: bool = False
    takes_tests: bool = False


# 轴清单的唯一真源：commands() 与 axes() 都从这里派生，顺序即执行顺序，加轴只改这一处。
# in_docs 为 True 的轴只看文件或产物，没有 .py 改动时结论必然不变，故并入 docs 档。
AXES: tuple[Axis, ...] = (
    Axis("ruff check", _axis_ruff),
    Axis("ruff format --check", _axis_ruff_format),
    Axis("mypy", _axis_mypy),
    Axis("pytest", pytest_command, in_docs=True, takes_tests=True),
    Axis("lint-imports", _lint_imports_command),
    Axis("契约检查", _axis_contracts, in_docs=True),
    Axis("生成物一致性", _axis_gen_docs_check, in_docs=True),
    Axis("令牌对账", _axis_gen_tokens_check, in_docs=True),
    Axis("契约规格对账", _axis_contract_spec, in_docs=True),
    Axis("文档链接", _axis_doc_links, in_docs=True),
    Axis("结构上限", _axis_structure),
    Axis("项目结构", _axis_project_structure, in_docs=True),
    Axis("交付物", _axis_artifacts, in_docs=True),
)

# docs 档跳过的静态轴：它们只分析 .py，没有 .py 改动时重跑一遍结论必然不变。
# 标签从轴清单派生，避免加轴时提示语与真实跳过项各错一边。
_SKIPPED_WITHOUT_PY: tuple[str, ...] = (
    *(axis.name for axis in AXES if not axis.in_docs),
    "pytest 其余用例",
)


def static_axes() -> tuple[Axis, ...]:
    """静态轴：AXES 里不需要选中用例路径的那些轴，云端 CI 与只看静态结论的场合用它。

    轴清单仍只由 AXES 决定，``--static`` 不另抄一份。
    """
    return tuple(spec for spec in AXES if not spec.takes_tests)


def _axis_command(spec: Axis, tests: tuple[str, ...] = ()) -> list[str]:
    """生成一条轴的命令：``takes_tests`` 的轴带上传入的用例路径。"""
    if spec.takes_tests:
        return pytest_command(tests)
    return spec.build()


def commands() -> list[list[str]]:
    """全部轴：由 AXES 派生，顺序即执行顺序。"""
    return [_axis_command(spec) for spec in AXES]


def axes(selection: object) -> Plan:
    """按选择结果给出轴清单：docs 只跑文档对账，static 去掉 pytest 轴，其余跑满全部轴。"""
    mode = str(getattr(selection, "mode", FULL_MODE))
    reason = str(getattr(selection, "reason", ""))
    tests = tuple(getattr(selection, "tests", ()))
    if mode == STATIC_MODE:
        chosen = static_axes()
    elif mode == DOCS_MODE:
        chosen = tuple(spec for spec in AXES if spec.in_docs)
    else:
        chosen = AXES
    plan = tuple(tuple(_axis_command(spec, tests)) for spec in chosen)
    names = tuple(spec.name for spec in chosen)
    if mode == DOCS_MODE:
        skipped: tuple[str, ...] = _SKIPPED_WITHOUT_PY
    elif mode == AFFECTED_MODE:
        skipped = ("pytest 未选中的用例",)
    elif mode == STATIC_MODE:
        skipped = tuple(spec.name for spec in AXES if spec.takes_tests)
    else:
        skipped = ()
    return Plan(plan, mode, reason, skipped, names)


def build_plan(argv: list[str]) -> Plan:
    """解析命令行并给出计划：``--full`` 强制全量，``--static`` 只跑静态轴，缺省按改动面选。"""
    if "--full" in argv:
        selection = _selection.Selection(FULL_MODE, "--full 指定全量")
    elif "--static" in argv:
        selection = _selection.Selection(STATIC_MODE, "--static 指定静态轴")
    else:
        selection = _selection.choose(ROOT)
    return axes(selection)


def timeout_for(command: list[str]) -> int:
    """按轴的耗时特征取预算：只有 pytest 轴吃宿主事件，其余按默认值截停。"""
    if "-m" in command:
        index = command.index("-m")
        if command[index + 1 : index + 2] == ["pytest"]:
            return PYTEST_TIMEOUT_SECONDS
    return TIMEOUT_SECONDS


def describe(plan: Plan) -> str:
    """把计划压成可读输出：跑什么、跳过什么、为什么这样分档。"""
    lines = [f"门禁模式：{plan.mode}（{plan.reason}）"]
    if plan.skipped:
        lines.append("跳过：" + "、".join(plan.skipped))
    if plan.mode == STATIC_MODE:
        lines.append("--static 只跑静态轴，不能替代 --full 的交付判据")
    if plan.mode not in (FULL_MODE, STATIC_MODE):
        lines.append("分档模式只用于中途迭代；交付与推送前跑 python scripts/gate.py --full")
    return "\n".join(lines)


def run_plan(plan: Plan) -> int:
    """按顺序跑每条轴，逐轴打印用时；任一失败立即返回该轴退出码。"""
    for command in plan.commands:
        printable = " ".join(command)
        budget = timeout_for(list(command))
        print(f"\n$ {printable}")
        started = time.monotonic()
        try:
            completed = subprocess.run(command, cwd=ROOT, check=False, env=_env(), timeout=budget)
        except subprocess.TimeoutExpired:
            spent = time.monotonic() - started
            print(f"门禁超时（预算 {budget} 秒，已跑 {spent:.0f} 秒）：{printable}")
            return 1
        print(f"用时 {time.monotonic() - started:.1f} 秒")
        if completed.returncode != 0:
            print(f"门禁失败：{printable}")
            return completed.returncode
    return 0


def run_doc_redlines() -> int:
    """先跑文档红线 ratchet：红线数上涨要立刻失败，不必等八分钟的全量轴跑完。"""
    command = _axis_doc_redlines()
    print(f"\n$ {' '.join(command)}")
    started = time.monotonic()
    completed = subprocess.run(command, cwd=ROOT, check=False, env=_env(), timeout=TIMEOUT_SECONDS)
    print(f"用时 {time.monotonic() - started:.1f} 秒")
    if completed.returncode != 0:
        print("门禁失败：文档红线 ratchet（红线数超过 docs/evidence/redlines.toml 的记录值）")
    return completed.returncode


def main(argv: list[str] | None = None) -> int:
    """入口：解析参数、打印计划、按计划执行；``--dry-run`` 只打印不执行。"""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if any(flag in arguments for flag in ("-h", "--help")):
        print(USAGE)
        return 0
    plan = build_plan(arguments)
    print(describe(plan))
    if "--dry-run" in arguments:
        print("轴：" + "、".join(plan.names))
        for command in plan.commands:
            print("$ " + " ".join(command))
        return 0
    code = run_doc_redlines()
    if code != 0:
        return code
    code = run_plan(plan)
    if code != 0:
        return code
    print(f"\n门禁通过（{len(plan.commands)} 条轴，模式 {plan.mode}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
