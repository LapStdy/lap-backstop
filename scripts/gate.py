"""门禁命令的统一入口。

默认按改动面选轴：只改文档时只跑文档对账，改到代码时用 import 闭包收窄 pytest。
计划执行前先跑文档红线 ratchet，红线数上涨即失败。``--full`` 跑满十一条轴，是交付
与推送前的判据；分档模式只用于中途迭代。口径见 docs/13-工程-门禁与交付.md 的门禁一节。
"""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
import time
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
USAGE = """用法：python scripts/gate.py [--full] [--dry-run]

不带参数按改动面选轴；--full 跑满十一条轴（交付与推送前的判据）；--dry-run 只打印计划不执行。"""
# pytest 轴要等真实宿主的超时、心跳与端口探测，耗时随宿主负载漂移（本机实测 654 秒），
# 与照抄一份就结束的 lint 轴共用一个预算，会把贴线跑动压成假红。
PYTEST_TIMEOUT_SECONDS = 900
DOCS_MODE = "docs"
AFFECTED_MODE = "affected"
FULL_MODE = "full"
# docs 模式跳过的静态轴：它们只分析 .py，没有 .py 改动时重跑一遍结论必然不变。
_SKIPPED_WITHOUT_PY = (
    "ruff check",
    "ruff format --check",
    "mypy",
    "lint-imports",
    "结构上限",
    "pytest 其余用例",
)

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


def commands() -> list[list[str]]:
    """全量十一条轴：与 docs/13-工程-门禁与交付.md 的命令清单一一对应，顺序即执行顺序。"""
    return [
        _axis_ruff(),
        _axis_ruff_format(),
        _axis_mypy(),
        pytest_command(),
        _lint_imports_command(),
        _axis_contracts(),
        _axis_gen_docs_check(),
        _axis_doc_links(),
        _axis_structure(),
        _axis_project_structure(),
        _axis_artifacts(),
    ]


def axes(selection: object) -> Plan:
    """按选择结果给出轴清单：docs 只跑文档对账，affected 与 full 跑满十一条轴。"""
    mode = str(getattr(selection, "mode", FULL_MODE))
    reason = str(getattr(selection, "reason", ""))
    tests = tuple(getattr(selection, "tests", ()))
    if mode == DOCS_MODE:
        plan = [
            pytest_command(tests),
            _axis_contracts(),
            _axis_gen_docs_check(),
            _axis_doc_links(),
            _axis_project_structure(),
            _axis_artifacts(),
        ]
        return Plan(tuple(tuple(command) for command in plan), mode, reason, _SKIPPED_WITHOUT_PY)
    plan = [
        _axis_ruff(),
        _axis_ruff_format(),
        _axis_mypy(),
        pytest_command(tests),
        _lint_imports_command(),
        _axis_contracts(),
        _axis_gen_docs_check(),
        _axis_doc_links(),
        _axis_structure(),
        _axis_project_structure(),
        _axis_artifacts(),
    ]
    skipped = ("pytest 未选中的用例",) if mode == AFFECTED_MODE else ()
    return Plan(tuple(tuple(command) for command in plan), mode, reason, skipped)


def build_plan(argv: list[str]) -> Plan:
    """解析命令行并给出计划：``--full`` 强制全量，缺省按改动面选。"""
    if "--full" in argv:
        selection = _selection.Selection(FULL_MODE, "--full 指定全量")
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
    if plan.mode != FULL_MODE:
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
