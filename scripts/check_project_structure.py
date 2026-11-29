#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""项目结构白名单检查：只看东西放没放对位置，不看规模。

真源是规范库 `rules/project-structure.md` 的「机器检查」一节与 `AGENTS.md` 的
「项目结构」段。规模上限（函数、参数、类、模块）不归本检查，由
`scripts/check_structure.py` 负责。

检查项：
1. 顶层目录与根文件白名单；
2. `docs/adr/` 的命名与编号：重复编号失败，跳号只告警；
3. `scripts/` 平铺：只放单文件，扩展名限 `.py`、`.ps1`、`.sh`、`.md`、`.toml`；
4. 条件项：`research/` 入口文件、`skills/<name>/SKILL.md` 与目录名一致、
   `evals/<name>/` 与技能或 `scripts/<name>.py` 同名；目录不存在时打印「跳过」。
   Profile B 的顶层白名单不含 `skills/`、`evals/`，两项条件检查先备好，白名单经
   ADR 扩展后即生效。

运行数据、工具元数据与隐藏目录不是仓库结构，见 SKIP_DIRS、SKIP_FILES 与 `skipped()`；
命门是门禁轴 `python scripts/gate.py` 每轮都跑本检查，白名单外的顶层目录或根文件直接判红。

用法：
    python scripts/check_project_structure.py [根目录]

退出码：
    0  通过（可能带告警）
    1  有违规
    2  参数或环境错误
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, OSError):
    pass

# Profile B 的顶层目录白名单，`research/` 按需。
TOP_DIRS = frozenset(
    {
        "core",
        "plugins",
        "storage",
        "contracts",
        "config",
        "tests",
        "docs",
        "scripts",
        "archive",
        "research",
    }
)
ROOT_FILES = frozenset(
    {
        "README.md",
        "AGENTS.md",
        ".gitignore",
        "LICENSE",
        "pyproject.toml",
        ".importlinter",
        ".gitattributes",
        "structure-allow.txt",
        "TASKS.md",
        "DEBT.md",
    }
)
# ADR 0018 记录的项目例外：根 `assets/` 与 `NOTICE`。新增例外必须另写 ADR，再改这两张表。
EXCEPTION_DIRS = frozenset({"assets"})
EXCEPTION_FILES = frozenset({"NOTICE"})
# 工具元数据目录按规范库的隐藏目录清单跳过；运行数据（data/、logs/）与本地工具目录
# 不进版本库，同样不参与结构检查。`.git` 在 worktree 里是文件，故按名字跳过、不看类型。
SKIP_DIRS = frozenset(
    {
        ".git",
        ".github",
        ".dsh",
        ".dsh-memory",
        ".agents",
        ".venv",
        ".tmp",
        ".research",
        ".import_linter_cache",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "data",
        "logs",
        "build",
        "dist",
        "app",
        "node_modules",
    }
)
SKIP_FILES = frozenset({"maa-session.json"})
SKIP_NAMES = SKIP_DIRS | SKIP_FILES
# `.toml` 是文档检查器的受管事实白名单，按规范库存放在 scripts/ 同目录（guarded_facts.toml）。
SCRIPT_SUFFIXES = frozenset({".py", ".ps1", ".sh", ".md", ".toml"})
ADR_NAME = re.compile(r"^(\d{4})-\S+\.md$")
ADR_TEMPLATE = "0000-template.md"
# 已知跳号：ADR 0012 记在未合入分支 zcode/docs-ui 上，尚未进主干。
ADR_KNOWN_GAPS = {12: "0012 的 ADR 在未合入分支 zcode/docs-ui 上，尚未合入主干"}
RESEARCH_TASK_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}-.+$")
RESEARCH_ENTRY = "00-*.md"


@dataclass(frozen=True)
class Finding:
    """一处结构问题；level 为 FAIL 阻断，WARN 只提示。"""

    level: str
    where: str
    problem: str
    fix: str


def skipped(entry: Path) -> bool:
    """工具元数据、运行数据与缓存不参与结构检查。

    隐藏目录一律按工具/IDE 元数据处理（`.idea`、`.trae`、`.dsh-pilot` 之类因机器而异），
    不逐个枚举；隐藏文件仍归根文件白名单管，`.git` 这类按名字放行。
    """
    if entry.name in SKIP_NAMES:
        return True
    return entry.is_dir() and entry.name.startswith(".")


def judge_top_entry(entry: Path) -> list[Finding]:
    """判一个顶层条目：目录看 TOP_DIRS，文件看 ROOT_FILES，例外表放行 ADR 0018 的两项。"""
    name = entry.name
    if entry.is_dir():
        if name in TOP_DIRS or name in EXCEPTION_DIRS:
            return []
        return [
            Finding(
                "FAIL",
                name + "/",
                "顶层目录不在白名单",
                "删掉它；确需保留先按 rules/project-structure.md 的变更流程写 ADR，再改本检查器",
            )
        ]
    if name in ROOT_FILES or name in EXCEPTION_FILES:
        return []
    return [
        Finding(
            "FAIL",
            name,
            "根文件不在白名单",
            "移到已有目录；确需留在根上先写 ADR，再改本检查器",
        )
    ]


