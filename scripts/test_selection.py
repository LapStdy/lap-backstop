"""按改动面选门禁轴：判据是 git 改动清单与源码 import 闭包，不依赖覆盖率数据。

三种模式：

- ``docs``：改动全是 Markdown、散装文本文档 → 静态轴与其余用例都不必跑，只跑文档对账。
- ``affected``：改动里有 ``.py`` → 用 import 反向闭包选出会触达改动模块的测试文件。
- ``full``：判不出改动面、命中高扇入路径、或受影响用例占比过高 → 八条轴全量。

保守原则：任何一步失败都退回 ``full``；``affected`` 只用于中途迭代，交付与推送前跑 ``--full``。
"""

from __future__ import annotations

import ast
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DOC_SUFFIXES = frozenset({".md", ".txt"})
DOC_FILE_NAMES = frozenset({"LICENSE", "NOTICE"})
# 读 docs/ 表格的用例：docs 改动只有它们可能与文档不一致。
DOC_TEST_FILES = (
    "tests/contract/test_api_docs.py",
    "tests/unit/test_requirement_trace.py",
)
# 这些路径的改动不选子集：契约与存储是全网扇入口，夹具与门禁配置改一次影响大半测试。
FULL_TRIGGERS = (
    "contracts/",
    "storage/",
    "config/",
    "tests/fixtures/",
    "tests/conftest.py",
    "pyproject.toml",
)
IMPORTABLE_ROOTS = ("contracts", "core", "plugins", "storage", "tests")
# 选出的测试模块超过这个比例时，跑子集省的等待抵不上漏检风险，直接全量。
MAX_SELECTED_RATIO = 0.6
STRUCTURE_TEST = "tests/unit/test_structure_limits.py"


@dataclass(frozen=True, slots=True)
class Selection:
    """一次判断的结果：模式、理由与 pytest 轴的选择器（``full`` 时为空）。"""

    mode: str
    reason: str
    tests: tuple[str, ...] = ()


def choose(root: Path = ROOT) -> Selection:
    """按 git 改动清单判断跑哪几条轴；判不出即按全量。"""
    paths = changed_paths(root)
    if not paths:
        return Selection("full", "读不到改动面（工作区干净或不在 git 仓库），按全量")
    if all(is_doc(path) for path in paths):
        tests = doc_tests(root)
        if not tests:
            return Selection("full", "文档改动但找不到文档对账用例，按全量")
        return Selection("docs", f"文档改动 {len(paths)} 个文件", tests)
    if any(_is_full_trigger(path) for path in paths):
        return Selection("full", "改动命中契约、存储、夹具或门禁配置，按全量")
    if any(path.startswith("scripts/") for path in paths):
        return Selection("affected", "脚本改动不参与模块图，跑单元层", ("tests/unit",))
    return _affected(root, paths)


def changed_paths(root: Path) -> tuple[str, ...]:
    """工作区相对 HEAD 的改动：已跟踪文件用 diff，未跟踪文件单独列，路径用 posix 形式。"""
    tracked = _git_lines(root, "-c", "core.quotepath=false", "diff", "--name-only", "HEAD")
    untracked = _git_lines(
        root, "-c", "core.quotepath=false", "ls-files", "--others", "--exclude-standard"
    )
    merged = sorted({_unquote(path) for path in (*tracked, *untracked)})
    return tuple(path for path in merged if path and not path.startswith(".tmp/"))


def _unquote(path: str) -> str:
    """去掉 git 对含特殊字符路径加的引号；中文文件名在默认 quotepath 下会被转义加引号。"""
    text = path.strip()
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        return text[1:-1]
    return text


