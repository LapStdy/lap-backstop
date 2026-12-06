#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文档链接一致性检查器：相对链接目标必须存在，篇号式链接文本必须与目标同号。

两类红线：
- 目标存在性：``[文本](相对路径)`` 与 ``[文本](相对路径#锚点)`` 按当前文件目录解析，
  目标不存在即红；http(s)、mailto 与纯锚点 ``#...`` 指向仓外或本文，不属本检查。
- 篇号一致性：链接指向 docs 下某 .md，且链接文本是篇号引用（``[05]``、``[05 ·]``、
  ``[05 篇]``、``[05 数据模型]``），取目标篇首 ``# NN ·`` 的 NN 比较，不等即红。
  文件名式引用（``[05-数据模型.md]``、``[05:244]``）的编号属于文件名或行号，与逻辑
  篇号无关，只判存在性；目标在 ADR 或 archive/ 下的同理。

用法：
    python scripts/check_doc_links.py [--docs-dir docs] [--selftest]

退出码：
    0  无红线
    1  有红线
    2  文档目录不存在等用法或环境错误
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
SKIP_PARTS = frozenset({"archive", ".agents"})
EXTERNAL_PREFIXES = ("http://", "https://", "mailto:", "#")
NUMBERED_HEADING = re.compile(r"^#\s+(\d{2})\s+·")
LINK = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)")
LOGICAL_TEXT = re.compile(r"^(\d{2})(?=$|[\s·])")
ADR_TEXT = re.compile(r"^(?:\d{4}-|ADR)")
ADR_PARTS = frozenset({"adr", "archive"})

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, OSError, ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Link:
    """一条待判定的 Markdown 链接：出处、行号、链接文本与目标。"""

    source: Path
    line: int
    text: str
    target: str


@dataclass(frozen=True, slots=True)
class Red:
    """一条红线：位置、类型与给人看的说明。"""

    path: Path
    line: int
    kind: str
    detail: str

    def render(self, base: Path) -> str:
        """按门禁输出格式渲染一行；能相对当前目录就相对，便于对号入座。"""
        shown = self.path
        if self.path.is_relative_to(base):
            shown = self.path.relative_to(base)
        return f"[doc-link] {shown.as_posix()}:{self.line} {self.detail}"


def numbered_heading(path: Path) -> str | None:
    """取一篇文档首个 ``# NN ·`` 标题里的编号；没有编号标题返回 None。"""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for line in lines:
        matched = NUMBERED_HEADING.match(line)
        if matched is not None:
            return matched.group(1)
    return None


def relative_parts(path: Path, docs_root: Path) -> tuple[str, ...] | None:
    """目标相对文档目录的路径段；目录外的目标返回 None。"""
    try:
        return path.resolve().relative_to(docs_root.resolve()).parts
    except ValueError:
        return None


def number_red(link: Link, dest: Path, docs_root: Path) -> Red | None:
    """篇号式文本与目标篇首编号不一致即红；文件名式与 ADR/归档目标放行。"""
    matched = LOGICAL_TEXT.match(link.text.strip())
    if matched is None or not dest.is_file() or dest.suffix.lower() != ".md":
        return None
    parts = relative_parts(dest, docs_root)
    if parts is None:
        return None
    if ADR_TEXT.match(link.text.strip()) or ADR_PARTS.intersection(parts[:-1]):
        return None
    heading = numbered_heading(dest)
    if heading is None:
        return Red(
            link.source, link.line, "number", f"目标缺「# NN ·」篇首，无法核对篇号：{link.target}"
        )
    if heading == matched.group(1):
        return None
    return Red(
        link.source,
        link.line,
        "number",
        f"篇号不符：文本 {matched.group(1)}，目标篇首 {heading}（{link.target}）",
    )


def target_red(link: Link, docs_root: Path) -> Red | None:
    """一条链接的判定：先判目标存在，再判篇号一致性；跳过仓外与纯锚点。"""
    raw = link.target
    if raw.startswith(EXTERNAL_PREFIXES):
        return None
    path_part, _, _anchor = raw.partition("#")
    if not path_part:
        return None
    dest = link.source.parent / path_part
    if not dest.exists():
        return Red(link.source, link.line, "missing", f"链接目标不存在：{raw}")
    return number_red(link, dest, docs_root)


