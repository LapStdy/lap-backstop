"""check_doc_links 检查器用例：相对链接存在性、篇号一致性与跳过口径。

判据是 docs/13-工程-门禁与交付.md 的门禁轴口径：相对链接目标必须存在；篇号式
链接文本（``[05]``、``[05 篇]``、``[05 数据模型]``）必须等于目标篇首 ``# NN ·`` 的
NN；文件名式文本、ADR 与归档目标只判存在性。用例在临时目录造假件，不读写真实 docs。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "check_doc_links.py"


def _load_checker() -> Any:
    spec = importlib.util.spec_from_file_location("check_doc_links_under_test", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclass 装饰器按 __module__ 回查 sys.modules，先注册再执行。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


checker = _load_checker()


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _scan(docs: Path) -> list[Any]:
    _files, _links, reds = checker.collect(docs)
    return reds


def test_valid_link_passes(tmp_path: Path) -> None:
    _write(tmp_path / "05-插件.md", "# 05 · 插件\n")
    _write(
        tmp_path / "索引.md",
        "[05](05-插件.md) 与 [05 篇](05-插件.md) 与 [05 数据模型](05-插件.md)\n",
    )
    assert _scan(tmp_path) == []


def test_missing_target_is_red(tmp_path: Path) -> None:
    _write(tmp_path / "索引.md", "[01](01-不存在.md)\n")
    reds = _scan(tmp_path)
    assert [(red.kind, red.line) for red in reds] == [("missing", 1)]


def test_number_mismatch_is_red(tmp_path: Path) -> None:
    _write(tmp_path / "05-插件.md", "# 05 · 插件\n")
    _write(tmp_path / "索引.md", "[06](05-插件.md)\n")
    reds = _scan(tmp_path)
    assert [(red.kind, red.line) for red in reds] == [("number", 1)]
    assert "06" in reds[0].detail
    assert "05" in reds[0].detail


def test_anchor_and_external_links_are_skipped(tmp_path: Path) -> None:
    _write(
        tmp_path / "索引.md",
        "[本章](#本章)\n[外链](https://example.com/x.md)\n[邮件](mailto:a@example.com)\n",
    )
    assert _scan(tmp_path) == []


def test_link_with_anchor_checks_target_file(tmp_path: Path) -> None:
    _write(tmp_path / "05-插件.md", "# 05 · 插件\n")
    _write(tmp_path / "索引.md", "[05](05-插件.md#能力)\n[05](05-缺失.md#能力)\n")
    reds = _scan(tmp_path)
    assert [(red.kind, red.line) for red in reds] == [("missing", 2)]


def test_code_block_links_are_skipped(tmp_path: Path) -> None:
    _write(
        tmp_path / "索引.md",
        "```\n[99](99-不存在.md)\n```\n\n~~~\n[99](99-不存在.md)\n~~~\n",
    )
    assert _scan(tmp_path) == []


def test_filename_style_text_checks_existence_only(tmp_path: Path) -> None:
    _write(tmp_path / "05-插件.md", "# 06 · 插件\n")
    _write(tmp_path / "索引.md", "[05-插件.md](05-插件.md)\n[05:12](05-插件.md)\n")
    assert _scan(tmp_path) == []


def test_adr_target_checks_existence_only(tmp_path: Path) -> None:
    _write(tmp_path / "adr" / "0018-许可.md", "# 许可\n")
    _write(tmp_path / "索引.md", "[01](adr/0018-许可.md)\n[01](adr/0019-缺失.md)\n")
    reds = _scan(tmp_path)
    assert [(red.kind, red.line) for red in reds] == [("missing", 2)]


def test_main_returns_two_for_missing_docs_dir(tmp_path: Path) -> None:
    assert checker.main(["--docs-dir", str(tmp_path / "不存在")]) == 2
