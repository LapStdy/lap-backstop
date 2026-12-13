"""前端原型页面的外部资源引用与 NOTICE、docs/14 的登记核对。

页面引用与许可登记分属两类文件，人工维护容易只改一边。本用例从原型页面抽出
http(s) 引用，逐条核对：域名出现在 NOTICE；库名或字体族名同时出现在 NOTICE 与
docs/14 的第三方引用表。注释里的引用、相对路径与本机地址不算对外部资源的引用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
PROTOTYPE_DIR = ROOT / "docs" / "frontend" / "prototype"
NOTICE_PATH = ROOT / "NOTICE"
LICENSE_DOC_PATH = ROOT / "docs" / "14-工程-变更与许可.md"

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
THIRD_PARTY_HEADING = "## 第三方引用"

_COMMENTS = re.compile(r"<!--.*?-->|/\*.*?\*/", re.DOTALL)
_SCRIPT_SRC = re.compile(r"<script\b[^>]*?\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
_LINK_HREF = re.compile(r"<link\b[^>]*?\bhref\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
_CSS_IMPORT = re.compile(
    r"@import\s+(?:url\(\s*(?:[\"']([^\"']+)[\"']|([^\"')\s]+))\s*\)|[\"']([^\"']+)[\"'])",
    re.IGNORECASE,
)
_CSS_URL = re.compile(r"url\(\s*[\"']?(https?://[^\"')]+)[\"']?\s*\)", re.IGNORECASE)

# 抽取来源按「先标立场、再补样式表内引用」排；同一 URL 被两条规则命中时保留先出现的来源。
_MARKUP_SOURCES = (
    (_SCRIPT_SRC, "script src", (1,)),
    (_LINK_HREF, "link href", (1,)),
    (_CSS_IMPORT, "CSS @import", (1, 2, 3)),
    (_CSS_URL, "CSS url()", (1,)),
)


@dataclass(frozen=True, slots=True)
class ExternalReference:
    """页面里的一条外部引用：URL、抽取来源与所在行。"""

    url: str
    source: str
    line: int

    @property
    def host(self) -> str:
        return (urlsplit(self.url).hostname or "").lower()

    @property
    def resources(self) -> tuple[str, ...]:
        return resource_names(self.url)


def _blank_comments(text: str) -> str:
    """注释替换成等长空白：行号不漂，注释内容也不再参与抽取。"""
    return _COMMENTS.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), text)


def _first_group(match: re.Match[str], groups: tuple[int, ...]) -> str:
    for index in groups:
        value = match.group(index)
        if value:
            return value.strip()
    return ""


def external_references(text: str) -> tuple[ExternalReference, ...]:
    """页面文本里的外部引用，按出现位置排序；相对路径与本机地址剔除。"""
    clean = _blank_comments(text)
    found: list[tuple[int, str, str]] = []
    for pattern, source, groups in _MARKUP_SOURCES:
        for match in pattern.finditer(clean):
            url = _first_group(match, groups)
            if url.startswith(("http://", "https://")):
                found.append((match.start(), url, source))
    unique: dict[str, ExternalReference] = {}
    for position, url, source in sorted(found):
        if url not in unique:
            unique[url] = ExternalReference(url, source, clean.count("\n", 0, position) + 1)
    return tuple(ref for ref in unique.values() if ref.host not in LOCAL_HOSTS)


def _unversioned(segment: str) -> str:
    """去掉包名后的 ``@版本``；作用域前缀 ``@scope`` 原样保留。"""
    if "@" in segment and not segment.startswith("@"):
        return segment.rsplit("@", 1)[0]
    return segment


def resource_names(url: str) -> tuple[str, ...]:
    """从 URL 路径或查询参数取资源标识：字体取 family，npm 取包名，其余取首段名。"""
    parts = urlsplit(url)
    if (parts.hostname or "").lower() == "fonts.googleapis.com":
        families: list[str] = []
        for value in parse_qs(parts.query).get("family", []):
            name = value.split(":", 1)[0].strip()
            if name and name not in families:
                families.append(name)
        return tuple(families)
    segments = [segment for segment in parts.path.split("/") if segment]
    if not segments:
        return ()
    if segments[0] == "npm" and len(segments) > 1:
        if segments[1].startswith("@") and len(segments) > 2:
            return (f"{segments[1]}/{_unversioned(segments[2])}",)
        return (_unversioned(segments[1]),)
    return (_unversioned(segments[0]),)


def _contains(text: str, needle: str) -> bool:
    return needle.casefold() in text.casefold()


def third_party_rows(license_doc: str) -> tuple[str, ...]:
    """docs/14「第三方引用」一节的表格行。"""
    start = license_doc.find(THIRD_PARTY_HEADING)
    if start < 0:
        return ()
    end = license_doc.find("\n## ", start + len(THIRD_PARTY_HEADING))
    section = license_doc[start : end if end >= 0 else len(license_doc)]
    return tuple(line for line in section.splitlines() if line.lstrip().startswith("|"))


def registration_gaps(pages: dict[str, str], notice_text: str, license_doc: str) -> tuple[str, ...]:
    """逐条引用返回未登记项的描述；空元组表示页面与两处登记一致。"""
    rows = third_party_rows(license_doc)
    gaps: list[str] = []
    for page, text in sorted(pages.items()):
        for ref in external_references(text):
            where = f"{page}:{ref.line} {ref.url}"
            if not _contains(notice_text, ref.host):
                gaps.append(f"{where}：域名 {ref.host} 不在 NOTICE")
            for resource in ref.resources:
                if not _contains(notice_text, resource):
                    gaps.append(f"{where}：资源 {resource} 不在 NOTICE")
                if not any(_contains(row, resource) for row in rows):
                    gaps.append(f"{where}：资源 {resource} 不在 docs/14 第三方引用表")
    return tuple(gaps)


def _prototype_pages() -> dict[str, str]:
    return {
        path.name: path.read_text(encoding="utf-8") for path in sorted(PROTOTYPE_DIR.glob("*.html"))
    }


def test_prototype_external_references_are_registered() -> None:
    pages = _prototype_pages()
    assert pages, f"{PROTOTYPE_DIR} 下没有 html 页面，扫描范围失效"
    gaps = registration_gaps(
        pages,
        NOTICE_PATH.read_text(encoding="utf-8"),
        LICENSE_DOC_PATH.read_text(encoding="utf-8"),
    )
    assert not gaps, "页面外部引用未登记：\n" + "\n".join(gaps)


def test_extractor_covers_markup_and_css_sources() -> None:
    text = (
        '<script src="https://cdn.example.com/app.js"></script>\n'
        '<link rel="stylesheet" href="https://cdn.example.com/app.css">\n'
        '<style>@import url("https://cdn.example.com/base.css");\n'
        ".x { background: url(https://cdn.example.com/pic.png); }</style>\n"
        '<link rel="preconnect" href="https://fonts.example.com">\n'
        '@import url("./local.css");\n'
        ".y { background: url(http://127.0.0.1:8000/local.png); }\n"
    )
    assert [(ref.url, ref.source) for ref in external_references(text)] == [
        ("https://cdn.example.com/app.js", "script src"),
        ("https://cdn.example.com/app.css", "link href"),
        ("https://cdn.example.com/base.css", "CSS @import"),
        ("https://cdn.example.com/pic.png", "CSS url()"),
        ("https://fonts.example.com", "link href"),
    ]


def test_commented_references_do_not_count() -> None:
    text = (
        '<!-- <script src="https://cdn.example.com/old.js"></script> -->\n'
        '<style>/* @import url("https://cdn.example.com/old.css"); */</style>\n'
        '<link href="https://cdn.example.com/current.css">\n'
    )
    assert [ref.url for ref in external_references(text)] == ["https://cdn.example.com/current.css"]


def test_google_fonts_families_split_plus_and_encoded_space() -> None:
    url = (
        "https://fonts.googleapis.com/css2?"
        "family=Chakra+Petch:wght@400;500&family=Share%20Tech%20Mono&display=swap"
    )
    assert resource_names(url) == ("Chakra Petch", "Share Tech Mono")


def test_registered_reference_passes() -> None:
    url = "https://cdn.jsdelivr.net/npm/d3-array@3"
    pages = {"page.html": f'<script src="{url}"></script>'}
    notice = "jsdelivr 联网加载 <https://cdn.jsdelivr.net/npm/d3-array@3>\n"
    license_doc = "## 第三方引用\n\n| 对象 | 许可 |\n|---|---|\n| d3-array | ISC |\n"
    assert registration_gaps(pages, notice, license_doc) == ()


def test_unregistered_reference_reports_domain_and_resource() -> None:
    pages = {"page.html": '<script src="https://cdn.example.invalid/lib@1/x.js"></script>'}
    notice = "## 二、对外部项目的引用\n"
    license_doc = "## 第三方引用\n\n| 对象 | 许可 |\n|---|---|\n| 已登记库 | ISC |\n"
    gaps = registration_gaps(pages, notice, license_doc)
    assert any("cdn.example.invalid" in gap for gap in gaps)
    assert any("资源 lib" in gap for gap in gaps)


def test_resource_missing_from_license_table_is_reported() -> None:
    url = "https://cdn.jsdelivr.net/npm/d3-array@3"
    pages = {"page.html": f'<script src="{url}"></script>'}
    notice = f"<{url}>\n"
    license_doc = "## 第三方引用\n\n| 对象 | 许可 |\n|---|---|\n| 已登记库 | ISC |\n"
    gaps = registration_gaps(pages, notice, license_doc)
    assert any("docs/14" in gap and "d3-array" in gap for gap in gaps)