def scan_file(path: Path, docs_root: Path) -> tuple[list[Red], int]:
    """扫一篇：跳过围栏代码块，逐条链接判红线；返回红线与该篇链接数。"""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        return [Red(path, 1, "unreadable", str(error))], 0
    reds: list[Red] = []
    links = 0
    fence: str | None = None
    for number, line in enumerate(lines, start=1):
        stripped = line.strip()
        if fence is not None:
            if stripped.startswith(fence):
                fence = None
            continue
        if stripped.startswith(("```", "~~~")):
            fence = stripped[:3]
            continue
        for matched in LINK.finditer(line):
            links += 1
            red = target_red(Link(path, number, matched.group(1), matched.group(2)), docs_root)
            if red is not None:
                reds.append(red)
    return reds, links


def collect(target: Path) -> tuple[list[Path], int, list[Red]]:
    """扫目标目录下全部 Markdown（跳过归档与工作树池），返回篇数、链接数与红线。"""
    docs_root = target.resolve()
    files = sorted(
        path
        for path in target.rglob("*.md")
        if not SKIP_PARTS.intersection(path.relative_to(target).parts)
    )
    reds: list[Red] = []
    links = 0
    for path in files:
        file_reds, file_links = scan_file(path, docs_root)
        reds.extend(file_reds)
        links += file_links
    return files, links, reds


def report(files: list[Path], links: int, reds: list[Red], base: Path) -> None:
    """打印总量、逐条红线与按类型统计。"""
    print(f"文档链接检查：{len(files)} 篇，相对链接 {links} 条，红线 {len(reds)} 条")
    for red in reds:
        print(red.render(base))
    counts: dict[str, int] = {}
    for red in reds:
        counts[red.kind] = counts.get(red.kind, 0) + 1
    if counts:
        print("按类型：" + "、".join(f"{kind}={count}" for kind, count in sorted(counts.items())))


SELFTEST_CASES = (
    ("合法", "[05](05-插件.md)\n", "05-插件.md", "# 05 · 插件\n", 0),
    ("目标缺失", "[05](06-缺失.md)\n", None, None, 1),
    ("篇号不符", "[05](06-插件.md)\n", "06-插件.md", "# 06 · 插件\n", 1),
)


def run_quiet(argv: list[str]) -> tuple[int, str]:
    """跑一次主流程并捕获输出，供自检断言退出码。"""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = main(argv)
    return code, buffer.getvalue()


def selftest() -> int:
    """用临时目录造三组样例，核对合法放行与两类红线。"""
    ok = True
    with tempfile.TemporaryDirectory() as raw:
        for label, body, target_name, heading, expect_code in SELFTEST_CASES:
            docs = Path(raw) / label / "docs"
            docs.mkdir(parents=True)
            (docs / "00-索引.md").write_text(body, encoding="utf-8")
            if target_name is not None:
                (docs / target_name).write_text(heading, encoding="utf-8")
            code, _output = run_quiet(["--docs-dir", str(docs)])
            passed = code == expect_code
            ok = ok and passed
            print(f"自检 {'PASS' if passed else 'FAIL'}  {label}  退出码={code} 期望={expect_code}")
    print("自检结果：" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    """入口：扫描目标目录下全部 Markdown 并给出退出码。"""
    parser = argparse.ArgumentParser(description="检查文档相对链接的目标存在性与篇号一致性")
    parser.add_argument("--docs-dir", default=DEFAULT_DOCS, help="文档目录，默认 docs")
    parser.add_argument("--selftest", action="store_true", help="内置样例自检")
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    target = Path(args.docs_dir)
    if not target.is_dir():
        print(f"找不到文档目录：{target}")
        return 2
    files, links, reds = collect(target)
    report(files, links, reds, Path.cwd())
    return 1 if reds else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
