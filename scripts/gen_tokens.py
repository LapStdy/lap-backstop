"""设计令牌生成器：从 DTCG 真源派生 Web CSS 自定义属性与 Android Compose 主题。

真源 ``docs/frontend/tokens/brand.tokens.json``；产物写进
``docs/frontend/tokens/generated/``：``tokens.generated.css``（Web）与
``android/Tokens.kt``（Compose），都入库。门禁的「令牌对账」轴跑 ``--check``，重算
与磁盘按原始字节比对，行尾差异与其它字节差异一样判红：真源改了没重生成、生成物被手改
都会现形。原型对照件的 ``prototype/tokens.css`` 另有真源没有的变量，生成器不写它。

取值形态按真源现行标量形态支持：``$value`` 是字符串或数字，浅深成对写
``{"default": …, "dark": …}``；DTCG 对象形态 ``{"value": 12, "unit": "px"}`` 与已知
类型的非字符串取值都报错。令牌与变量名的对应在 ``TOKEN_ROWS``，没有映射的令牌一律
报错退出。用法：写盘不带参数，``--check`` 只比对并在不一致时退出码 1。
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, OSError):
    pass

_REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = _REPO_ROOT / "docs" / "frontend" / "tokens" / "brand.tokens.json"
OUT_DIR = _REPO_ROOT / "docs" / "frontend" / "tokens" / "generated"
SOURCE_LABEL = "docs/frontend/tokens/brand.tokens.json"
CSS_NAME = "tokens.generated.css"
KOTLIN_NAME = "android/Tokens.kt"
KOTLIN_PACKAGE = "lapbackstop.tokens"
GENERATOR = "python scripts/gen_tokens.py"
USAGE = """用法：python scripts/gen_tokens.py [--check] [--source 路径] [--out-dir 目录]
无参数重算并写盘；--check 只重算比对不写盘。
退出码：0 写盘成功或比对一致；1 产物与真源重算结果不一致；2 真源或映射不成立。"""

PX = re.compile(r"^(?P<number>\d+(?:\.\d+)?)px$")
REM = re.compile(r"^(?P<number>\d+(?:\.\d+)?)rem$")
MS = re.compile(r"^(\d+)ms$")
RGBA = re.compile(
    r"^rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*(?:,\s*(?:0|1|0?\.\d+)\s*)?\)$"
)
HEX_CHARS = frozenset("0123456789abcdefABCDEF")


class TokenError(Exception):
    """真源或映射不成立：生成器不产出半成品。"""


# 一条映射：令牌路径与取值键，对应两端的变量名；两个名字都空表示该令牌只作说明。
class Row(NamedTuple):
    path: str
    subkey: str
    css: str | None
    kotlin: str | None


# 令牌映射表：真源路径 → CSS 自定义属性名 / Compose 属性名。真源新增令牌而这里没有对应行
# 时报错退出，故它同时是「真源改过、产物该重生成」的同步点。表中按路径字典序排列，浅色与
# 深色的同名变量各占一行，取值键 default / dark。
TOKEN_ROWS: tuple[Row, ...] = (
    Row("color.primitive.amber", "", "--color-amber", "amber"),
    Row("color.primitive.carbon", "", "--color-carbon", "carbon"),
    Row("color.primitive.dataBlue", "", "--color-data-blue", "dataBlue"),
    Row("color.primitive.errorRed", "", "--color-error-red", "errorRed"),
    Row("color.primitive.graphite", "", "--color-graphite", "graphite"),
    Row("color.primitive.lime", "", "--color-lime", "lime"),
    Row("color.primitive.nearBlack", "", "--color-near-black", "nearBlack"),
    Row("color.primitive.panelDark", "", "--color-panel-dark", "panelDark"),
    Row("color.primitive.paperLight", "", "--color-paper-light", "paperLight"),
    Row("color.primitive.runOrange", "", "--color-run-orange", "runOrange"),
    Row("color.primitive.white", "", "--color-white", "white"),
    Row("color.semantic.accent", "", "--color-accent", "accent"),
    Row("color.semantic.accentInk", "default", "--color-accent-ink", "accentInk"),
    Row("color.semantic.accentInk", "dark", "--color-accent-ink", "accentInk"),
    Row("color.semantic.focus", "default", "--color-focus", "focus"),
    Row("color.semantic.focus", "dark", "--color-focus", "focus"),
    Row("color.semantic.ink", "default", "--color-ink", "ink"),
    Row("color.semantic.ink", "dark", "--color-ink", "ink"),
    Row("color.semantic.inkSecondary", "default", "--color-ink-2", "inkSecondary"),
    Row("color.semantic.inkSecondary", "dark", "--color-ink-2", "inkSecondary"),
    Row("color.semantic.link", "default", "--color-link", "link"),
    Row("color.semantic.link", "dark", "--color-link", "link"),
    Row("color.semantic.muted", "default", "--color-muted", "muted"),
    Row("color.semantic.muted", "dark", "--color-muted", "muted"),
    Row("color.semantic.paper", "default", "--color-paper", "paper"),
    Row("color.semantic.paper", "dark", "--color-paper", "paper"),
    Row("color.semantic.rule", "default", "--color-rule", "rule"),
    Row("color.semantic.rule", "dark", "--color-rule", "rule"),
    Row("color.semantic.surface", "default", "--color-paper-2", "surface"),
    Row("color.semantic.surface", "dark", "--color-paper-2", "surface"),
    Row("color.semantic.surfaceSunken", "default", "--color-paper-3", "surfaceSunken"),
    Row("color.semantic.surfaceSunken", "dark", "--color-paper-3", "surfaceSunken"),
    Row("color.state.busy", "", "--color-run", "busy"),
    Row("color.state.busy.ink", "", "--color-run-ink", "busyInk"),
    Row("color.state.cancelled", "", "--color-cancelled", "cancelled"),
    Row("color.state.cancelled.ink", "", "--color-cancelled-ink", "cancelledInk"),
    Row("color.state.degraded", "", "--color-degraded", "degraded"),
    Row("color.state.degraded.ink", "", "--color-degraded-ink", "degradedInk"),
    Row("color.state.failed", "", "--color-error", "failed"),
    Row("color.state.failed.ink", "", "--color-error-ink", "failedInk"),
    Row("color.state.idle", "", "--color-idle", "idle"),
    Row("color.state.idle.ink", "", "--color-idle-ink", "idleInk"),
    Row("color.state.info", "", "--color-info", "info"),
    Row("color.state.info.ink", "", "--color-info-ink", "infoInk"),
    Row("color.state.ready", "", "--color-success", "ready"),
    Row("color.state.ready.ink", "", "--color-success-ink", "readyInk"),
    Row("layout.container", "", "--container", "container"),
    Row("layout.gutter", "desktop", "--gutter-desktop", "gutterDesktop"),
    Row("layout.gutter", "phone", "--gutter-phone", "gutterPhone"),
    Row("layout.gutter", "tablet", "--gutter-tablet", "gutterTablet"),
    Row("layout.phoneStage", "", "--phone-stage", "phoneStage"),
    Row("motion.easing.in", "", "--ease-in", "easingIn"),
    Row("motion.easing.inOut", "", "--ease-in-out", "easingInOut"),
    Row("motion.easing.out", "", "--ease-out", "easingOut"),
    Row("motion.long", "", "--dur-long", "longMs"),
    Row("motion.micro", "", "--dur-micro", "microMs"),
    Row("motion.reducedMotion", "", None, None),
    Row("motion.short", "", "--dur-short", "shortMs"),
    Row("motion.signature.hardCut", "", None, None),
    Row("motion.signature.odometer", "", None, None),
    Row("motion.signature.scanline", "", None, None),
    Row("motion.signature.watermark", "", None, None),
    Row("shape.cut", "", "--cut", "cut"),
    Row("shape.cutSmall", "", "--cut-small", "cutSmall"),
    Row("shape.radiusCard", "", "--radius-card", "radiusCard"),
    Row("shape.radiusItem", "", "--radius-item", "radiusItem"),
    Row("shape.radiusNone", "", "--radius-none", "radiusNone"),
    Row("shape.radiusPill", "", "--radius-pill", "radiusPill"),
    Row("spacing.2xl", "", "--space-2xl", "space2xl"),
    Row("spacing.2xs", "", "--space-2xs", "space2xs"),
    Row("spacing.3xl", "", "--space-3xl", "space3xl"),
    Row("spacing.3xs", "", "--space-3xs", "space3xs"),
    Row("spacing.4xl", "", "--space-4xl", "space4xl"),
    Row("spacing.lg", "", "--space-lg", "spaceLg"),
    Row("spacing.md", "", "--space-md", "spaceMd"),
    Row("spacing.sm", "", "--space-sm", "spaceSm"),
    Row("spacing.xl", "", "--space-xl", "spaceXl"),
    Row("spacing.xs", "", "--space-xs", "spaceXs"),
    Row("surface.contour.indexEvery", "", "--surface-contour-index-every", "contourIndexEvery"),
    Row("surface.contour.lineWidth", "", "--surface-contour-line-width", "contourLineWidth"),
    Row(
        "surface.contour.opacity", "faint", "--surface-contour-opacity-faint", "contourOpacityFaint"
    ),
    Row("surface.contour.opacity", "full", "--surface-contour-opacity-full", "contourOpacityFull"),
    Row("surface.contour.opacity", "none", "--surface-contour-opacity-none", "contourOpacityNone"),
    Row("surface.contour.stroke", "default", "--surface-contour-stroke", "contourStroke"),
    Row("surface.contour.stroke", "dark", "--surface-contour-stroke", "contourStroke"),
    Row("surface.film.blur", "", "--surface-film-blur", "filmBlur"),
    Row("surface.film.border", "default", "--surface-film-border", "filmBorder"),
    Row("surface.film.border", "dark", "--surface-film-border", "filmBorder"),
    Row("surface.film.fill", "default", "--surface-film-fill", "filmFill"),
    Row("surface.film.fill", "dark", "--surface-film-fill", "filmFill"),
    Row("typography.family.body", "", "--font-body", None),
    Row("typography.family.display", "", "--font-display", None),
    Row("typography.family.mono", "", "--font-mono", None),
    Row("typography.numeric.tabular", "", None, None),
    Row("typography.rule.labelsSentenceCase", "", None, None),
    Row("typography.size.2xl", "", "--text-2xl", "size2xl"),
    Row("typography.size.3xl", "", "--text-3xl", "size3xl"),
    Row("typography.size.lg", "", "--text-lg", "sizeLg"),
    Row("typography.size.md", "", "--text-md", "sizeMd"),
    Row("typography.size.sm", "", "--text-sm", "sizeSm"),
    Row("typography.size.xl", "", "--text-xl", "sizeXl"),
    Row("typography.size.xs", "", "--text-xs", "sizeXs"),
)

# Compose 侧按真源顶层组落进不同 object；浅色与深色成对的令牌各占一个主题对象。
GROUP_OBJECTS = {
    "color": "TokensColor",
    "layout": "TokensLayout",
    "motion": "TokensMotion",
    "shape": "TokensShape",
    "spacing": "TokensSpacing",
    "surface": "TokensSurface",
    "typography": "TokensTypography",
}
THEME_OBJECTS = {"default": "TokensLight", "dark": "TokensDark"}
KOTLIN_IMPORTS = {
    "Color": "androidx.compose.ui.graphics.Color",
    "CubicBezierEasing": "androidx.compose.animation.core.CubicBezierEasing",
    "Dp": "androidx.compose.ui.unit.Dp",
    "TextUnit": "androidx.compose.ui.unit.TextUnit",
}
KOTLIN_UNIT_IMPORTS = {
    "Dp": "androidx.compose.ui.unit.dp",
    "TextUnit": "androidx.compose.ui.unit.sp",
}
Index = dict[tuple[str, str], tuple[str | None, object]]


def collect_values(data: dict[str, object]) -> Index:
    """真源里全部取值：(令牌路径, 取值键) → ($type, 取值)，含 ``.ink`` 伴随键。"""
    index: Index = {}
    _walk(data, "", None, index)
    return index


def build_outputs(source_text: str) -> dict[str, str]:
    """两件产物：相对产物目录的文件名 → 内容。"""
    try:
        data = json.loads(source_text)
    except json.JSONDecodeError as error:
        raise TokenError(f"真源不是合法 JSON：{error}") from error
    if not isinstance(data, dict):
        raise TokenError("真源顶层必须是 JSON 对象")
    index = collect_values(data)
    check_source(index)
    digest = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
    return {CSS_NAME: render_css(index, digest), KOTLIN_NAME: render_kotlin(index, digest)}


def _walk(node: dict[str, object], prefix: str, inherited: str | None, out: Index) -> None:
    """递归下降：带 ``$value`` 的字典是一个令牌，其余字典是分组并继承 ``$type``。"""
    declared = node.get("$type")
    kind = declared if isinstance(declared, str) else inherited
    for key, value in node.items():
        if key.startswith("$"):
            continue
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict) and "$value" in value:
            _add(out, path, kind, value)
        elif isinstance(value, dict):
            _walk(value, path, kind, out)


def _add(out: Index, path: str, kind: str | None, entry: dict[str, object]) -> None:
    """一个令牌落进索引：浅色/深色与多档取值拆成取值键，文字说明保持原样。"""
    own = entry.get("$type")
    raw = entry["$value"]
    if isinstance(raw, dict) and {"value", "unit"} <= set(raw):
        raise TokenError(f"令牌 {path} 用 DTCG 对象形态（value/unit）；只支持标量形态，先迁移真源")
    values = {str(key): item for key, item in raw.items()} if isinstance(raw, dict) else {"": raw}
    if any(isinstance(item, float) for item in values.values()):
        values = {
            key: float(item) if isinstance(item, int) else item for key, item in values.items()
        }
    token_kind = own if isinstance(own, str) else kind
    token_kind = _infer_kind(token_kind, values)
    for key, item in values.items():
        out[(path, key)] = (token_kind, item)
    ink = entry.get("ink")
    if isinstance(ink, str):
        out[(f"{path}.ink", "")] = (token_kind, ink)


def _infer_kind(kind: str | None, values: dict[str, object]) -> str | None:
    """真源没写 ``$type`` 的组按取值形态补类型，尺寸、时长与颜色才认得出该生成什么。"""
    if kind is not None:
        return kind
    for value in values.values():
        text = value if isinstance(value, str) else ""
        if PX.match(text) or REM.match(text):
            return "dimension"
        if MS.match(text):
            return "duration"
        if text.startswith("#") or RGBA.match(text):
            return "color"
    return None


def _is_style_value(kind: str | None, value: object) -> bool:
    """取值能不能直接变成变量：``kind`` 已知却给了别的类型时返回 False，不降级写进产物。"""
    if value is None or isinstance(value, bool):
        return False
    if kind == "color":
        if not isinstance(value, str):
            return False
        if value.startswith("#"):
            return len(value) in (4, 5, 7, 9) and set(value[1:]) <= HEX_CHARS
        return RGBA.match(value) is not None
    if kind in ("dimension", "duration"):
        if not isinstance(value, str):
            return False
        patterns = (PX, REM) if kind == "dimension" else (MS,)
        return any(pattern.match(value) for pattern in patterns)
    if kind == "cubicBezier":
        items = value if isinstance(value, list) else []
        return len(items) == 4 and all(isinstance(item, (int, float)) for item in items)
    return isinstance(value, (str, int, float, list))


def _label(path: str, subkey: str) -> str:
    """报错用的令牌名：多档取值带上取值键。"""
    return path if subkey == "" else f"{path}[{subkey}]"


def check_source(index: Index) -> None:
    """映射、重名与取值形态三道核对；任一不成立就报错，不生成半成品。"""
    required = set(index)
    mapped = {(row.path, row.subkey) for row in TOKEN_ROWS}
    problems = [f"缺映射：{_label(path, key)}" for path, key in sorted(required - mapped)]
    problems += [f"映射表多出条目：{_label(path, key)}" for path, key in sorted(mapped - required)]
    css = Counter((row.css, row.subkey == "dark") for row in TOKEN_ROWS if row.css)
    compose = Counter(f"{_kotlin_object(row)}.{row.kotlin}" for row in TOKEN_ROWS if row.kotlin)
    problems += [f"CSS 变量名重复：{name}" for (name, _), count in css.items() if count > 1]
    problems += [f"Compose 属性名重复：{name}" for name, count in compose.items() if count > 1]
    for row in TOKEN_ROWS:
        if (row.path, row.subkey) not in required:
            continue
        kind, value = index[row.path, row.subkey]
        styled = _is_style_value(kind, value)
        emitted = row.css is not None or row.kotlin is not None
        if styled and not emitted:
            problems.append(f"{_label(row.path, row.subkey)} 是样式值却没有变量名")
        if not styled and emitted:
            problems.append(f"{_label(row.path, row.subkey)} 不是样式值，不能映射成变量")
    if problems:
        raise TokenError("令牌映射不成立，不能生成：\n  " + "\n  ".join(sorted(set(problems))))


def _number(value: object) -> str:
    """数字到文本：整数不带小数点，浮点抹掉尾零，避免同一取值两种写法。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TokenError(f"不是数字：{value!r}")
    if isinstance(value, int):
        return str(value)
    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _argb(value: str) -> str:
    """颜色到 Compose 的 0xAARRGGBB 数字部分。"""
    if value.startswith("#"):
        digits = value[1:]
        digits = "".join(ch * 2 for ch in digits) if len(digits) in (3, 4) else digits
        return digits.upper() if len(digits) == 8 else f"FF{digits.upper()}"
    parts = [part.strip() for part in value[value.index("(") + 1 : value.rindex(")")].split(",")]
    red, green, blue = (int(part) for part in parts[:3])
    alpha = f"{round(Decimal(parts[3]) * 255):02X}" if len(parts) == 4 else "FF"
    return f"{alpha}{red:02X}{green:02X}{blue:02X}"


