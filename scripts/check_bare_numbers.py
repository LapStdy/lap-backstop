"""裸数字检查器：文档里可漂移的量化事实必须自带行内出处。

量化事实（用例数、耗时、版本、内存、百分比、金额）失效很快，正文里一个没有
出处的数字，读者无法判断它属于哪一次实测、什么时候会过期，于是只能照抄，抄
错的概率随副本数量上升。本检查器只判机械可判的部分：命中上述形态、同一行却
没有 ``[src:evidence/...md]`` 或 ``[src:_generated/...md]`` 的，判红。

代码块、行首列表序号、标题编号、表格分隔行、HTML 注释与日期里的数字都不承载
量化事实，不参与判定。

用法::

    python scripts/check_bare_numbers.py
    python scripts/check_bare_numbers.py --docs 样例目录

有红线时退出码 1，无红线 0，目录不存在 2。
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"

# 证据区与生成物本来就该写实测数字；状态页记的是验收与欠账数字，同属豁免。
EXEMPT_DIRS = frozenset({"evidence", "_generated"})
EXEMPT_FILES = frozenset({"状态-任务与技术债.md"})

# 出处写成行内标记，且只认证据区与生成物两种前缀，防止随意引用正文。
SRC_RE = re.compile(r"\[src:(?:evidence|_generated)/[^\]]*\.md\]")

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

_reconfigure = getattr(sys.stdout, "reconfigure", None)
if _reconfigure is not None:
    _reconfigure(encoding="utf-8", errors="replace")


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


def scan_lines(path: Path, lines: list[str]) -> list[Red]:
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
        if SRC_RE.search(line) or is_table_separator(line):
            continue
        reds.extend(
            Red(path, number, hit.form, hit.text) for hit in find_hits(strip_numbering(line))
        )
    return reds


def check_file(path: Path) -> list[Red]:
    """读一篇并扫描；读不了也算一条红线，否则文档会静默漏检。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as error:
        return [Red(path, 1, "读取失败", str(error))]
    return scan_lines(path, text.splitlines())


def is_exempt(path: Path, target: Path) -> bool:
    """判定豁免：证据目录、生成物目录与状态页不在本检查器范围内。"""
    if path.name in EXEMPT_FILES:
        return True
    try:
        relative = path.relative_to(target)
    except ValueError:
        return False
    return len(relative.parts) > 1 and relative.parts[0] in EXEMPT_DIRS


def print_by_form(reds: list[Red]) -> None:
    """按形态汇总；固定顺序输出，便于不同次运行之间直接对比。"""
    counts = {form: 0 for form in FORM_ORDER}
    for red in reds:
        if red.form in counts:
            counts[red.form] += 1
    shown = "、".join(f"{form}={counts[form]}" for form in FORM_ORDER if counts[form])
    print("按形态：" + (shown or "无"))


def docs_dir(arguments: list[str]) -> Path:
    """取 ``--docs`` 指定的目录，缺省为仓库的 ``docs/``；用于拿样例目录自证。"""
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
    files = sorted(target.rglob("*.md"))
    reds: list[Red] = []
    for path in files:
        if not is_exempt(path, target):
            reds.extend(check_file(path))
    print(f"裸数字检查：{len(files)} 篇，红线 {len(reds)} 条")
    for red in reds:
        print(red.render())
    print_by_form(reds)
    return 1 if reds else 0


if __name__ == "__main__":
    raise SystemExit(main())
