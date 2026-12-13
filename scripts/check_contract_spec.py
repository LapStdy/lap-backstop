#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""契约规格对账：手写 openapi.yaml 与 ROUTES 逐条比对，事件 schema 与事件面逐条比对。

路由的运行时真源是 ``core/api/app.py`` 的 ``API_PREFIX`` 与 ``ROUTES``，客户端侧手写 ``contracts/spec/openapi.yaml`` 是同一操作面的文档形态；
两者在操作集（方法加路径）、路径参数名与 operationId 唯一性上逐条相等，脱节即门禁红。

事件的运行时真源是 ``contracts/events.py`` 的 ``EventType`` 与各载荷 TypedDict，加上
``scripts/event_spec_scan.py`` 从 ``core/``、``storage/`` 写点静态扫出的载荷键集；客户端侧
手写 ``contracts/spec/events/<事件名>.schema.json`` 是同一事件面的文档形态。事件名集合
双向相等，每份 schema 的 ``properties`` 键集等于该事件写点的键集并集——哪一侧多键、两侧
都缺了载荷类型声明的键都判红。事件按对账依据分四类：写点对账、帧面对账（心跳只进
SSE 帧、不落库）、无写点对账（真没有写点）、写点未解析（有写点但键集认不出）；后三类
按载荷注解对账，四类在报告里各自计数点名，认不出的写点逐条打印，不静默丢。形状含
``$schema``、``title``、``type: object``、``additionalProperties: false``，任意层级不写
``required``，属性值必须是对象（允许空对象 ``{}``）；事件目录只认顶层普通文件：
子目录里的 schema 与非 ``.schema.json`` 后缀的文件不进事件面，符号链接入口判红。

规格内容为 JSON 语法、同时是合法 YAML；零依赖环境不引 YAML 解析器，按 ``json.loads`` 读取。检查只读：不改写规格、不生成规格——手写是这条真源成立的前提（ADR 0021）。

差异按人能照着改的形态逐条打印：缺条目、多条目、方法不符、路径参数名不符、重复条目、
operationId 重复、缺事件、多事件、多文件、缺属性、多属性、两侧缺键、形状不符、未解析写点。退出码 0 一致、1 有差异、2 规格缺失、结构非法或事件名解析不到载荷类型。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

_reconfigure = getattr(sys.stdout, "reconfigure", None)
if _reconfigure is not None:
    _reconfigure(encoding="utf-8", errors="replace")

_ROOT = Path(__file__).resolve().parent.parent
SPEC_PATH = _ROOT / "contracts" / "spec" / "openapi.yaml"
SPEC_LABEL = "contracts/spec/openapi.yaml"
EVENTS_DIR = _ROOT / "contracts" / "spec" / "events"
EVENTS_LABEL = "contracts/spec/events"
SCHEMA_SUFFIX = ".schema.json"
JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
METHODS = ("get", "post", "put", "patch", "delete")
USAGE = """用法：python scripts/check_contract_spec.py [--spec 路径] [--events 目录] [--source 目录]

把手写规格 contracts/spec/openapi.yaml 的操作集、方法与路径参数名对账 core/api/app.py 的
ROUTES，并把 contracts/spec/events/ 下每份事件 schema 的事件名与属性键集对账该事件在源码里
的写点键集。默认检查仓库内的规格与事件目录，写点扫 core/ 与 storage/；--spec、--events、
--source 指向别的路径，用于核对假件。

退出码：0 一致；1 有差异；2 规格或事件 schema 缺失、结构非法。"""

if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.event_spec_scan import DECLARED, FRAME, UNRESOLVED, WRITE, ScanResult, scan  # noqa: E402

from contracts import events as EVENTS  # noqa: E402
from core.api.app import API_PREFIX, ROUTES  # noqa: E402

SOURCES = (_ROOT / "core", _ROOT / "storage")
# 写点按 EventType 成员名归并（源码里写的是 ``EventType.HOST_EVENT``），事件面用取值。
MEMBER_OF = {item.value: getattr(item, "name", item.value) for item in EVENTS.EventType}

_TEMPLATE = re.compile(r"\{([^{}/]+)\}")


class SpecError(Exception):
    """规格或事件 schema 读不出来、结构不成立：检查无法进行，与「有差异」区分。"""