def check_top(root: Path) -> tuple[list[Finding], int]:
    """扫顶层目录与根文件，返回违规与参与扫描的条目数。"""
    entries = [entry for entry in sorted(root.iterdir()) if not skipped(entry)]
    findings: list[Finding] = []
    for entry in entries:
        findings.extend(judge_top_entry(entry))
    return findings, len(entries)


def adr_number(name: str) -> int | None:
    """取 ADR 文件名里的四位编号；不符合命名规则返回 None。"""
    match = ADR_NAME.match(name)
    return int(match.group(1)) if match else None


def scan_adr(adr: Path) -> tuple[dict[int, list[str]], list[Finding]]:
    """按编号归拢 ADR 文件；命名不对的当场记一条失败。"""
    by_number: dict[int, list[str]] = {}
    findings: list[Finding] = []
    for entry in sorted(adr.iterdir()):
        if skipped(entry):
            continue
        if entry.name == ADR_TEMPLATE:
            by_number.setdefault(0, []).append(entry.name)
            continue
        if entry.is_dir():
            findings.append(
                Finding(
                    "FAIL",
                    f"docs/adr/{entry.name}/",
                    "ADR 目录只放 .md 记录",
                    "移到 docs/ 或 archive/",
                )
            )
            continue
        number = adr_number(entry.name)
        if number is None:
            findings.append(
                Finding(
                    "FAIL",
                    f"docs/adr/{entry.name}",
                    "ADR 文件名不是「四位编号-短名.md」",
                    "改名成 NNNN-短名.md，短名中文或英文 kebab，四位编号不复用",
                )
            )
            continue
        by_number.setdefault(number, []).append(entry.name)
    return by_number, findings


def adr_duplicates(by_number: dict[int, list[str]]) -> list[Finding]:
    """同一个编号只允许一条 ADR。"""
    findings: list[Finding] = []
    for number in sorted(by_number):
        names = by_number[number]
        if len(names) > 1:
            findings.append(
                Finding(
                    "FAIL",
                    "docs/adr",
                    f"编号 {number:04d} 重复：{'、'.join(names)}",
                    "一个编号只记一个决策，后写的改成现行最大号 +1",
                )
            )
    return findings


def adr_gaps(by_number: dict[int, list[str]]) -> list[Finding]:
    """编号从 0001 连续递增；跳号只告警，避免挡住并行分支上的编号。"""
    findings: list[Finding] = []
    top = max(by_number) if by_number else 0
    for number in range(1, top + 1):
        if number in by_number:
            continue
        reason = ADR_KNOWN_GAPS.get(number, "编号应从 0001 连续递增")
        findings.append(
            Finding(
                "WARN",
                f"docs/adr {number:04d}",
                f"编号跳号：{reason}",
                "补写该编号，或确认它记在别的分支上",
            )
        )
    return findings


def check_adr(root: Path) -> list[Finding]:
    """ADR 命名、重复编号（失败）与跳号（告警）。"""
    adr = root / "docs" / "adr"
    if not adr.is_dir():
        return []
    by_number, findings = scan_adr(adr)
    findings.extend(adr_duplicates(by_number))
    findings.extend(adr_gaps(by_number))
    return findings


def check_scripts(root: Path) -> list[Finding]:
    """`scripts/` 只放平铺单文件，便于 --help 自述用法与被逐个引用。"""
    scripts = root / "scripts"
    if not scripts.is_dir():
        return []
    findings: list[Finding] = []
    for entry in sorted(scripts.iterdir()):
        if skipped(entry):
            continue
        if entry.is_dir():
            findings.append(
                Finding(
                    "FAIL",
                    f"scripts/{entry.name}/",
                    "scripts/ 只放平铺单文件",
                    "把该目录移到 docs/ 或 archive/，工具拆成独立单文件",
                )
            )
        elif entry.suffix not in SCRIPT_SUFFIXES:
            findings.append(
                Finding(
                    "FAIL",
                    f"scripts/{entry.name}",
                    "scripts/ 只放 .py、.ps1、.sh、.md、.toml",
                    "改名或移出 scripts/",
                )
            )
    return findings


def check_research(root: Path) -> list[Finding]:
    """`research/` 有索引 README，每个任务目录有日期名与 00- 入口。"""
    research = root / "research"
    if not research.is_dir():
        return []
    findings: list[Finding] = []
    if not (research / "README.md").is_file():
        findings.append(
            Finding(
                "FAIL",
                "research/README.md",
                "缺少调研索引",
                "补 README.md：一次调研一行，指向任务目录",
            )
        )
    for entry in sorted(research.iterdir()):
        if skipped(entry) or not entry.is_dir():
            continue
        if RESEARCH_TASK_NAME.match(entry.name) is None:
            findings.append(
                Finding(
                    "FAIL",
                    f"research/{entry.name}/",
                    "调研目录名不是 YYYY-MM-DD-主题",
                    "按日期重命名",
                )
            )
        if not any(entry.glob(RESEARCH_ENTRY)):
            findings.append(
                Finding(
                    "FAIL",
                    f"research/{entry.name}/",
                    "缺少入口文件 00-*.md",
                    "补 00-README.md：问题、范围、结论摘要",
                )
            )
    return findings


