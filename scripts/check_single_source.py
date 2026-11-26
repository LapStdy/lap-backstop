"""受管事实的单一真源检查器：同一事实全仓只允许一个数字，其余出现必须与真源一致。

白名单在 ``scripts/guarded_facts.toml``，真源取 ``docs/evidence/baselines.toml``。
抓的是「已经漂移过或一改就要同步多处」的数字，不是所有数字——白名单超过 10 条
就会变成误报机器，那时该删条目而不是加豁免。

用法::

    python scripts/check_single_source.py

有红线时退出码 1，并逐条打印 ``文件:行 事实 期望=... 实际=...``。
"""

from __future__ import annotations

import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
FACTS = SCRIPTS / "guarded_facts.toml"
SKIP_PARTS = frozenset({".git", ".agents", ".dsh-memory", "node_modules", "archive"})
EXEMPT_DIRS = ("docs/evidence", "docs/_generated")
FENCE = re.compile(r"^\s*(?:```|~~~)")
MAX_FACTS = 10
_reconfigure = getattr(sys.stdout, "reconfigure", None)
if _reconfigure is not None:
    _reconfigure(encoding="utf-8", errors="replace")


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
        shown = self.path.relative_to(root) if self.path.is_relative_to(root) else self.path
        return f"[single-source] {shown.as_posix()}:{self.line} {self.fact} 期望={self.expected} 实际={self.actual}"


def expected_value(source: str, root: Path) -> tuple[object, Path]:
    """把 ``<文件>:<键>`` 解析成真源值与真源文件路径。"""
    path_part, _, key = source.rpartition(":")
    if not path_part or not key:
        raise ValueError(f"value_source 缺少「文件:键」形式：{source}")
    candidates = [root / path_part]
    if not path_part.startswith("docs/") and not Path(path_part).is_absolute():
        candidates.append(root / "docs" / path_part)
    for candidate in candidates:
        if candidate.is_file():
            data = tomllib.loads(candidate.read_text(encoding="utf-8"))
            if key not in data:
                raise ValueError(f"{candidate} 里没有键 {key}")
            return data[key], candidate.resolve()
    raise ValueError(f"找不到真源文件：{path_part}")


def load_facts(facts_path: Path, root: Path) -> list[Fact]:
    """读取白名单；超过上限直接失败，逼作者删条目而不是加豁免。"""
    data = tomllib.loads(facts_path.read_text(encoding="utf-8"))
    entries = data.get("fact", [])
    if len(entries) > MAX_FACTS:
        raise ValueError(f"白名单 {len(entries)} 条，超过上限 {MAX_FACTS}：先删最不痛的条目")
    facts: list[Fact] = []
    for entry in entries:
        expected, source = expected_value(str(entry["value_source"]), root)
        facts.append(Fact(str(entry["name"]), re.compile(str(entry["pattern"])), expected, source))
    return facts


def exempt(path: Path, root: Path) -> bool:
    """真源目录与历史归档不参与核对：那里的数字就是真源本身。"""
    rel = path.relative_to(root).as_posix()
    return any(rel.startswith(directory + "/") for directory in EXEMPT_DIRS)


def markdown_files(root: Path) -> list[Path]:
    """列出需要核对的 Markdown：跳过归档、隐藏目录与真源目录。"""
    found = []
    for path in sorted(root.rglob("*.md")):
        parts = set(path.relative_to(root).parts)
        if parts & SKIP_PARTS or exempt(path, root):
            continue
        found.append(path)
    return found


def scan_file(path: Path, facts: list[Fact], root: Path) -> list[Red]:
    """扫一篇：代码块里的数字是示例而非口径，逐行跳过。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as error:
        return [Red(path, 1, "unreadable", "", str(error))]
    reds: list[Red] = []
    in_fence = False
    for number, line in enumerate(text.splitlines(), start=1):
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for fact in facts:
            if path.resolve() == fact.source:
                continue
            match = fact.pattern.search(line)
            if match is None:
                continue
            token = match.group("value")
            if not fact.accepts(token):
                reds.append(Red(path, number, fact.name, str(fact.expected), token))
    return reds


def collect(root: Path, facts: list[Fact]) -> list[Red]:
    """逐篇核对，输出顺序与文件顺序一致，保证同一输入结果稳定。"""
    reds: list[Red] = []
    for path in markdown_files(root):
        reds.extend(scan_file(path, facts, root))
    return reds


def report(files: list[Path], facts: list[Fact], reds: list[Red], root: Path) -> None:
    """打印总览、逐条红线与按事实统计。"""
    print(f"受管事实单一真源检查：{len(files)} 篇，{len(facts)} 条事实，红线 {len(reds)} 条")
    for red in reds:
        print(red.render(root))
    counts: dict[str, int] = {}
    for red in reds:
        counts[red.fact] = counts.get(red.fact, 0) + 1
    if counts:
        print("按事实：" + "、".join(f"{name}={count}" for name, count in sorted(counts.items())))


def root_from_arguments(arguments: list[str]) -> Path:
    """取 ``--root`` 指定的仓库根，缺省为脚本所在仓库；用于拿样例目录自证。"""
    if "--root" not in arguments:
        return ROOT
    index = arguments.index("--root")
    if index + 1 >= len(arguments):
        return ROOT
    return Path(arguments[index + 1]).resolve()


def facts_from_arguments(arguments: list[str]) -> Path:
    """取 ``--facts`` 指定的白名单，缺省为仓库脚本目录下的那份。"""
    if "--facts" not in arguments:
        return FACTS
    index = arguments.index("--facts")
    if index + 1 >= len(arguments):
        return FACTS
    return Path(arguments[index + 1]).resolve()


def main(argv: list[str] | None = None) -> int:
    """入口：加载白名单、扫描并给出退出码。"""
    arguments = list(sys.argv[1:] if argv is None else argv)
    root = root_from_arguments(arguments)
    facts_path = facts_from_arguments(arguments)
    try:
        facts = load_facts(facts_path, root)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as error:
        print(f"白名单加载失败：{error}")
        return 2
    files = markdown_files(root)
    reds = collect(root, facts)
    report(files, facts, reds, root)
    return 1 if reds else 0


if __name__ == "__main__":
    raise SystemExit(main())
