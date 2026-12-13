#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""受管事实的单一真源检查器：同一事实全仓只允许一个数字，其余出现必须与真源一致。

扫描范围是仓库根下的全部 Markdown（``.md``），按目录名跳过归档、隐藏工具目录与
两处真源目录；``--docs-dir`` 只决定真源的缺省位置，不改变扫描范围。白名单是 TOML
文件（``--facts``），真源由每条目的 ``value_source = "<文件>:<键>"``
指定。抓的是「已经漂移过或一改就要同步多处」的数字，不是所有数字——白名单超过
10 条就会变成误报机器，那时该删条目而不是加豁免。

用法：
    python tools/check_single_source.py [--root .] [--facts 白名单.toml]
        [--docs-dir docs] [--evidence-dir 目录] [--generated-dir 目录] [--selftest]

退出码：
    0  无红线
    1  有红线
    2  白名单或真源不可读
"""

from __future__ import annotations

import argparse
import contextlib
import io
import re
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_ROOT = "."
DEFAULT_DOCS = "docs"
DEFAULT_FACTS_NAME = "guarded_facts.toml"
SKIP_PARTS = frozenset(
    {
        ".git",
        ".agents",
        ".dsh-memory",
        ".dsh-pilot",
        ".research",
        ".trae",
        "node_modules",
        "archive",
    }
)
FENCE = re.compile(r"^\s*(?:```|~~~)")
MAX_FACTS = 10

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


@dataclass(frozen=True, slots=True)
class Scope:
    """一次核对的范围：仓库根、文档根与两处真源目录。"""

    root: Path
    docs: Path
    evidence: Path
    generated: Path


@dataclass(frozen=True, slots=True)
class Fact:
    """一条受管事实：名字、找出提及它的正则、真源里的期望值与真源文件。"""

    name: str
    pattern: re.Pattern[str]
    expected: object
    source: Path

    def accepts(self, token: str) -> bool:
        """判断行内数字是否与真源一致；计数允许千分位，版本按字面比。"""
        if isinstance(self.expected, int):
            digits = token.replace(",", "")
            return digits.isdigit() and int(digits) == self.expected
        return token == str(self.expected)


@dataclass(frozen=True, slots=True)
class Red:
    """一条红线：位置、事实名、期望与实际。"""

    path: Path
    line: int
    fact: str
    expected: str
    actual: str

    def render(self, root: Path) -> str:
        """渲染一行；能相对仓库根就相对，跨盘跑时退回原样。"""
        shown = self.path.relative_to(root) if self.path.is_relative_to(root) else self.path
        return f"[single-source] {shown.as_posix()}:{self.line} {self.fact} 期望={self.expected} 实际={self.actual}"


def resolve_under(base: Path, raw: str) -> Path:
    """相对路径挂在 base 下，绝对路径原样保留。"""
    path = Path(raw)
    return path if path.is_absolute() else base / path


def build_scope(root_raw: str, docs_raw: str, evidence: str | None, generated: str | None) -> Scope:
    """把命令行参数收成一次核对的范围；真源目录缺省挂在文档根下。"""
    root = Path(root_raw).resolve()
    docs = resolve_under(root, docs_raw).resolve()
    evidence_dir = Path(evidence).resolve() if evidence else docs / "evidence"
    generated_dir = Path(generated).resolve() if generated else docs / "_generated"
    return Scope(root=root, docs=docs, evidence=evidence_dir, generated=generated_dir)


def docs_prefix(scope: Scope) -> str:
    """文档根相对仓库根的前缀，用于判断 value_source 是否已经带目录。"""
    try:
        return scope.docs.relative_to(scope.root).as_posix()
    except ValueError:
        return scope.docs.name


def expected_value(source: str, scope: Scope) -> tuple[object, Path]:
    """把 ``<文件>:<键>`` 解析成真源值与真源文件路径。"""
    path_part, _, key = source.rpartition(":")
    if not path_part or not key:
        raise ValueError(f"value_source 缺少「文件:键」形式：{source}")
    candidates = [scope.root / path_part]
    prefix = docs_prefix(scope)
    if not Path(path_part).is_absolute() and not path_part.startswith(prefix + "/"):
        candidates.append(scope.docs / path_part)
    for candidate in candidates:
        if candidate.is_file():
            data = tomllib.loads(candidate.read_text(encoding="utf-8"))
            if key not in data:
                raise ValueError(f"{candidate} 里没有键 {key}")
            return data[key], candidate.resolve()
    raise ValueError(f"找不到真源文件：{path_part}")


def load_facts(facts_path: Path, scope: Scope) -> list[Fact]:
    """读取白名单；超过上限直接失败，逼作者删条目而不是加豁免。"""
    data = tomllib.loads(facts_path.read_text(encoding="utf-8"))
    entries = data.get("fact", [])
    if len(entries) > MAX_FACTS:
        raise ValueError(f"白名单 {len(entries)} 条，超过上限 {MAX_FACTS}：先删最不痛的条目")
    facts: list[Fact] = []
    for entry in entries:
        expected, source = expected_value(str(entry["value_source"]), scope)
        facts.append(Fact(str(entry["name"]), re.compile(str(entry["pattern"])), expected, source))
    return facts


def exempt(path: Path, scope: Scope) -> bool:
    """真源目录不参与核对：那里的数字就是真源本身。"""
    resolved = path.resolve()
    return resolved.is_relative_to(scope.evidence) or resolved.is_relative_to(scope.generated)


def markdown_files(scope: Scope) -> list[Path]:
    """列出需要核对的 Markdown：仓库根下全部 .md，跳过归档、隐藏工具目录与真源目录。"""
    found: list[Path] = []
    for path in sorted(scope.root.rglob("*.md")):
        parts = set(path.relative_to(scope.root).parts)
        if parts & SKIP_PARTS or exempt(path, scope):
            continue
        found.append(path)
    return found


def scan_file(path: Path, facts: list[Fact], scope: Scope) -> list[Red]:
    """扫一篇：代码块里的数字是示例而非口径，逐行跳过。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as error:
        return [Red(path, 1, "unreadable", "", str(error))]
    reds: list[Red] = []
    in_fence = False
    resolved = path.resolve()
    for number, line in enumerate(text.splitlines(), start=1):
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for fact in facts:
            if resolved == fact.source:
                continue
            match = fact.pattern.search(line)
            if match is None:
                continue
            token = match.group("value")
            if not fact.accepts(token):
                reds.append(Red(path, number, fact.name, str(fact.expected), token))
    return reds