def _css_value(kind: str | None, value: object) -> str:
    """一端取值到 CSS 值：贝塞尔曲线转 ``cubic-bezier()``，十六进制颜色统一大写。"""
    if kind == "cubicBezier" and isinstance(value, list):
        return "cubic-bezier(" + ", ".join(_number(item) for item in value) + ")"
    if isinstance(value, str):
        return value.upper() if kind == "color" and value.startswith("#") else value
    return _number(value)


def _kotlin_object(row: Row) -> str:
    """一行映射落到哪个 Compose object：浅色/深色成对的进主题对象，其余按顶层组。"""
    return THEME_OBJECTS.get(row.subkey) or GROUP_OBJECTS[row.path.split(".")[0]]


def _kotlin_value(kind: str | None, value: object) -> tuple[str, str]:
    """一端取值到（Kotlin 类型，表达式）。"""
    if kind == "color" and isinstance(value, str):
        return "Color", f"Color(0x{_argb(value)})"
    if kind == "dimension" and isinstance(value, str):
        pixels = PX.match(value)
        if pixels is not None:
            return "Dp", f"{pixels.group('number')}.dp"
        remainder = REM.match(value)
        if remainder is not None:
            sp = format((Decimal(remainder.group("number")) * 16).normalize(), "f")
            return "TextUnit", f"{sp}.sp"
    if kind == "duration" and isinstance(value, str):
        return "Int", str(int(value.removesuffix("ms")))
    if kind == "cubicBezier" and isinstance(value, list):
        numbers = ", ".join(f"{_number(item)}f" for item in value)
        return "CubicBezierEasing", f"CubicBezierEasing({numbers})"
    if isinstance(value, int):
        return "Int", str(value)
    if isinstance(value, float):
        return "Float", f"{_number(value)}f"
    raise TokenError(f"取值 {value!r}（类型 {kind}）没有 Compose 形态，映射表不该给它属性名")


