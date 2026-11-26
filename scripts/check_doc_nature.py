"""文档性质检查器：每篇 docs/**/*.md 首行声明性质，正文语汇不得越界。

性质是读者判断一篇文档可信前提的依据：``spec`` 讲已实现的约束，``plan`` 讲尚未
实现的东西，``evidence`` 讲带条件的实测。三者混写会让读者把规划当现状，这是本
项目 138 条口径问题里反复出现的一类。本检查器只判机械可判的部分。

用法::

    python scripts/check_doc_nature.py

有红线时退出码 1，并逐条打印 ``文件:行 类型 说明``。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
ALLOWED = ("spec", "plan", "evidence")
SPEC_FORBIDDEN = ("规划", "待定", "未实现", "todo")
PLAN_FORBIDDEN = ("已实现", "已落地")
TAG_OPEN = "<!--"
TAG_CLOSE = "-->"
PREFIX = "nature:"

_reconfigure = getattr(sys.stdout, "reconfigure", None)
if _reconfigure is not None:
    _reconfigure(encoding="utf-8", errors="replace")


@dataclass(frozen=True, slots=True)
class Red:
    """一条红线：位置、类型与给人看的说明。"""

    path: Path
    line: int
    kind: str
    detail: str

    def render(self) -> str:
        shown = self.path
        if self.path.is_relative_to(ROOT):
            shown = self.path.relative_to(ROOT)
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


def scan_words(path: Path, lines: list[str], nature: str, start: int) -> list[Red]:
    """扫正文里的越界语汇：spec 不许写打算做的事，plan 不许写做完的事。"""
    forbidden = SPEC_FORBIDDEN if nature == "spec" else PLAN_FORBIDDEN
    if nature == "evidence":
        return []
    reds: list[Red] = []
    for offset, text in enumerate(lines[start:], start=start + 1):
        lowered = text.lower()
        for word in forbidden:
            if word.lower() in lowered:
                reds.append(Red(path, offset, "nature-word", f"{nature} 篇出现「{word}」"))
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
    return scan_words(path, lines, nature, start=1)


def collect(paths: list[Path]) -> list[Red]:
    """逐篇检查并按路径排序，保证同一输入输出稳定。"""
    reds: list[Red] = []
    for path in sorted(paths):
        reds.extend(check_file(path))
    return reds


def report(files: list[Path], reds: list[Red]) -> None:
    """打印总览、逐条红线与按类型统计。"""
    print(f"文档性质检查：{len(files)} 篇，红线 {len(reds)} 条")
    for red in reds:
        print(red.render())
    counts: dict[str, int] = {}
    for red in reds:
        counts[red.kind] = counts.get(red.kind, 0) + 1
    if counts:
        print("按类型：" + "、".join(f"{kind}={count}" for kind, count in sorted(counts.items())))


def docs_dir(arguments: list[str]) -> Path:
    """取 ``--docs`` 指定的目录，缺省为仓库的 ``docs/``；用于拿样例目录验证检查器本身。"""
    if "--docs" not in arguments:
        return DOCS
    index = arguments.index("--docs")
    if index + 1 >= len(arguments):
        return DOCS
    return Path(arguments[index + 1]).resolve()


def main(argv: list[str] | None = None) -> int:
    """入口：扫描目标目录下全部 Markdown 并给出退出码。"""
    target = docs_dir(list(sys.argv[1:] if argv is None else argv))
    if not target.is_dir():
        print(f"找不到文档目录：{target}")
        return 2
    files = list(target.rglob("*.md"))
    reds = collect(files)
    report(files, reds)
    return 1 if reds else 0


if __name__ == "__main__":
    raise SystemExit(main())
