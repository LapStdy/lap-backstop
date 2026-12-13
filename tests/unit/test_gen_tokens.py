"""设计令牌生成器用例：产物与真源一致、三类漂移判红、缺映射报错。

门禁的「令牌对账」轴跑 ``python scripts/gen_tokens.py --check``，它与 gen_docs
同形：只重算比对、不改写工作区。本文件覆盖六类判定——入库产物与真源重算一致时
退出 0；生成物被手改一个字符后判红并打印差异；只把行尾改成 CRLF、字符一个没动时
同样判红；行尾改回 LF 后重新判绿；真源色值改了却没重生成时判红；真源新增令牌却
没有映射时报错退出而不是静默跳过。临时改动一律写在 ``tmp_path``，入库产物与真源
不被触碰。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "gen_tokens.py"
_SOURCE_PATH = _REPO_ROOT / "docs" / "frontend" / "tokens" / "brand.tokens.json"
_OUT_DIR = _REPO_ROOT / "docs" / "frontend" / "tokens" / "generated"
_CSS_NAME = "tokens.generated.css"
_KOTLIN_NAME = "android/Tokens.kt"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("gen_tokens_under_test", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # importlib 加载的模块先注册进 sys.modules，避免机制按名回查时找不到。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gen_tokens = _load()


def _source_dict() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(_SOURCE_PATH.read_text(encoding="utf-8"))
    return data


def _artifacts_copy(tmp_path: Path) -> Path:
    """把入库产物复制到临时目录，供篡改与对账用例使用。"""
    destination = tmp_path / "generated"
    shutil.copytree(_OUT_DIR, destination)
    return destination


def _crlf_copy(out_dir: Path) -> Path:
    """把 CSS 产物的行尾换成 CRLF：模拟编辑器在 Windows 上按 CRLF 保存。"""
    path = out_dir / _CSS_NAME
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    return path


def test_check_passes_on_committed_artifacts(capsys: pytest.CaptureFixture[str]) -> None:
    """入库产物就是真源的重算结果：--check 退出 0 且说明两者一致。"""
    assert gen_tokens.main(["--check"]) == 0
    assert "一致" in capsys.readouterr().out


def test_help_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert gen_tokens.main(["--help"]) == 0
    assert "gen_tokens.py" in capsys.readouterr().out


def test_hand_edited_artifact_fails_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """生成物被手改一个字符：--check 判红，并打印差异与重新生成的指令。"""
    out_dir = _artifacts_copy(tmp_path)
    css_path = out_dir / _CSS_NAME
    lines = css_path.read_text(encoding="utf-8").splitlines()
    target = next(index for index, line in enumerate(lines) if line.startswith("  --color-"))
    lines[target] = lines[target] + " "
    css_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    assert gen_tokens.main(["--check", "--out-dir", str(out_dir)]) == 1
    printed = capsys.readouterr().out
    assert _CSS_NAME in printed
    assert lines[target] in printed
    assert "scripts/gen_tokens.py" in printed


def test_check_rejects_line_ending_only_change(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """生成物只把行尾改成 CRLF、字符一个没动：--check 判红并指出是哪一件产物。"""
    out_dir = _artifacts_copy(tmp_path)
    _crlf_copy(out_dir)

    assert gen_tokens.main(["--check", "--out-dir", str(out_dir)]) == 1
    printed = capsys.readouterr().out
    assert _CSS_NAME in printed
    assert "行尾" in printed


def test_check_passes_after_restore(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """行尾改回 LF 后与真源重算一致：--check 判绿。"""
    out_dir = _artifacts_copy(tmp_path)
    path = _crlf_copy(out_dir)
    assert gen_tokens.main(["--check", "--out-dir", str(out_dir)]) == 1
    capsys.readouterr()

    path.write_bytes((_OUT_DIR / _CSS_NAME).read_bytes())
    assert gen_tokens.main(["--check", "--out-dir", str(out_dir)]) == 0
    assert "一致" in capsys.readouterr().out


def test_check_still_rejects_content_change(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Compose 产物被改一个字符、行尾保持 LF：--check 仍判红并打印该行差异。"""
    out_dir = _artifacts_copy(tmp_path)
    kotlin_path = out_dir / _KOTLIN_NAME
    text = kotlin_path.read_bytes().decode("utf-8")
    kotlin_path.write_bytes(text.replace("Color(0xFF", "Color(0xFE", 1).encode("utf-8"))

    assert gen_tokens.main(["--check", "--out-dir", str(out_dir)]) == 1
    printed = capsys.readouterr().out
    assert _KOTLIN_NAME in printed
    assert "0xFE" in printed


def test_source_change_without_regeneration_fails_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """真源色值改了却没重生成：磁盘产物仍是旧值，--check 判红。"""
    out_dir = _artifacts_copy(tmp_path)
    data = _source_dict()
    data["color"]["primitive"]["lime"]["$value"] = "#C6E850"
    source_path = tmp_path / "brand.tokens.json"
    source_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    arguments = ["--check", "--source", str(source_path), "--out-dir", str(out_dir)]
    assert gen_tokens.main(arguments) == 1
    printed = capsys.readouterr().out
    assert _CSS_NAME in printed
    assert "#C6E850" in printed


def test_unmapped_token_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """真源新增令牌却没有映射：报错退出，不静默跳过、不写盘。"""
    data = _source_dict()
    data["shape"]["radiusDock"] = {"$value": "20px"}
    source_path = tmp_path / "brand.tokens.json"
    source_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    out_dir = tmp_path / "generated"

    assert gen_tokens.main(["--source", str(source_path), "--out-dir", str(out_dir)]) == 2
    printed = capsys.readouterr().out
    assert "shape.radiusDock" in printed
    assert "映射" in printed
    assert not out_dir.exists()


def test_dtcg_object_form_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """DTCG 对象形态的取值（``{"value": …, "unit": …}``）不支持：报错要求先迁移。"""
    data = _source_dict()
    data["shape"]["radiusCard"]["$value"] = {"value": 12, "unit": "px"}
    source_path = tmp_path / "brand.tokens.json"
    source_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    code = gen_tokens.main(["--source", str(source_path), "--out-dir", str(tmp_path / "out")])
    assert code == 2
    assert "shape.radiusCard" in capsys.readouterr().out


def test_generation_is_deterministic_and_carries_source_digest() -> None:
    """同一真源连跑两次字节一致；两件产物都带源文件路径与源内容 sha256。"""
    source_text = _SOURCE_PATH.read_text(encoding="utf-8")
    first = gen_tokens.build_outputs(source_text)
    second = gen_tokens.build_outputs(source_text)
    assert first == second
    assert set(first) == {_CSS_NAME, _KOTLIN_NAME}
    digest = hashlib.sha256(source_text.encode("utf-8")).hexdigest()
    for content in first.values():
        assert digest in content
        assert "docs/frontend/tokens/brand.tokens.json" in content
        assert "scripts/gen_tokens.py" in content
        assert "\r" not in content
