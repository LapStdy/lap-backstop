#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件写点扫描：静态取出各事件类型运行时写出的载荷键集。

契约对账在门禁里跑——没有数据库、没有插件、不启动内核，写点键集只能从源码读，故用标准库
``ast`` 静态扫 ``append_global(事件, 载荷)`` 与 ``append_run(run_id, 事件, 载荷)``；插件
``ctx.emit`` 的汇入点也是后者。载荷多为字面量 dict，少数经 ``**`` 展开、同模块 helper 返回
或函数参数传入，这几种追一层（参数回查同模块调用点）。追不动的不猜：进未解析清单由检查器
逐条打印，不静默当成空键集——键集少了会把真写出的键判成「多属性」，比漏报更难查。

帧面事件（只进 SSE 帧、不落库）、有写点但键集认不出的、真没有写点的分开计，供检查器各自计数
点名——扫不动的写点不许报成「无写点」。

用法：python scripts/event_spec_scan.py [--root 目录 ...]
"""

from __future__ import annotations

import argparse
import ast
import sys
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

_reconfigure = getattr(sys.stdout, "reconfigure", None)
if _reconfigure is not None:
    _reconfigure(encoding="utf-8", errors="replace")

# 方法名 → (事件实参位置, 载荷实参位置)。
WRITE_CALLS: Mapping[str, tuple[int, int]] = {"append_global": (0, 1), "append_run": (1, 2)}
FRAME_CALL = "sse_frame"
MAX_DEPTH = 6
# 事件的对账依据：有写点、只在帧里、真没有写点、有写点但键集认不出。
WRITE = "写点"
FRAME = "帧面"
DECLARED = "无写点"
UNRESOLVED = "写点未解析"
USAGE = """用法：python scripts/event_spec_scan.py [--root 目录 ...]