def collect(scope: Scope, facts: list[Fact]) -> list[Red]:
    """逐篇核对，输出顺序与文件顺序一致，保证同一输入结果稳定。"""
    reds: list[Red] = []
    for path in markdown_files(scope):
        reds.extend(scan_file(path, facts, scope))
    return reds


def report(files: list[Path], facts: list[Fact], reds: list[Red], scope: Scope) -> None:
    """打印总览、逐条红线与按事实统计。"""
    print(f"受管事实单一真源检查：{len(files)} 篇，{len(facts)} 条事实，红线 {len(reds)} 条")
    for red in reds:
        print(red.render(scope.root))
    counts: dict[str, int] = {}
    for red in reds:
        counts[red.fact] = counts.get(red.fact, 0) + 1
    if counts:
        print("按事实：" + "、".join(f"{name}={count}" for name, count in sorted(counts.items())))


FACT_TEMPLATE = r"""[[fact]]
name = '版本'
pattern = '版本 (?P<value>\d+)'
value_source = 'docs/evidence/baselines.toml:current'
"""
SELFTEST_CASES = (
    ("合法", "note.md", "当前版本 2。", 0, ""),
    ("违规", "note.md", "当前版本 3。", 1, "[single-source]"),
    ("豁免", "evidence/note.md", "当前版本 3。", 0, ""),
)


def write_case(root: Path, relative_note: str, body: str) -> None:
    """造一个最小项目：白名单、真源与一篇待检文档。"""
    evidence = root / "docs" / "evidence"
    evidence.mkdir(parents=True)
    (evidence / "baselines.toml").write_text('current = "2"\n', encoding="utf-8")
    (root / DEFAULT_FACTS_NAME).write_text(FACT_TEMPLATE, encoding="utf-8")
    note = root / "docs" / relative_note
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(f"# 说明\n\n{body}\n", encoding="utf-8")


def run_quiet(argv: list[str]) -> tuple[int, str]:
    """跑一次主流程并捕获输出，供自检断言退出码与命中标记。"""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = main(argv)
    return code, buffer.getvalue()


def selftest() -> int:
    """用临时项目造三类样例，核对退出码与命中标记。"""
    ok = True
    with tempfile.TemporaryDirectory() as raw:
        base = Path(raw)
        for label, relative, body, expect_code, expect_marker in SELFTEST_CASES:
            root = base / label
            write_case(root, relative, body)
            code, output = run_quiet(
                ["--root", str(root), "--facts", str(root / DEFAULT_FACTS_NAME)]
            )
            passed = code == expect_code and expect_marker in output
            ok = ok and passed
            print(f"自检 {'PASS' if passed else 'FAIL'}  {label}  退出码={code} 期望={expect_code}")
    print("自检结果：" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    """入口：加载白名单、扫描并给出退出码。"""
    parser = argparse.ArgumentParser(description="检查受管事实是否只有一个真源")
    parser.add_argument("--root", default=DEFAULT_ROOT, help="仓库根，默认当前目录")
    parser.add_argument("--facts", help="白名单 TOML，默认本脚本同目录的 guarded_facts.toml")
    parser.add_argument("--docs-dir", default=DEFAULT_DOCS, help="文档目录，相对仓库根，默认 docs")
    parser.add_argument("--evidence-dir", help="真源目录，默认 <docs-dir>/evidence")
    parser.add_argument("--generated-dir", help="生成物目录，默认 <docs-dir>/_generated")
    parser.add_argument("--selftest", action="store_true", help="内置样例自检")
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    facts_path = (
        Path(args.facts) if args.facts else Path(__file__).resolve().parent / DEFAULT_FACTS_NAME
    )
    scope = build_scope(args.root, args.docs_dir, args.evidence_dir, args.generated_dir)
    try:
        facts = load_facts(facts_path, scope)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as error:
        print(f"白名单加载失败：{error}")
        return 2
    files = markdown_files(scope)
    reds = collect(scope, facts)
    report(files, facts, reds, scope)
    return 1 if reds else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
