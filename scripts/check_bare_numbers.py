#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""裸数字检查器：文档里可漂移的量化事实必须自带行内出处。

量化事实（用例数、耗时、版本、内存、百分比、金额）失效很快，正文里一个没有
出处的数字，读者无法判断它属于哪一次实测、什么时候会过期，于是只能照抄，抄错
的概率随副本数量上升。本检查器只判机械可判的部分：命中上述形态、同一行却没有
``[src:evidence/...md]`` 或 ``[src:_generated/...md]`` 的，判红。

代码块、行首列表序号、标题编号、表格分隔行、HTML 注释与日期里的数字都不承载
量化事实，不参与判定。

用法：
    python tools/check_bare_numbers.py [--docs-dir docs] [--evidence-dir 目录]
        [--generated-dir 目录] [--exempt-file 文件名] [--selftest]

退出码：
    0  无红线
    1  有红线
    2  目录不存在等用法或环境错误
"""

from __future__ import annotations

import argparse
import contextlib
import io
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DOCS = "docs"
# 状态页记的是验收与欠账数字，同属豁免；其余豁免目录见 Scope。
DEFAULT_EXEMPT_FILES = frozenset({"状态-任务与技术债.md"})

# 出处写成行内标记，且只认证据区与生成物两种前缀，防止随意引用正文。
SRC_TEMPLATE = r"\[src:(?:{dirs})/[^\]]*\.md\]"

# 日期是时间事实，不是数量事实；先抹成等长空白，避免时长等形态误吞日期片段。
DATE_RE = re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}")
INLINE_COMMENT_RE = re.compile(r"<!--.*?-->")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
HEADING_RE = re.compile(r"^(#{1,6}\s+)")
# 标题编号有两种写法：「3.」「3)」单级编号，与「3.2」多级编号；后者不带标点也算编号。
HEADING_NUMBER_RE = re.compile(r"^(?:\d+(?:\.\d+)+\s*|\d+[.、)）]\s*)")
LIST_MARKER_RE = re.compile(r"^\s*\d+[.)]\s+")

# 顺序即优先级：带单位的形态先匹配，版本最后查，避免「3.12 小时」被报成两处。
FORMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("计数", re.compile(r"\d+\s*(?:个|条|篇|例|次|份)")),
    ("时长", re.compile(r"\d+(?:\.\d+)?\s*(?:秒|分钟|小时|天)")),
    ("内存", re.compile(r"\d+(?:\.\d+)?\s*(?:MB|GB)")),
    ("百分比", re.compile(r"\d+(?:\.\d+)?\s*%")),
    ("金额", re.compile(r"¥\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*元")),
    ("版本", re.compile(r"(?<![\d.])\d+\.\d+(?:\.\d+)?(?![\d.])")),
)
FORM_ORDER = tuple(form for form, _ in FORMS)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


@dataclass(frozen=True, slots=True)
class Scope:
    """一次扫描的目录范围：文档根、两处豁免目录、整页豁免文件名与出处前缀。"""

    docs: Path
    evidence: Path
    generated: Path
    exempt_files: frozenset[str]
    src_re: re.Pattern[str]

    def is_exempt(self, path: Path) -> bool:
        """判定豁免：证据目录、生成物目录与整页豁免文件不在检查范围内。"""
        if path.name in self.exempt_files:
            return True
        resolved = path.resolve()
        return resolved.is_relative_to(self.evidence) or resolved.is_relative_to(self.generated)


@dataclass(frozen=True, slots=True)
class Hit:
    """一处命中：行内起始列、形态与原文片段。"""

    start: int
    form: str
    text: str


@dataclass(frozen=True, slots=True)
class Red:
    """一条红线：位置、形态与给人看的说明。"""

    path: Path
    line: int
    form: str
    text: str

    def render(self) -> str:
        """按门禁输出格式渲染一行，路径尽量相对当前目录以对号入座。"""
        return (
            f"[bare-number] {_shown(self.path)}:{self.line}"
            f" 命中「{self.text}」，缺少 [src:...] 出处"
        )


def _shown(path: Path) -> str:
    """报告用的路径：能相对当前目录就相对，否则原样，保证在别处跑也可读。"""
    try:
        return path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def src_pattern(docs: Path, evidence: Path, generated: Path) -> re.Pattern[str]:
    """出处前缀取两种豁免目录相对文档根的名字，目录搬家时前缀跟着走。"""
    names: list[str] = []
    for directory in (evidence, generated):
        resolved = directory.resolve()
        try:
            names.append(resolved.relative_to(docs.resolve()).as_posix())
        except ValueError:
            names.append(resolved.name)
    joined = "|".join(re.escape(name) for name in names)
    return re.compile(SRC_TEMPLATE.format(dirs=joined))


def build_scope(docs: Path, evidence: str | None, generated: str | None, extra: list[str]) -> Scope:
    """把命令行参数收成一次扫描的范围；两个豁免目录缺省挂在文档根下。"""
    evidence_dir = Path(evidence).resolve() if evidence else docs.resolve() / "evidence"
    generated_dir = Path(generated).resolve() if generated else docs.resolve() / "_generated"
    return Scope(
        docs=docs,
        evidence=evidence_dir,
        generated=generated_dir,
        exempt_files=DEFAULT_EXEMPT_FILES | frozenset(extra),
        src_re=src_pattern(docs, evidence_dir, generated_dir),
    )


def find_hits(line: str) -> list[Hit]:
    """取一行里全部形态命中，按行内位置排序；先到先占，同一片段只报一次。"""
    masked = DATE_RE.sub(lambda match: " " * len(match.group()), line)
    taken: list[tuple[int, int]] = []
    hits: list[Hit] = []
    for form, pattern in FORMS:
        for match in pattern.finditer(masked):
            start, end = match.span()
            if any(start < taken_end and taken_start < end for taken_start, taken_end in taken):
                continue
            taken.append((start, end))
            hits.append(Hit(start, form, match.group().strip()))
    hits.sort(key=lambda hit: hit.start)
    return hits


def is_table_separator(line: str) -> bool:
    """表格分隔行（``|---|:--:|``）只由标点组成，整行没有事实，不扫。"""
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    return bool(cells) and all(re.fullmatch(r":?-+:?", cell) for cell in cells)


def strip_numbering(line: str) -> str:
    """去掉行首列表序号与标题编号：它们是排版序号，不是量化事实。"""
    heading = HEADING_RE.match(line)
    if heading is not None:
        rest = line[heading.end() :]
        return heading.group(1) + HEADING_NUMBER_RE.sub("", rest, count=1)
    return LIST_MARKER_RE.sub("", line, count=1)


def visible_text(line: str, in_comment: bool) -> tuple[str, bool]:
    """剥掉 HTML 注释，返回该行可见正文与行末注释状态。"""
    if in_comment:
        if "-->" not in line:
            return "", True
        line = line.split("-->", 1)[1]
    line = INLINE_COMMENT_RE.sub("", line)
    if "<!--" in line:
        return line.split("<!--", 1)[0], True
    return line, False


def scan_lines(path: Path, lines: list[str], scope: Scope) -> list[Red]:
    """逐行扫描：围栏代码块内跳过，其余可见行按形态查同行出处。"""
    reds: list[Red] = []
    fence: str | None = None
    in_comment = False
    for number, raw in enumerate(lines, start=1):
        if fence is not None:
            if raw.lstrip().startswith(fence):
                fence = None
            continue
        line, in_comment = visible_text(raw, in_comment)
        fence_match = FENCE_RE.match(line)
        if fence_match is not None:
            fence = fence_match.group(1)
            continue
        if scope.src_re.search(line) or is_table_separator(line):
            continue
        reds.extend(
            Red(path, number, hit.form, hit.text) for hit in find_hits(strip_numbering(line))
        )
    return reds


def check_file(path: Path, scope: Scope) -> list[Red]:
    """读一篇并扫描；读不了也算一条红线，否则文档会静默漏检。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as error:
        return [Red(path, 1, "读取失败", str(error))]
    return scan_lines(path, text.splitlines(), scope)


