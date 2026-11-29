#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文档性质检查器：每篇文档首行声明性质，正文语汇不得越界。

性质是读者判断一篇文档可信前提的依据：``spec`` 讲已实现的约束，``plan`` 讲尚未
实现的东西，``evidence`` 讲带条件的实测。三者混写会让读者把规划当现状。本检查器
只判机械可判的部分。

用法：
    python tools/check_doc_nature.py [--docs-dir docs] [--selftest]

退出码：
    0  全部合规
    1  有红线
    2  目录不存在等用法或环境错误
"""

from __future__ import annotations

import argparse
import contextlib
import io
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ALLOWED = ("spec", "plan", "evidence")
SPEC_FORBIDDEN = ("规划", "待定", "未实现", "todo")
PLAN_FORBIDDEN = ("已实现", "已落地")
TAG_OPEN = "<!--"
TAG_CLOSE = "-->"
PREFIX = "nature:"
DEFAULT_DOCS = "docs"

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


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
        return f"[{self.kind}] {shown.as_posix()}:{self.line} {self.detail}"


def declared_nature(first_line: str) -> str | None:
    """从首行取性质声明；不是 ``<!-- nature: x -->`` 形态时返回 None。"""
    stripped = first_line.strip()
    if not (stripped.startswith(TAG_OPEN) and stripped.endswith(TAG_CLOSE)):
        return None
    inner = stripped[len(TAG_OPEN) : -len(TAG_CLOSE)].strip()
    if not inner.startswith(PREFIX):
        return None
    return inner[len(PREFIX) :].strip()


def scan_words(path: Path, lines: list[str], nature: str) -> list[Red]:
    """扫正文里的越界语汇：spec 不许写打算做的事，plan 不许写做完的事。"""
    if nature == "evidence":
        return []
    forbidden = SPEC_FORBIDDEN if nature == "spec" else PLAN_FORBIDDEN
    reds: list[Red] = []
    for number, text in enumerate(lines[1:], start=2):
        lowered = text.lower()
        for word in forbidden:
            if word.lower() in lowered:
                reds.append(Red(path, number, "nature-word", f"{nature} 篇出现「{word}」"))
    return reds


def check_file(path: Path) -> list[Red]:
    """检查一篇：缺声明、声明非法、或语汇越界，都算红线。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as error:
        return [Red(path, 1, "unreadable", str(error))]
    lines = text.splitlines()
    if not lines:
        return [Red(path, 1, "missing-nature", "空文件，无性质声明")]
    nature = declared_nature(lines[0])
    if nature is None:
        return [Red(path, 1, "missing-nature", "首行缺少 <!-- nature: spec|plan|evidence -->")]
    if nature not in ALLOWED:
        return [Red(path, 1, "invalid-nature", f"性质「{nature}」不在 {ALLOWED} 内")]
    return scan_words(path, lines, nature)


def collect(target: Path) -> tuple[list[Path], list[Red]]:
    """逐篇检查并按路径排序，保证同一输入输出稳定。"""
    files = sorted(target.rglob("*.md"))
    reds: list[Red] = []
    for path in files:
        reds.extend(check_file(path))
    return files, reds


def report(files: list[Path], reds: list[Red], base: Path) -> None:
    """打印总览、逐条红线与按类型统计。"""
    print(f"文档性质检查：{len(files)} 篇，红线 {len(reds)} 条")
    for red in reds:
        print(red.render(base))
    counts: dict[str, int] = {}
    for red in reds:
        counts[red.kind] = counts.get(red.kind, 0) + 1
    if counts:
        print("按类型：" + "、".join(f"{kind}={count}" for kind, count in sorted(counts.items())))


SELFTEST_CASES = (
    ("合法", "spec", "接口边界已由调用方校验。", 0, ""),
    ("违规", "spec", "规划中的能力。", 1, "nature-word"),
    ("豁免", "evidence", "规划中的能力。", 0, ""),
)


def run_quiet(argv: list[str]) -> tuple[int, str]:
    """跑一次主流程并捕获输出，供自检断言退出码与命中类型。"""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = main(argv)
    return code, buffer.getvalue()


def selftest() -> int:
    """用临时目录造三类样例，核对退出码与命中类型。"""
    ok = True
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        for label, nature, body, expect_code, expect_kind in SELFTEST_CASES:
            docs = root / label / "docs"
            docs.mkdir(parents=True)
            (docs / "note.md").write_text(
                f"<!-- nature: {nature} -->\n\n{body}\n", encoding="utf-8"
            )
            code, output = run_quiet(["--docs-dir", str(docs)])
            passed = code == expect_code and expect_kind in output
            ok = ok and passed
            print(f"自检 {'PASS' if passed else 'FAIL'}  {label}  退出码={code} 期望={expect_code}")
    print("自检结果：" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    """入口：扫描目标目录下全部 Markdown 并给出退出码。"""
    parser = argparse.ArgumentParser(description="检查文档首行性质声明与正文越界语汇")
    parser.add_argument("--docs-dir", default=DEFAULT_DOCS, help="文档目录，默认 docs")
    parser.add_argument("--selftest", action="store_true", help="内置样例自检")
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    target = Path(args.docs_dir)
    if not target.is_dir():
        print(f"找不到文档目录：{target}")
        return 2
    files, reds = collect(target)
    report(files, reds, Path.cwd())
    return 1 if reds else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