def _git_lines(root: Path, *args: str) -> tuple[str, ...]:
    """跑一条只读 git 命令并返回非空行；git 不可用或失败时返回空。

    剥离继承来的 ``GIT_*`` 环境：提交钩子里跑门禁时 git 会设置 GIT_DIR/GIT_WORK_TREE，
    照搬会让 ``-C root`` 指向别的仓库，改动面判断跟着错。
    """
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), *args],
            check=False,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            env={key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    if completed.returncode != 0:
        return ()
    return tuple(line.strip() for line in completed.stdout.splitlines() if line.strip())


def is_doc(path: str) -> bool:
    """文档类改动：Markdown、散装文本与根目录的许可文件。"""
    candidate = Path(path)
    return candidate.suffix.lower() in DOC_SUFFIXES or candidate.name in DOC_FILE_NAMES


def doc_tests(root: Path) -> tuple[str, ...]:
    """文档对账用例：只保留仓库里真实存在的文件。"""
    return tuple(path for path in DOC_TEST_FILES if (root / path).is_file())


def _is_full_trigger(path: str) -> bool:
    """命中高扇入路径或门禁配置。"""
    return path.startswith(FULL_TRIGGERS)


def _affected(root: Path, paths: tuple[str, ...]) -> Selection:
    """用 import 闭包选受影响测试；选不出或占比过高都退回全量。"""
    changed = {name for path in paths if (name := _module_name(path))}
    if not changed:
        return Selection("full", "改动映射不到可导入模块，按全量")
    graph = build_graph(root)
    tests = _test_files(root)
    selected = [path for path in tests if _module_name(path) in changed]
    selected.extend(
        path
        for path in tests
        if path not in selected and _reachable(_module_name(path), graph) & changed
    )
    if (root / STRUCTURE_TEST).is_file() and STRUCTURE_TEST not in selected:
        selected.append(STRUCTURE_TEST)
    if not selected:
        return Selection("full", "没有选到受影响用例，按全量")
    ratio = len(selected) / max(len(tests), 1)
    if ratio > MAX_SELECTED_RATIO:
        return Selection(
            "full",
            f"受影响用例占比 {ratio:.0%} 超过阈值 {MAX_SELECTED_RATIO:.0%}，按全量",
        )
    return Selection(
        "affected",
        f"改动触及 {len(changed)} 个模块，选中 {len(selected)}/{len(tests)} 个测试模块",
        tuple(sorted(selected)),
    )


def _module_name(rel_path: str) -> str:
    """仓库相对路径换成点分模块名；不可导入的路径返回空串。"""
    parts = Path(rel_path).with_suffix("").parts
    if not parts or parts[0] not in IMPORTABLE_ROOTS:
        return ""
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _test_files(root: Path) -> tuple[str, ...]:
    """tests/ 下全部测试模块，按相对 posix 路径排序。"""
    found = (
        path for path in (root / "tests").rglob("test_*.py") if "__pycache__" not in path.parts
    )
    return tuple(sorted(path.relative_to(root).as_posix() for path in found))


def build_graph(root: Path) -> dict[str, frozenset[str]]:
    """扫可导入根下的全部模块，建立「模块 → 它直接 import 的仓库模块」图。"""
    known = frozenset(filter(None, (_module_name(rel) for rel in _module_files(root))))
    graph: dict[str, frozenset[str]] = {}
    for rel in _module_files(root):
        module = _module_name(rel)
        if not module:
            continue
        source = (root / rel).read_text(encoding="utf-8")
        graph[module] = frozenset(_parse_imports(source, module, known))
    return graph


def _module_files(root: Path) -> tuple[str, ...]:
    """可导入根下的全部 .py 相对路径；解析失败的文件由调用方按空图处理。"""
    files: list[str] = []
    for subdir in IMPORTABLE_ROOTS:
        base = root / subdir
        if not base.is_dir():
            continue
        for path in base.rglob("*.py"):
            if "__pycache__" not in path.parts:
                files.append(path.relative_to(root).as_posix())
    return tuple(sorted(files))


def _parse_imports(source: str, module: str, known: frozenset[str]) -> tuple[str, ...]:
    """解析一个模块的直接依赖：只保留落到仓库内真实模块上的导入。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ()
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names if alias.name in known)
        elif isinstance(node, ast.ImportFrom):
            base = _relative_base(module, node)
            if base in known:
                names.append(base)
            names.extend(
                f"{base}.{alias.name}"
                for alias in node.names
                if alias.name != "*" and f"{base}.{alias.name}" in known
            )
    return tuple(sorted(set(names)))


def _relative_base(module: str, node: ast.ImportFrom) -> str:
    """相对导入还原成绝对模块名；层级越界时以顶层包为基准（不会越出可导入根）。"""
    if not node.level:
        return node.module or ""
    package = module.split(".")
    package = package[: max(len(package) - node.level, 1)]
    if not package:
        return ""
    return ".".join([*package, *([node.module] if node.module else [])])


def _reachable(module: str, graph: dict[str, frozenset[str]]) -> frozenset[str]:
    """一个模块的传递依赖闭包；图里没有的模块按叶子处理。"""
    seen: set[str] = set()
    stack = [module]
    while stack:
        current = stack.pop()
        for dependency in graph.get(current, frozenset()):
            if dependency not in seen:
                seen.add(dependency)
                stack.append(dependency)
    return frozenset(seen)