@dataclass(frozen=True, slots=True)
class Entry:
    """一条操作：方法与完整路径，``params`` 是路径模板里的参数名。"""

    method: str
    path: str
    params: tuple[str, ...]
    operation_id: str = ""


def route_entries() -> list[Entry]:
    """ROUTES 派生的操作清单：路径为 ``API_PREFIX`` 加路由段，参数名取自 ``{name}`` 段。"""
    entries: list[Entry] = []
    for route in ROUTES:
        path = API_PREFIX + "/" + "/".join(route.segments)
        entries.append(Entry(route.method.upper(), path, _template_params(path)))
    return entries


def spec_entries(document: dict[str, object]) -> list[Entry]:
    """规格里的操作清单；缺段、未知方法键或 operation 不合法时抛 SpecError。

    ``paths`` 为空对象是合法规格，表示一条操作都没写，由对账按全缺报出。
    """
    paths = document.get("paths")
    if not isinstance(paths, dict):
        raise SpecError("paths 缺失或不是对象")
    if not paths:
        return []
    entries: list[Entry] = []
    for path, item in paths.items():
        if not isinstance(path, str) or not path.startswith("/"):
            raise SpecError(f"路径必须以 / 开头：{path!r}")
        if not isinstance(item, dict):
            raise SpecError(f"{path} 下必须是方法对象")
        for method, operation in item.items():
            if method not in METHODS:
                raise SpecError(f"{path} 下出现未知方法键：{method!r}")
            entries.append(_entry(path, method, operation))
    return entries