def print_by_form(reds: list[Red]) -> None:
    """按形态汇总；固定顺序输出，便于不同次运行之间直接对比。"""
    counts = {form: 0 for form in FORM_ORDER}
    for red in reds:
        if red.form in counts:
            counts[red.form] += 1
    shown = "、".join(f"{form}={counts[form]}" for form in FORM_ORDER if counts[form])
    print("按形态：" + (shown or "无"))


SELFTEST_CASES = (
    ("合法", "note.md", "耗时 3 秒。[src:evidence/baselines.md]", 0, ""),
    ("违规", "note.md", "耗时 3 秒。", 1, "bare-number"),
    ("豁免", "evidence/note.md", "耗时 3 秒。", 0, ""),
)


def run_quiet(argv: list[str]) -> tuple[int, str]:
    """跑一次主流程并捕获输出，供自检断言退出码与命中标记。"""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = main(argv)
    return code, buffer.getvalue()


def selftest() -> int:
    """用临时目录造三类样例，核对退出码与命中标记。"""
    ok = True
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        for label, relative, body, expect_code, expect_marker in SELFTEST_CASES:
            docs = root / label / "docs"
            note = docs / relative
            note.parent.mkdir(parents=True)
            note.write_text(f"# 概览\n\n{body}\n", encoding="utf-8")
            code, output = run_quiet(["--docs-dir", str(docs)])
            passed = code == expect_code and expect_marker in output
            ok = ok and passed
            print(f"自检 {'PASS' if passed else 'FAIL'}  {label}  退出码={code} 期望={expect_code}")
    print("自检结果：" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    """入口：扫描目标目录下全部 Markdown 并给出退出码。"""
    parser = argparse.ArgumentParser(description="检查文档里的量化事实是否自带出处")
    parser.add_argument("--docs-dir", default=DEFAULT_DOCS, help="文档目录，默认 docs")
    parser.add_argument("--evidence-dir", help="证据目录，默认 <docs-dir>/evidence")
    parser.add_argument("--generated-dir", help="生成物目录，默认 <docs-dir>/_generated")
    parser.add_argument("--exempt-file", action="append", default=[], help="整页豁免文件名，可重复")
    parser.add_argument("--selftest", action="store_true", help="内置样例自检")
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    target = Path(args.docs_dir)
    if not target.is_dir():
        print(f"找不到文档目录：{target}")
        return 2
    scope = build_scope(target, args.evidence_dir, args.generated_dir, args.exempt_file)
    files = sorted(target.rglob("*.md"))
    reds: list[Red] = []
    for path in files:
        if not scope.is_exempt(path):
            reds.extend(check_file(path, scope))
    print(f"裸数字检查：{len(files)} 篇，红线 {len(reds)} 条")
    for red in reds:
        print(red.render())
    print_by_form(reds)
    return 1 if reds else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