def render_css(index: Index, digest: str) -> str:
    """CSS 自定义属性：浅色进 ``:root``，深色在系统偏好深色时覆盖同名变量。"""
    blocks: dict[str, list[str]] = {"light": [], "dark": []}
    group = ""
    for row in TOKEN_ROWS:
        if row.css is None:
            continue
        block = blocks["dark" if row.subkey == "dark" else "light"]
        if row.path.split(".")[0] != group:
            group = row.path.split(".")[0]
            block.append(f"  /* {group} */")
        kind, value = index[row.path, row.subkey]
        block.append(f"  {row.css}: {_css_value(kind, value)};")
    light = "\n".join(blocks["light"])
    dark = "\n".join(f"  {line}" for line in blocks["dark"])
    return (
        f"/* 生成物，勿手改：{GENERATOR} 重算覆盖本文件。 */\n"
        f"/* 源文件：{SOURCE_LABEL} */\n"
        f"/* 源内容 sha256：{digest} */\n\n"
        "/* 浅色为默认；系统偏好深色时下列同名变量被覆盖。 */\n"
        f":root {{\n{light}\n}}\n\n"
        f"@media (prefers-color-scheme: dark) {{\n  :root {{\n{dark}\n  }}\n}}\n"
    )


def render_kotlin(index: Index, digest: str) -> str:
    """Compose 主题：每组一个 object，``val`` 按真源路径字典序。"""
    groups: dict[str, list[str]] = {}
    types: set[str] = set()
    for row in TOKEN_ROWS:
        if row.kotlin is None:
            continue
        kind, value = index[row.path, row.subkey]
        kotlin_type, expression = _kotlin_value(kind, value)
        types.add(kotlin_type)
        groups.setdefault(_kotlin_object(row), []).append(
            f"    val {row.kotlin}: {kotlin_type} = {expression}"
        )
    imports = {KOTLIN_IMPORTS[name] for name in types if name in KOTLIN_IMPORTS}
    imports |= {KOTLIN_UNIT_IMPORTS[name] for name in types if name in KOTLIN_UNIT_IMPORTS}
    lines = [f"// 生成物，勿手改：{GENERATOR} 重算覆盖本文件。"]
    lines += [f"// 源文件：{SOURCE_LABEL}", f"// 源内容 sha256：{digest}", ""]
    lines += [f"package {KOTLIN_PACKAGE}", "", *(f"import {name}" for name in sorted(imports))]
    lines += [""]
    for name in sorted(groups):
        lines += [f"object {name} {{", *groups[name], "}", ""]
    return "\n".join(lines).rstrip("\n") + "\n"