def frontmatter_name(path: Path) -> str | None:
    """读 SKILL.md 的 frontmatter name；没有 frontmatter 或没有该键返回 None。"""
    text = path.read_text(encoding="utf-8", errors="replace")
    if not text.startswith("---"):
        return None
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None
    for raw in parts[1].splitlines():
        key, separator, value = raw.partition(":")
        if separator and key.strip() == "name":
            return value.strip().strip('"').strip("'")
    return None


def check_skills(root: Path) -> list[Finding]:
    """`skills/<name>/SKILL.md` 存在，且 frontmatter name 与目录名一致。"""
    skills = root / "skills"
    if not skills.is_dir():
        return []
    findings: list[Finding] = []
    for entry in sorted(skills.iterdir()):
        if skipped(entry) or not entry.is_dir():
            continue
        skill_file = entry / "SKILL.md"
        if not skill_file.is_file():
            findings.append(
                Finding(
                    "FAIL", f"skills/{entry.name}/", "缺少 SKILL.md", "补 SKILL.md，文件名固定大写"
                )
            )
            continue
        declared = frontmatter_name(skill_file)
        if declared != entry.name:
            findings.append(
                Finding(
                    "FAIL",
                    f"skills/{entry.name}/SKILL.md",
                    f"frontmatter name 为 {declared!r}，与目录名不一致",
                    "把 name 改成目录名",
                )
            )
    return findings


def check_evals(root: Path) -> list[Finding]:
    """`evals/<name>/` 必须有同名技能或 `scripts/<name>.py`，孤立评测目录不允许存在。"""
    evals = root / "evals"
    if not evals.is_dir():
        return []
    findings: list[Finding] = []
    for entry in sorted(evals.iterdir()):
        if skipped(entry) or not entry.is_dir():
            continue
        name = entry.name
        if (root / "skills" / name).is_dir() or (root / "scripts" / f"{name}.py").is_file():
            continue
        findings.append(
            Finding(
                "FAIL",
                f"evals/{name}/",
                "没有同名技能或 scripts/<name>.py",
                "改名成对应技能或工具，或删掉该评测目录",
            )
        )
    return findings


def collect(root: Path) -> tuple[list[Finding], int, list[str]]:
    """跑全部检查；条件项目录不存在时记一条跳过说明，不静默。"""
    findings, scanned = check_top(root)
    findings.extend(check_adr(root))
    findings.extend(check_scripts(root))
    skipped_dirs = [
        f"{name}/（目录不存在）"
        for name in ("research", "skills", "evals")
        if not (root / name).is_dir()
    ]
    findings.extend(check_research(root))
    findings.extend(check_skills(root))
    findings.extend(check_evals(root))
    return findings, scanned, skipped_dirs


def report(findings: list[Finding], scanned: int, skipped_dirs: list[str]) -> int:
    """按现有检查器的风格打印：违规逐条给改法，告警点明原因但不改退出码。"""
    for name in skipped_dirs:
        print(f"跳过：{name}")
    fails = [item for item in findings if item.level == "FAIL"]
    warns = [item for item in findings if item.level == "WARN"]
    for item in fails:
        print(f"  {item.where}：{item.problem}")
        print(f"    改法：{item.fix}")
    for item in warns:
        print(f"  WARN {item.where}：{item.problem}（不阻断）")
    if fails:
        print(
            f"结构白名单：FAIL（扫描 {scanned} 个顶层条目，{len(fails)} 处违规，{len(warns)} 条告警）"
        )
        return 1
    if warns:
        print(f"结构白名单：PASS（扫描 {scanned} 个顶层条目，{len(warns)} 条告警）")
    else:
        print(f"结构白名单：PASS（扫描 {scanned} 个顶层条目）")
    return 0


def main(argv: list[str] | None = None) -> int:
    """入口：解析根目录、跑检查、给退出码。"""
    parser = argparse.ArgumentParser(
        description="检查项目结构白名单：顶层目录与根文件、ADR 命名与编号、scripts/ 平铺"
    )
    parser.add_argument("root", nargs="?", default=".", help="仓库根，默认当前目录")
    args = parser.parse_args(argv)
    root = Path(args.root)
    if not root.is_dir():
        print(f"根目录不存在或不是目录：{args.root}", file=sys.stderr)
        return 2
    findings, scanned, skipped_dirs = collect(root)
    return report(findings, scanned, skipped_dirs)


if __name__ == "__main__":
    sys.exit(main())
