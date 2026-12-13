r"""docs/_generated 生成器：从代码抽取事实，产出四张表，--check 校验磁盘一致。

四个产物（docs/_generated/）：endpoints.md（core/api/app.py 的 ROUTES）、errors.md
（contracts/errors.py 的错误码全集）、schema.md（迁移建出的表与列）、capabilities.md
（manifest 声明 × rpc_host 装配，含「声明未装配」差集）。生成器只做「代码 → 表」的
抽取与排版：不读 docs/ 下旧表格，不手写业务事实，不加时间戳与绝对路径；
行序全部显式排序，同一输入连跑两次字节一致。

用法::

    python scripts/gen_docs.py          # 写盘
    python scripts/gen_docs.py --check  # 只比对不写盘；不一致退出码 1 并打印差异
"""

from __future__ import annotations

import ast
import difflib
import inspect
import re
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

# 本脚本按文件路径直接运行，包搜索不含仓库根；补上才能引用 contracts/core/storage。
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from contracts import Capability, ErrorCode  # noqa: E402
from contracts.errors import category_of, default_recovery, http_status  # noqa: E402
from core.api.app import API_PREFIX, ROUTES  # noqa: E402
from storage.db.migrations import MIGRATIONS  # noqa: E402
from storage.db.migrations.runner import migrate  # noqa: E402

_reconfigure = getattr(sys.stdout, "reconfigure", None)
if _reconfigure is not None:
    _reconfigure(encoding="utf-8", errors="replace")

OUT_DIR = _REPO_ROOT / "docs" / "_generated"

# 每个生成物的头两行：性质声明 + 生成声明。
HEADER: tuple[str, str] = (
    "<!-- nature: evidence -->",
    "<!-- 本文件由 python scripts/gen_docs.py 生成，勿手改 -->",
)

# 与 tests/contract/test_api_docs.py 同形的路径文法：端点表必须能被同一解析读回。
_SEGMENT = r"(?:[a-z0-9-]+|\{[a-z0-9-]+\})"
_PATH = re.compile(rf"/{_SEGMENT}(?:/{_SEGMENT})*")


@dataclass(frozen=True, slots=True)
class Column:
    """一张表里一列的 ``PRAGMA table_info`` 结果。"""

    name: str
    type: str
    notnull: bool
    default: str | None
    primary_key: bool


def _first_line(doc: str | None) -> str:
    """docstring 首行；没有 docstring 返回空串。"""
    lines = (doc or "").strip().splitlines()
    return lines[0].strip() if lines else ""


def endpoint_rows() -> list[tuple[str, str, str]]:
    """ROUTES 到（方法、路径标准形、处理器说明）行，按（路径、方法）排序。

    说明取处理器 docstring 首行。路径文法或唯一性不成立时抛 RuntimeError，
    生成物只可能是合同解析读得回的形态。
    """
    rows: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for route in ROUTES:
        path = "/" + "/".join(route.segments)
        if _PATH.fullmatch(path) is None:
            raise RuntimeError(f"路由路径不合文法，端点表解析不了：{route.method} {path}")
        if (route.method, path) in seen:
            raise RuntimeError(f"路由重复：{route.method} {path}")
        seen.add((route.method, path))
        rows.append((route.method, path, _first_line(inspect.getdoc(route.handler))))
    rows.sort(key=lambda row: (row[1], row[0]))
    return rows


def render_endpoints() -> str:
    """端点表：``ROUTES`` 全集，路径为 ``API_PREFIX`` 前缀后的标准形。"""
    rows = endpoint_rows()
    lines = [
        *HEADER,
        "",
        "# 端点清单",
        "",
        f"来源：`core/api/app.py` 的 `ROUTES`，共 {len(rows)} 条；"
        f"路径为 `{API_PREFIX}` 前缀后的标准形（去前缀、留 `{{参数}}` 捕获），"
        "按（路径、方法）排序。",
        "流式端点不经 `ROUTES`：全局与单运行事件流见 `core/api/app.py` 的 "
        "`event_frames` 与 `run_event_frames`。",
        "说明列取处理器 docstring 首行，无 docstring 时为空。",
        "",
        "| 方法 | 路径 | 说明 |",
        "|---|---|---|",
    ]
    lines.extend(f"| {method} | {path} | {note} |" for method, path, note in rows)
    return "\n".join(lines) + "\n"


def error_rows() -> list[tuple[str, str, str, str, str]]:
    """``ErrorCode`` 全集到表行：错误码、常量名、类别、默认恢复、HTTP 状态。

    类别等取自同模块的公开函数，函数返回 None 的单元写「—」；按 ``ErrorCode`` 定义顺序。
    """
    rows: list[tuple[str, str, str, str, str]] = []
    for code in ErrorCode:
        category = category_of(code)
        recovery = default_recovery(code)
        rows.append(
            (
                code.value,
                code.name,
                "—" if category is None else category.value,
                "—" if recovery is None else recovery.value,
                str(http_status(code)),
            )
        )
    return rows