def _shown(path: Path) -> str:
    """报告用路径：能相对仓库根就相对，便于对号入座。"""
    try:
        return path.resolve().relative_to(_REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def write_all(contents: dict[str, str], out_dir: Path) -> None:
    """整文件覆盖写盘：UTF-8、LF、父目录按需创建。"""
    for name in sorted(contents):
        path = out_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents[name], encoding="utf-8", newline="\n")
    print("已生成：" + "、".join(_shown(out_dir / name) for name in sorted(contents)))


def compare(contents: dict[str, str], out_dir: Path) -> int:
    """重算内容与磁盘按原始字节比对：一致返回 0，否则逐件打印 unified diff 并返回 1。"""
    stale: list[str] = []
    for name in sorted(contents):
        path = out_dir / name
        disk = path.read_bytes().decode("utf-8") if path.is_file() else None
        if disk == contents[name]:
            continue
        stale.append(name)
        print(("不一致：" if disk is not None else "缺失：") + _shown(path))
        if disk is not None:
            diff = difflib.unified_diff(
                disk.splitlines(),
                contents[name].splitlines(),
                fromfile=f"{_shown(path)}（磁盘）",
                tofile=f"{_shown(path)}（重算）",
                lineterm="",
            )
            note = f"字节不同：{_shown(path)} 差在行尾等不可见字节"
            print("\n".join(list(diff) or [note]))
    if not stale:
        print(f"令牌产物与真源一致：{len(contents)} 件")
        return 0
    print(f"令牌产物与真源不一致：{len(stale)} 件；跑 {GENERATOR} 重算")
    return 1


def main(argv: list[str] | None = None) -> int:
    """入口：无参数写盘；``--check`` 只比对。退出码 0 通过、1 不一致、2 真源或映射不成立。"""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if any(flag in arguments for flag in ("-h", "--help")):
        print(USAGE)
        return 0
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--source", type=Path, default=SOURCE_PATH)
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR)
    parsed = parser.parse_args(arguments)
    try:
        contents = build_outputs(parsed.source.read_text(encoding="utf-8"))
    except OSError as error:
        print(f"读不了真源：{error}")
        return 2
    except TokenError as error:
        print(f"生成失败：{error}")
        return 2
    if parsed.check:
        return compare(contents, parsed.out_dir)
    write_all(contents, parsed.out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