静态扫描事件写点，打印每个事件的载荷键集并集与未解析写点清单。
默认扫仓库的 core/ 与 storage/；--root 可重复，指向别的源码树用于核对假件。"""


@dataclass(frozen=True, slots=True)
class WriteSite:
    """一处写点；事件名与键集各自可能认不出，认不出的带着原因进未解析清单。

    ``members`` 是事件表达式可能写出的事件成员名并集：事件实参是变量或三元时 ``event``
    认不出，成员却还能从同模块调用点追出来，供分类把「有写点但键集认不出」与「真没有写点」
    分开。追不出时是空集，宁可算无写点，不猜。
    """

    path: str
    line: int
    event: str | None
    keys: frozenset[str] | None
    reason: str
    members: frozenset[str] = frozenset()

    def where(self) -> str:
        """人能照着跳的位置：``路径:行``。"""
        return f"{self.path}:{self.line}"


@dataclass(frozen=True, slots=True)
class ScanResult:
    """一次扫描的全部产出：按事件归并的键集、未解析写点、帧面事件名、写点总数与写点事件。

    ``written`` 是写点出现过的全部事件成员名（含键集未解析的那些），分类时用来区分扫描边界。
    """

    keys: Mapping[str, frozenset[str]]
    unresolved: tuple[WriteSite, ...]
    frames: frozenset[str]
    sites: int
    written: frozenset[str]

    def categories(self, events: Mapping[str, str]) -> dict[str, str]:
        """按事件清单（事件取值 → 成员名）说明每个事件靠什么对账。

        写点写出的键集才是运行时真正落库的字段，有就用它；只在 SSE 帧里出现的事件不落库，
        没有写点可依；写点扫到了、键集却认不出的事件也退回载荷类型注解，但与真没有写点的分开
        计数——把扫不动的写点报成「无写点」会把对账的边界说小，排障时找不到写点在哪。
        """
        return {
            value: WRITE
            if member in self.keys
            else FRAME
            if value in self.frames
            else UNRESOLVED
            if member in self.written
            else DECLARED
            for value, member in events.items()
        }


class Module:
    """一个源文件的解析结果：写点归并要回查同模块的函数与字符串常量。"""

    def __init__(self, label: str, tree: ast.Module) -> None:
        self.label = label
        self.tree = tree
        # 同名函数出现多次时整条不收：宁可不解析，也不猜是哪一支。
        seen: dict[str, ast.FunctionDef | None] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                seen[node.name] = None if node.name in seen else node
        self.functions = {name: node for name, node in seen.items() if node is not None}
        self.constants = _constants(tree)


def _keys(
    module: Module, expr: ast.expr, owner: ast.FunctionDef | None, depth: int
) -> frozenset[str] | None:
    """表达式能确定的键集；追不动返回 None。

    只追四步：字面量 dict、函数里赋过一次的名字、同模块函数返回的 dict、参数回查同模块
    调用点。再深的传递不追——猜错的键集比留白的清单更有害。
    """
    if depth > MAX_DEPTH:
        return None
    if isinstance(expr, ast.Dict):
        keys: set[str] = set()
        for key, value in zip(expr.keys, expr.values, strict=False):
            if key is None:
                spread = _keys(module, value, owner, depth + 1)
            elif isinstance(key, ast.Constant) and isinstance(key.value, str):
                spread = frozenset({key.value})
            else:
                return None
            if spread is None:
                return None
            keys |= spread
        return frozenset(keys)
    if isinstance(expr, ast.Name) and owner is not None:
        return _named_keys(module, expr.id, owner, depth)
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name):
        return _returned_keys(module, expr.func.id, depth)
    return None


def _named_keys(
    module: Module, name: str, owner: ast.FunctionDef, depth: int
) -> frozenset[str] | None:
    """名字的键集：局部变量看唯一的那次赋值，函数参数回查同模块每个调用点。

    任一调用点给不出实参就整个参数认不全：键集少一个，检查器会把真键判成多属性。
    """
    if name not in _params(owner):
        assigned = _assigned(owner, name)
        return None if assigned is None else _keys(module, assigned, owner, depth + 1)
    index = _params(owner).index(name)
    keys: set[str] = set()
    for call in ast.walk(module.tree):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)):
            continue
        if call.func.id != owner.name:
            continue
        argument = _argument(call, index, name)
        resolved = (
            None
            if argument is None
            else _keys(module, argument, _owner(module.tree, call), depth + 1)
        )
        if resolved is None:
            return None
        keys |= resolved
    return frozenset(keys) or None


def _returned_keys(module: Module, name: str, depth: int) -> frozenset[str] | None:
    """同模块函数返回的 dict 键集；返回非字面量或不在本模块时认不出。"""
    helper = module.functions.get(name)
    returns = (
        [node.value for node in ast.walk(helper) if isinstance(node, ast.Return) and node.value]
        if helper is not None
        else []
    )
    keys: set[str] = set()
    for value in returns:
        resolved = _keys(module, value, helper, depth + 1)
        if resolved is None:
            return None
        keys |= resolved
    return frozenset(keys) if returns else None


def scan(roots: Iterable[Path]) -> ScanResult:
    """扫若干根目录下的全部 ``.py``，按事件归并写点键集。"""
    keys: dict[str, set[str]] = {}
    unresolved: list[WriteSite] = []
    frames: set[str] = set()
    written: set[str] = set()
    sites = 0
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            module = _load(path, root)
            if isinstance(module, WriteSite):
                unresolved.append(module)
                continue
            for site in _sites(module):
                sites += 1
                written |= site.members
                if site.event is None or site.keys is None:
                    unresolved.append(site)
                else:
                    keys.setdefault(site.event, set()).update(site.keys)
            frames |= _frames(module)
    merged = {name: frozenset(values) for name, values in keys.items()}
    return ScanResult(merged, tuple(unresolved), frozenset(frames), sites, frozenset(written))


def _load(path: Path, root: Path) -> Module | WriteSite:
    """读一个源文件；读不出或语法错时返回一条带原因的未解析记录，不跳过。"""
    try:
        label = path.relative_to(root.parent).as_posix()
    except ValueError:
        label = path.name
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=label)
    except (OSError, UnicodeDecodeError, SyntaxError) as error:
        return WriteSite(label, 0, None, None, f"源文件读不出：{type(error).__name__}")
    return Module(label, tree)


def _sites(module: Module) -> Iterator[WriteSite]:
    """一处写点一条记录：事件名与键集认不出的都留着，原因写进记录。"""
    for call in ast.walk(module.tree):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        shape = WRITE_CALLS.get(call.func.attr)
        if shape is None:
            continue
        event_expr = _argument(call, shape[0], "event_type")
        payload_expr = _argument(call, shape[1], "payload")
        owner = _owner(module.tree, call)
        keys = None if payload_expr is None else _keys(module, payload_expr, owner, 0)
        yield WriteSite(
            module.label,
            call.lineno,
            _member(event_expr),
            keys,
            _reason(event_expr, payload_expr),
            frozenset() if event_expr is None else _members(module, event_expr, owner, 0),
        )


def _reason(event_expr: ast.expr | None, payload_expr: ast.expr | None) -> str:
    """未解析原因；载荷决定键集，所以排在事件前面报。"""
    if payload_expr is None:
        return "写点缺载荷实参"
    if event_expr is None:
        return "写点缺事件实参"
    if _member(event_expr) is None:
        return "事件类型不是写死的 EventType 成员"
    return "载荷键集追不出（变量、跨函数传递或非字面量返回）"


def _member(expr: ast.expr | None) -> str | None:
    """``EventType.HOST_EVENT`` 的成员名；变量、三元与 helper 返回都算认不出。"""
    if not isinstance(expr, ast.Attribute) or not isinstance(expr.value, ast.Name):
        return None
    return expr.attr if expr.value.id == "EventType" else None


def _members(
    module: Module, expr: ast.expr, owner: ast.FunctionDef | None, depth: int
) -> frozenset[str]:
    """事件表达式可能写出的事件成员名并集；追不动返回空集。

    与 ``_keys`` 同一套追法：写死的成员、三元两支、元组元素、函数里绑定过的名字与参数回查
    同模块调用点。只供分类把扫不动的写点与真没有写点的事件分开，追不出时算空集，不猜。
    """
    if depth > MAX_DEPTH:
        return frozenset()
    if isinstance(expr, ast.Attribute):
        member = _member(expr)
        return frozenset({member}) if member is not None else frozenset()
    if isinstance(expr, ast.IfExp):
        return _members(module, expr.body, owner, depth + 1) | _members(
            module, expr.orelse, owner, depth + 1
        )
    if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
        return frozenset().union(
            *(_members(module, element, owner, depth + 1) for element in expr.elts)
        )
    if not isinstance(expr, ast.Name) or owner is None:
        return frozenset()
    if expr.id in _params(owner):
        return _call_members(module, owner, expr.id, depth)
    assigned = _assigned(owner, expr.id)
    return frozenset() if assigned is None else _members(module, assigned, owner, depth + 1)


def _call_members(module: Module, owner: ast.FunctionDef, name: str, depth: int) -> frozenset[str]:
    """参数在所有同模块调用点可能收到的成员并集；方法调用点不传 ``self``，实参位次减一。"""
    params = _params(owner)
    index = params.index(name) - (1 if params and params[0] in ("self", "cls") else 0)
    if index < 0:
        return frozenset()
    found: set[str] = set()
    for call in ast.walk(module.tree):
        if not isinstance(call, ast.Call):
            continue
        called = call.func.id if isinstance(call.func, ast.Name) else getattr(call.func, "attr", "")
        if called != owner.name:
            continue
        argument = _argument(call, index, name)
        if argument is not None:
            found |= _members(module, argument, _owner(module.tree, call), depth + 1)
    return frozenset(found)


def _frames(module: Module) -> set[str]:
    """只进 SSE 帧、不落库的事件名：``sse_frame(名字, ...)`` 的字面量或模块常量。"""
    names: set[str] = set()
    for call in ast.walk(module.tree):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
            continue
        if call.func.id != FRAME_CALL or not call.args:
            continue
        first = call.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            names.add(first.value)
        elif isinstance(first, ast.Name) and first.id in module.constants:
            names.add(module.constants[first.id])
    return names


def _constants(tree: ast.Module) -> dict[str, str]:
    """模块级字符串常量：帧面事件名以常量形式出现时据此还原。"""
    constants: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target, value = node.targets[0], node.value
        if (
            isinstance(target, ast.Name)
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            constants[target.id] = value.value
    return constants


def _params(func: ast.FunctionDef) -> list[str]:
    """函数的位置参数与仅关键字参数名，顺序与实参位置一致。"""
    args = func.args
    return [item.arg for item in (*args.posonlyargs, *args.args, *args.kwonlyargs)]


def _argument(call: ast.Call, index: int, name: str) -> ast.expr | None:
    """调用点传给第 ``index`` 个参数的实参：位置实参优先，其次同名关键字实参。"""
    if index < len(call.args):
        return call.args[index]
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _assigned(func: ast.FunctionDef, name: str) -> ast.expr | None:
    """函数体内对名字的唯一一次绑定值；多次绑定或没有都返回 None。"""
    values = [value for node in ast.walk(func) for value in _bindings(node, name)]
    return values[0] if len(values) == 1 else None


def _bindings(node: ast.AST, name: str) -> tuple[ast.expr, ...]:
    """一个节点对名字的绑定值：赋值、注解赋值与 ``for``／推导式目标都算。"""
    if isinstance(node, ast.Assign):
        bound = len(node.targets) == 1 and _binds(node.targets[0], name)
        return (node.value,) if bound else ()
    if isinstance(node, ast.AnnAssign):
        return (node.value,) if node.value is not None and _binds(node.target, name) else ()
    if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
        return (node.iter,) if _binds(node.target, name) else ()
    return ()


def _binds(target: ast.expr, name: str) -> bool:
    """赋值目标是否绑定这个名字：元组与列表解包逐层看，星号目标看里面的名字。"""
    if isinstance(target, ast.Name):
        return target.id == name
    if isinstance(target, (ast.Tuple, ast.List)):
        return any(_binds(element, name) for element in target.elts)
    return isinstance(target, ast.Starred) and _binds(target.value, name)


def _owner(tree: ast.Module, target: ast.AST) -> ast.FunctionDef | None:
    """节点所属的最内层函数；模块顶层返回 None。"""
    owner: ast.FunctionDef | None = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        if any(child is target for child in ast.walk(node)) and (
            owner is None or node.lineno >= owner.lineno
        ):
            owner = node
    return owner


def main(argv: list[str] | None = None) -> int:
    """入口：扫指定根目录并打印键集与未解析清单；退出码恒为 0，结论由检查器判。"""
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--root", type=Path, action="append")
    parser.add_argument("-h", "--help", action="store_true")
    try:
        parsed = parser.parse_args(arguments)
    except SystemExit:
        print(USAGE)
        return 2
    if parsed.help:
        print(USAGE)
        return 0
    roots = parsed.root or [
        Path(__file__).resolve().parent.parent / name for name in ("core", "storage")
    ]
    result = scan(roots)
    for name in sorted(result.keys):
        print(f"{name}：{'、'.join(sorted(result.keys[name]))}")
    for site in result.unresolved:
        print(f"未解析写点：{site.where()} —— {site.reason}")
    print(
        f"写点 {result.sites} 处，未解析 {len(result.unresolved)} 处，帧名 {len(result.frames)} 个"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