def render_errors() -> str:
    """错误码表：``contracts/errors.py`` 的常量全集，按定义顺序。"""
    rows = error_rows()
    lines = [
        *HEADER,
        "",
        "# 错误码清单",
        "",
        f"来源：`contracts/errors.py` 的 `ErrorCode`，共 {len(rows)} 个，按定义顺序列出。",
        "类别、默认恢复与 HTTP 状态取自同模块的 `category_of`、`default_recovery`、"
        "`http_status`；「—」表示该函数对此码返回 None。",
        "",
        "| 错误码 | 常量 | 类别 | 默认恢复 | HTTP 状态 |",
        "|---|---|---|---|---|",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(lines) + "\n"


def migration_labels() -> str:
    """迁移清单标签串：``0001_initial、0002_plugin_config`` 形态。"""
    return "、".join(f"{entry.version:04d}_{entry.name}" for entry in MIGRATIONS)


def schema_tables() -> list[tuple[str, tuple[Column, ...]]]:
    """迁移链在临时空库上建出的全部表与列；表名按字典序，列按建表定义顺序。

    Raises:
        MigrationError: 迁移清单或版本异常。
        sqlite3.Error: 迁移 SQL 执行失败。
    """
    with tempfile.TemporaryDirectory() as directory:
        connection = sqlite3.connect(str(Path(directory) / "schema.db"))
        try:
            migrate(connection)
            return load_tables(connection)
        finally:
            connection.close()


def load_tables(connection: sqlite3.Connection) -> list[tuple[str, tuple[Column, ...]]]:
    """连接里的用户表清单与各表列信息；``sqlite_`` 内部表排除。"""
    names = [
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    return [(name, table_columns(connection, name)) for name in names]


def table_columns(connection: sqlite3.Connection, name: str) -> tuple[Column, ...]:
    """一张表的列信息，按建表定义顺序。"""
    rows = connection.execute(f'PRAGMA table_info("{name}")').fetchall()
    return tuple(
        Column(
            name=str(row[1]),
            type=str(row[2]),
            notnull=bool(row[3]),
            default=None if row[4] is None else str(row[4]),
            primary_key=bool(row[5]),
        )
        for row in rows
    )


def _column_row(column: Column) -> str:
    """一列到表格行；默认值单元为空表示无默认值。"""
    default = "" if column.default is None else column.default
    return (
        f"| {column.name} | {column.type} | {'是' if column.notnull else '否'} "
        f"| {default} | {'是' if column.primary_key else '否'} |"
    )


def _table_block(name: str, columns: tuple[Column, ...]) -> list[str]:
    """一张表的 Markdown 小节。"""
    return [
        f"## {name}",
        "",
        "| 列 | 类型 | 非空 | 默认值 | 主键 |",
        "|---|---|---|---|---|",
        *(_column_row(column) for column in columns),
    ]


def render_schema() -> str:
    """表结构：迁移建出的表与列，每表一节，表名按字典序。"""
    tables = schema_tables()
    lines = [
        *HEADER,
        "",
        "# 表结构清单",
        "",
        f"来源：`storage/db/migrations/`（{migration_labels()}）在临时空库上建出的"
        f"全部表与列，共 {len(tables)} 张表。",
        "列信息取自 SQLite `PRAGMA table_info`；表名按字典序排列，列按建表定义顺序排列。",
        "",
    ]
    for block in (_table_block(name, columns) for name, columns in tables):
        lines.extend(block)
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def rpc_host_source() -> str:
    """``core/plugins/rpc_host.py`` 的源码文本；读不出来抛 ``OSError``。"""
    return (_REPO_ROOT / "core" / "plugins" / "rpc_host.py").read_text(encoding="utf-8")


def _declared_check(node: ast.AST) -> str | None:
    """识别 ``"能力名" in declared`` 的比较节点；命中返回能力名，否则 None。"""
    if not isinstance(node, ast.Compare) or len(node.ops) != 1:
        return None
    left = node.left
    comparator = node.comparators[0]
    if not isinstance(left, ast.Constant) or not isinstance(left.value, str):
        return None
    if not isinstance(node.ops[0], ast.In):
        return None
    if not isinstance(comparator, ast.Name) or comparator.id != "declared":
        return None
    return left.value


def assembled_capabilities(source: str) -> frozenset[str]:
    """从 rpc_host.py 的装配分支抽取已装配的能力名（``"名" in declared`` 形态）。

    结果必须非空且全部落在 ``Capability`` 枚举内，否则抛 RuntimeError：
    装配写法变了就宁可不产出，也不给错误矩阵。
    """
    declared = {
        name for node in ast.walk(ast.parse(source)) if (name := _declared_check(node)) is not None
    }
    unknown = declared - {capability.value for capability in Capability}
    if not declared or unknown:
        raise RuntimeError(f"rpc_host.py 装配抽取异常：{sorted(declared) or '空结果'}")
    return frozenset(declared)


def capability_rows(assembled: frozenset[str]) -> list[tuple[str, str, str, str]]:
    """能力矩阵行，按能力名排序：（能力、manifest 声明、rpc_host 装配、状态）。"""
    rows: list[tuple[str, str, str, str]] = []
    for capability in sorted(Capability, key=lambda item: item.value):
        is_assembled = capability.value in assembled
        rows.append(
            (
                capability.value,
                "是",
                "是" if is_assembled else "否",
                "已装配" if is_assembled else "声明未装配",
            )
        )
    return rows


def _missing_block(assembled: frozenset[str]) -> list[str]:
    """「声明未装配」差集表格；差集为空时输出空表提示行。"""
    missing = sorted({capability.value for capability in Capability} - assembled)
    lines = ["", "## 声明未装配", "", "| 能力 |", "|---|"]
    if missing:
        lines.extend(f"| {name} |" for name in missing)
    else:
        lines.append("| （空：声明的能力均已装配） |")
    return lines


def render_capabilities() -> str:
    """能力矩阵：manifest 声明 × rpc_host 装配，含「声明未装配」差集。"""
    assembled = assembled_capabilities(rpc_host_source())
    lines = [
        *HEADER,
        "",
        "# 能力矩阵",
        "",
        "来源：声明取 `contracts/manifest.py` 的 `Capability`；"
        "装配取 `core/plugins/rpc_host.py` 的 `rpc_capabilities` 分支"
        '（AST 抽取 `"能力名" in declared` 形态）。',
        f"共声明 {len(Capability)} 项、装配 {len(assembled)} 项；矩阵按能力名排序。",
        "",
        "| 能力 | manifest 声明 | rpc_host 装配 | 状态 |",
        "|---|---|---|---|",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in capability_rows(assembled))
    lines.extend(_missing_block(assembled))
    return "\n".join(lines) + "\n"


def build_all() -> dict[str, str]:
    """四个生成物：文件名到内容，顺序固定。"""
    return {
        "endpoints.md": render_endpoints(),
        "errors.md": render_errors(),
        "schema.md": render_schema(),
        "capabilities.md": render_capabilities(),
    }


def write_all(contents: dict[str, str]) -> None:
    """把生成物写进 ``docs/_generated/``：UTF-8、LF、整文件覆盖。"""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name in sorted(contents):
        (OUT_DIR / name).write_text(contents[name], encoding="utf-8", newline="\n")


def _print_diff(name: str, disk: str, generated: str) -> None:
    """打印一个生成物的磁盘内容与重算内容的 unified diff。

    两个文本逐行相同、只是行尾等不可见字节不同时 diff 为空，改报字节差异位置。
    """
    diff = list(
        difflib.unified_diff(
            disk.splitlines(),
            generated.splitlines(),
            fromfile=f"docs/_generated/{name}（磁盘）",
            tofile=f"docs/_generated/{name}（重算）",
            lineterm="",
        )
    )
    if not diff:
        print(f"字节不同：docs/_generated/{name} 差在行尾等不可见字节")
        return
    for line in diff:
        print(line)


def compare_disk(contents: dict[str, str]) -> bool:
    """重算内容与磁盘按原始字节比对；全部一致返回 True，否则逐行打印差异文件。

    读原始字节而不是 ``read_text``：后者会把 CRLF 归一成 LF，只改行尾的手改就漏判。
    """
    consistent = True
    for name in sorted(contents):
        path = OUT_DIR / name
        disk = path.read_bytes().decode("utf-8") if path.exists() else None
        if disk == contents[name]:
            continue
        consistent = False
        state = "" if disk is not None else "（缺失）"
        print(f"不一致：docs/_generated/{name}{state}")
        if disk is not None:
            _print_diff(name, disk, contents[name])
    return consistent


def main(argv: list[str] | None = None) -> int:
    """入口：无参数写盘；``--check`` 只比对不写盘。

    返回 0 写盘成功或比对一致、1 比对不一致、2 用法错误；``argv`` 缺省取 ``sys.argv[1:]``。
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    if any(flag in arguments for flag in ("-h", "--help")):
        print(
            "用法：python scripts/gen_docs.py [--check]\n\n无参数重算并写盘；--check 只比对不写盘。"
        )
        return 0
    if arguments and arguments != ["--check"]:
        print("用法：python scripts/gen_docs.py [--check]")
        return 2
    contents = build_all()
    if arguments:
        if compare_disk(contents):
            print(f"生成物与磁盘一致：{len(contents)} 个文件")
            return 0
        return 1
    write_all(contents)
    print("已生成：" + "、".join(f"docs/_generated/{name}" for name in sorted(contents)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
