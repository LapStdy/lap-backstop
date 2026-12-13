"""生成文档对账用例：行尾只改 CRLF、字符一个没动时同样判红并点名文件。

门禁的「生成物对账」轴跑 ``python scripts/gen_docs.py --check``，它重算四张表并与
磁盘比对、不改写工作区。本文件覆盖四类判定——生成物只把行尾从 LF 改成 CRLF 时判红
并点名该文件；行尾改回 LF 后重新判绿；内容改一个字仍判红；不带参数重算写盘只写 LF。
临时篡改一律写在 ``tmp_path``：用例把生成器模块的 ``OUT_DIR`` 指到临时副本，
入库的 ``docs/_generated/`` 不被触碰。
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "gen_docs.py"
_OUT_DIR = _REPO_ROOT / "docs" / "_generated"
_NAME = "capabilities.md"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("gen_docs_under_test", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # importlib 加载的模块先注册进 sys.modules，避免机制按名回查时找不到。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gen_docs = _load()


def _artifacts_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把入库生成物复制到临时目录，并把生成器的产物目录指过去。"""
    destination = tmp_path / "generated"
    shutil.copytree(_OUT_DIR, destination)
    monkeypatch.setattr(gen_docs, "OUT_DIR", destination)
    return destination


def _as_crlf(out_dir: Path) -> Path:
    """把一份生成物的行尾换成 CRLF：模拟编辑器在 Windows 上按 CRLF 保存。"""
    path = out_dir / _NAME
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    return path


def test_check_rejects_line_ending_only_change(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """行尾只改 CRLF、字符一个没动：--check 判红并指出是哪一件生成物。"""
    out_dir = _artifacts_copy(tmp_path, monkeypatch)
    _as_crlf(out_dir)

    assert gen_docs.main(["--check"]) == 1
    printed = capsys.readouterr().out
    assert _NAME in printed
    assert "行尾" in printed


def test_check_passes_after_restore(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """行尾改回 LF 后与重算结果字节一致：--check 判绿。"""
    out_dir = _artifacts_copy(tmp_path, monkeypatch)
    path = _as_crlf(out_dir)
    assert gen_docs.main(["--check"]) == 1
    capsys.readouterr()

    path.write_bytes((_OUT_DIR / _NAME).read_bytes())
    assert gen_docs.main(["--check"]) == 0
    assert "一致" in capsys.readouterr().out


def test_check_still_rejects_content_change(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """内容改一个字、行尾保持 LF：--check 仍判红并打印该行差异。"""
    out_dir = _artifacts_copy(tmp_path, monkeypatch)
    path = out_dir / _NAME
    text = path.read_bytes().decode("utf-8")
    path.write_bytes(text.replace("能力矩阵", "能力表", 1).encode("utf-8"))

    assert gen_docs.main(["--check"]) == 1
    printed = capsys.readouterr().out
    assert _NAME in printed
    assert "能力表" in printed


def test_write_all_stays_lf(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """不带参数重算写盘：产物按 UTF-8 + LF 落盘，与 .gitattributes 的 eol=lf 一致。"""
    destination = tmp_path / "fresh"
    monkeypatch.setattr(gen_docs, "OUT_DIR", destination)

    assert gen_docs.main([]) == 0
    capsys.readouterr()
    written = sorted(destination.iterdir())
    assert [path.name for path in written] == [
        "capabilities.md",
        "endpoints.md",
        "errors.md",
        "schema.md",
    ]
    for path in written:
        raw = path.read_bytes()
        assert b"\r" not in raw
        assert raw.endswith(b"\n")