def load_spec(path: Path) -> tuple[dict[str, object], tuple[str, ...]]:
    """读规格并核对三段与自述字段；返回对象与同一层重复出现的键。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise SpecError(f"读不了规格 {path}：{error}") from error
    repeated: list[str] = []
    try:
        document = json.loads(text, object_pairs_hook=lambda pairs: _unique(pairs, repeated))
    except json.JSONDecodeError as error:
        raise SpecError(f"规格不是 JSON 语法（{path}）：{error}") from error
    if not isinstance(document, dict):
        raise SpecError("规格顶层必须是对象")
    for key in ("openapi", "x-spec-format"):
        value = document.get(key)
        if not isinstance(value, str) or not value.strip():
            raise SpecError(f"规格缺 {key} 或不是非空字符串")
    if not isinstance(document.get("info"), dict):
        raise SpecError("规格缺 info 段")
    return document, tuple(repeated)


def duplicate_ids(entries: Iterable[Entry]) -> list[str]:
    """operationId 在全规格里唯一；重复时逐条列出同名的操作。"""
    seen: dict[str, list[str]] = {}
    for entry in entries:
        seen.setdefault(entry.operation_id, []).append(f"{entry.method} {entry.path}")
    return [
        f"operationId 重复：{name} 出现在 " + "、".join(paths)
        for name, paths in sorted(seen.items())
        if len(paths) > 1
    ]


def compare(routes: Iterable[Entry], spec: Iterable[Entry]) -> list[str]:
    """逐条对账：规格每条先精确匹配路由，其余按解释分流；未被匹配的路由报缺条目。"""
    route_list = list(routes)
    route_exact = {(entry.method, entry.path) for entry in route_list}
    spec_keys: set[tuple[str, str]] = set()
    covered: set[tuple[str, str]] = set()
    lines: list[str] = []
    for entry in spec:
        key = (entry.method, entry.path)
        if key in spec_keys:
            lines.append(f"重复条目：{entry.method} {entry.path}")
            continue
        spec_keys.add(key)
        if key in route_exact:
            covered.add(key)
            continue
        lines.extend(_explain_miss(entry, route_list, covered))
    for entry in route_list:
        key = (entry.method, entry.path)
        if key not in spec_keys and key not in covered:
            lines.append(f"缺条目：{entry.method} {entry.path}")
    return lines


def report(
    routes: list[Entry], spec: list[Entry], schemas: dict[str, dict[str, object]], lines: list[str]
) -> None:
    """差异逐条打印；一致时打印操作数、带路径参数的操作数与事件 schema 份数。"""
    if not lines:
        params = sum(1 for entry in routes if entry.params)
        print(
            f"契约规格对账：PASS（操作 {len(routes)} 条，"
            f"其中带路径参数 {params} 条；operationId 唯一；事件 schema {len(schemas)} 份）"
        )
        return
    print(
        f"契约规格对账：FAIL（ROUTES {len(routes)} 条、规格 {len(spec)} 条、"
        f"事件 schema {len(schemas)} 份，差异 {len(lines)} 处）"
    )
    for line in lines:
        print(f"  {line}")
    print(
        "改法：逐条改 "
        f"{SPEC_LABEL} 与 {EVENTS_LABEL}/，使操作集、方法与路径参数名跟 core/api/app.py 的 "
        "ROUTES 相等、事件键集跟该事件在 core/、storage/ 写点里真正写出的键相等；"
        "规格由人手写，不从代码生成。"
    )


def report_write_sites(categories: dict[str, str], result: ScanResult) -> None:
    """写点分类计数与未解析写点清单；「无写点」只用于真的没有写点的事件。

    四类都点名并计数：键集认不出的写点单列「写点未解析」，与真没有写点的事件一样按载荷
    注解对账，但并成一类会把对账边界说小；PASS 时也打印，边界不靠翻源码猜。
    """
    groups: dict[str, list[str]] = {name: [] for name in (WRITE, FRAME, DECLARED, UNRESOLVED)}
    for event, name in categories.items():
        groups[name].append(event)
    counts = "、".join(f"{name} {len(events)} 份" for name, events in groups.items())
    print(f"写点分类：{counts}；写点 {result.sites} 处、未解析 {len(result.unresolved)} 处")
    for name, events in groups.items():
        if events:
            print(f"  {name}：{'、'.join(sorted(events))}")
    if groups[UNRESOLVED]:
        print("  这些事件按载荷声明对账，写点侧未覆盖")
    for site in result.unresolved:
        print(f"  未解析写点：{site.where()} —— {site.reason}")


def _template_params(path: str) -> tuple[str, ...]:
    """路径模板里的参数名，按出现顺序。"""
    return tuple(_TEMPLATE.findall(path))


def _shape(path: str) -> str:
    """路径模板归一：参数段一律换成 ``{}``，用于认出「同一路径、参数名不同」。"""
    return _TEMPLATE.sub("{}", path)


def _unique(pairs: list[tuple[str, object]], repeated: list[str]) -> dict[str, object]:
    """把键值对还原成对象，并记下同一层重复出现的键（JSON 允许，后写者胜出）。"""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            repeated.append(key)
        result[key] = value
    return result


def _entry(path: str, method: str, operation: object) -> Entry:
    """一条 operation 的取值与合法性；缺字段或参数声明不符模板都算结构非法。"""
    where = f"{method.upper()} {path}"
    if not isinstance(operation, dict):
        raise SpecError(f"{where} 的 operation 必须是对象")
    operation_id = _require_text(operation, "operationId", where)
    _require_text(operation, "summary", where)
    _require_success(operation, where)
    params = _template_params(path)
    declared = _declared_params(operation, where)
    if set(declared) != set(params):
        raise SpecError(f"{where} 的路径参数声明 {sorted(declared)} 与模板 {sorted(params)} 不一致")
    return Entry(method.upper(), path, params, operation_id)


def _require_text(operation: dict[str, object], key: str, where: str) -> str:
    """operation 的必填文本字段：缺失或空白都算结构非法。"""
    value = operation.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SpecError(f"{where} 缺 {key} 或不是非空字符串")
    return value


def _require_success(operation: dict[str, object], where: str) -> None:
    """operation 至少有一个 2xx 应答条目。"""
    responses = operation.get("responses")
    if not isinstance(responses, dict):
        raise SpecError(f"{where} 缺 responses")
    if not any(str(code).startswith("2") for code in responses):
        raise SpecError(f"{where} 的 responses 里没有 2xx 条目")


def _declared_params(operation: dict[str, object], where: str) -> tuple[str, ...]:
    """operation 里 ``in: path`` 的参数名；声明形态不合规即结构非法。"""
    raw = operation.get("parameters", [])
    if not isinstance(raw, list):
        raise SpecError(f"{where} 的 parameters 必须是数组")
    names: list[str] = []
    for item in raw:
        if not isinstance(item, dict):
            raise SpecError(f"{where} 的 parameters 条目必须是对象")
        if item.get("in") != "path":
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            raise SpecError(f"{where} 的路径参数缺 name")
        if item.get("required") is not True:
            raise SpecError(f"{where} 的路径参数 {name} 必须 required: true")
        schema = item.get("schema")
        if not isinstance(schema, dict) or schema.get("type") != "string":
            raise SpecError(f"{where} 的路径参数 {name} 的 schema.type 必须是 string")
        names.append(name)
    return tuple(names)


def _param_names(params: tuple[str, ...]) -> str:
    """参数名清单的展示形态；没有参数时明说，避免空括号。"""
    return "{" + "}、{".join(params) + "}" if params else "无参数"


def _explain_miss(
    entry: Entry,
    routes: list[Entry],
    covered: set[tuple[str, str]],
) -> list[str]:
    """规格条目对不上精确路由时的三类解释：参数名不符、方法不符、多条目。"""
    same_shape = [
        route
        for route in routes
        if route.method == entry.method and _shape(route.path) == _shape(entry.path)
    ]
    if same_shape:
        route = same_shape[0]
        covered.add((route.method, route.path))
        return [
            f"路径参数名不符：{entry.method} {route.path} —— "
            f"规格写 {_param_names(entry.params)}，ROUTES 要 {_param_names(route.params)}"
        ]
    same_path = [route for route in routes if route.path == entry.path]
    if same_path:
        covered.update((route.method, route.path) for route in same_path)
        expected = "、".join(f"{route.method} {route.path}" for route in same_path)
        return [
            f"方法不符：{entry.path} —— 规格写 {entry.method} {entry.path}，ROUTES 要 {expected}"
        ]
    return [f"多条目：{entry.method} {entry.path}（ROUTES 里没有）"]


def payload_name(event: str) -> str:
    """事件名按命名约定解析载荷类型名：``run.state.changed`` → ``RunStateChangedPayload``。"""
    return "".join(part.capitalize() for part in re.split(r"[._]", event)) + "Payload"


def payload_keys(event: str) -> tuple[str, ...]:
    """载荷类型的注解键集；命名约定解析不到类型时抛 SpecError。"""
    name = payload_name(event)
    payload = getattr(EVENTS, name, None)
    if payload is None:
        raise SpecError(f"事件 {event} 按命名约定解析不到载荷类型 {name}")
    return tuple(payload.__annotations__)


def load_events(directory: Path) -> dict[str, dict[str, object]]:
    """读事件 schema 目录：事件名 → 文档；目录缺失或文件不是 JSON 对象时抛 SpecError。

    目录名或悬空链接也带 ``.schema.json`` 后缀，它们不是 schema 文件，跳过。
    """
    if not directory.is_dir():
        raise SpecError(f"事件 schema 目录不存在：{directory}")
    schemas: dict[str, dict[str, object]] = {}
    for path in sorted(directory.glob(f"*{SCHEMA_SUFFIX}")):
        if not path.is_file():
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise SpecError(f"读不了事件 schema {path.name}：{error}") from error
        if not isinstance(document, dict):
            raise SpecError(f"事件 schema {path.name} 顶层必须是对象")
        schemas[path.name[: -len(SCHEMA_SUFFIX)]] = document
    return schemas


def compare_events(schemas: dict[str, dict[str, object]], result: ScanResult) -> list[str]:
    """事件名集合双向对账，加每份 schema 的形状与键集对账；一致返回空列表。"""
    names = {event.value for event in EVENTS.EventType}
    categories = result.categories(MEMBER_OF)
    lines = [
        f"缺事件：{event}（{EVENTS_LABEL} 里没有 schema）" for event in sorted(names - set(schemas))
    ]
    lines += [f"多事件：{event}（EventType 里没有）" for event in sorted(set(schemas) - names)]
    for event in sorted(names & set(schemas)):
        category = categories.get(event, DECLARED)
        lines.extend(_shape_lines(event, schemas[event]))
        lines.extend(_property_lines(event, schemas[event], result, category))
        lines.extend(_property_shape_lines(event, schemas[event]))
    return lines


def stray_lines(directory: Path) -> list[str]:
    """事件面只认目录内的顶层普通文件：符号链接与子目录里的 schema 判红并点名相对路径。

    目录名带 ``.schema.json`` 后缀不是 schema 文件，不进这条清单。
    """
    lines = [
        f"多文件：{path.name}（{EVENTS_LABEL} 下的符号链接不进事件面）"
        for path in sorted(directory.iterdir())
        if path.is_symlink()
    ]
    lines.extend(
        f"多文件：{path.relative_to(directory).as_posix()}（{EVENTS_LABEL} 下只认顶层文件）"
        for path in sorted(directory.rglob(f"*{SCHEMA_SUFFIX}"))
        if path.parent != directory and path.is_file()
    )
    return lines


def _required_lines(event: str, value: object, where: str = "$") -> list[str]:
    """整份文档任意层级出现 ``required`` 键即判形状不符，并点名所在位置。"""
    lines: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            here = f"{where}.{key}"
            if key == "required":
                lines.append(
                    f"形状不符：{event} —— 不得写 required（位置 {here}；只锁字段集、不锁必填）"
                )
            lines.extend(_required_lines(event, child, here))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            lines.extend(_required_lines(event, child, f"{where}[{index}]"))
    return lines


def _shape_lines(event: str, document: dict[str, object]) -> list[str]:
    """schema 形状：方言、标题、对象类型、闭合属性、``required`` 禁项与属性段齐备。"""
    title = document.get("title")
    checks = (
        (document.get("$schema") == JSON_SCHEMA_DIALECT, f"$schema 必须是 {JSON_SCHEMA_DIALECT}"),
        (isinstance(title, str) and bool(title.strip()), "缺 title 或不是非空字符串"),
        (document.get("type") == "object", "type 必须是 object"),
        (document.get("additionalProperties") is False, "additionalProperties 必须是 false"),
        (isinstance(document.get("properties"), dict), "properties 必须是对象"),
    )
    lines = [f"形状不符：{event} —— {reason}" for passed, reason in checks if not passed]
    return lines + _required_lines(event, document)


def _property_lines(
    event: str, document: dict[str, object], result: ScanResult, category: str
) -> list[str]:
    """键集双向对账；``properties`` 不是对象时形状行已报，此处不重复。

    写点事件以写点并集为准：写点有、schema 没有是「缺属性」，schema 有、写点没有是「多属性」；
    载荷类型声明了却谁都写不出的键单列「两侧缺键」，免得声明与实现各说一套。
    """
    properties = document.get("properties")
    if not isinstance(properties, dict):
        return []
    declared = set(payload_keys(event))
    expected = declared if category != WRITE else set(result.keys[MEMBER_OF[event]])
    lines = [f"缺属性：{event} —— {key}" for key in sorted(expected - set(properties))]
    lines += [f"多属性：{event} —— {key}" for key in sorted(set(properties) - expected)]
    lines += [
        f"两侧缺键：{event} —— {key}（载荷类型声明了，schema 与写点都没有）"
        for key in sorted(declared - expected)
        if category == WRITE
    ]
    return lines


def _property_shape_lines(event: str, document: dict[str, object]) -> list[str]:
    """每个属性的值必须是对象；``null`` 或标量写不出字段形状，判形状不符。

    ``properties`` 本身不是对象时由形状行报，此处不重复；空对象是合法写法。
    """
    properties = document.get("properties")
    if not isinstance(properties, dict):
        return []
    return [
        f"形状不符：{event} —— 属性 {key} 的值必须是对象"
        for key, value in properties.items()
        if not isinstance(value, dict)
    ]


def main(argv: list[str] | None = None) -> int:
    """入口：读规格与事件目录、逐条比对、打印差异；退出码 0 一致、1 差异、2 规格不成立。"""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if any(flag in arguments for flag in ("-h", "--help")):
        print(USAGE)
        return 0
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--spec", type=Path, default=SPEC_PATH)
    parser.add_argument("--events", type=Path, default=EVENTS_DIR)
    parser.add_argument("--source", type=Path, action="append")
    try:
        parsed = parser.parse_args(arguments)
    except SystemExit:
        print(USAGE)
        return 2
    routes = route_entries()
    try:
        document, repeated = load_spec(parsed.spec)
        spec = spec_entries(document)
        schemas = load_events(parsed.events)
        result = scan(parsed.source or SOURCES)
        lines = [f"重复条目：{key}（同一层出现多次）" for key in repeated]
        lines += duplicate_ids(spec) + compare(routes, spec) + compare_events(schemas, result)
        lines += stray_lines(parsed.events)
    except SpecError as error:
        print(f"规格不成立：{error}", file=sys.stderr)
        return 2
    report(routes, spec, schemas, lines)
    report_write_sites(result.categories(MEMBER_OF), result)
    return 1 if lines else 0


if __name__ == "__main__":
    raise SystemExit(main())
