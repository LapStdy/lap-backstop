"""按改动面选轴的判据：文档改动只选文档对账，代码改动按 import 闭包收窄。

用例都造在 tmp_path 里：合成一个最小包树，避免依赖真实仓库的目录现状；判断逻辑
（``choose``）用 monkeypatch 替换掉 git 读取，只验判定与选择结果。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "test_selection.py"


def _load_selection() -> ModuleType:
    spec = importlib.util.spec_from_file_location("test_selection_under_test", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


selection = _load_selection()


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _docs_repo(root: Path) -> None:
    """合成仓库里放上两个读 docs 的用例，docs 模式才有可跑的选择器。"""
    _write(
        root,
        {
            "tests/contract/test_api_docs.py": "def test_docs() -> None:\n    assert True\n",
            "tests/unit/test_requirement_trace.py": "def test_trace() -> None:\n    assert True\n",
        },
    )


def test_git_unavailable_means_full(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert selection.changed_paths(plain) == ()
    assert selection.choose(plain).mode == "full"


def test_quoted_git_paths_are_unwrapped() -> None:
    """中文文件名在 git 默认 quotepath 下带引号且转义，判扩展名前必须先剥掉引号。"""
    assert selection._unquote('"docs/12-\\346\\265\\213.md"') == "docs/12-\\346\\265\\213.md"
    assert selection._unquote("docs/12-x.md") == "docs/12-x.md"
    assert selection._unquote('"') == '"'


def test_docs_only_changes_choose_docs_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _docs_repo(tmp_path)
    monkeypatch.setattr(selection, "changed_paths", lambda _root: ("docs/12-x.md", "README.md"))
    result = selection.choose(tmp_path)
    assert result.mode == "docs"
    assert result.tests == (
        "tests/contract/test_api_docs.py",
        "tests/unit/test_requirement_trace.py",
    )


def test_docs_without_check_tests_falls_back_to_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(selection, "changed_paths", lambda _root: ("README.md",))
    assert selection.choose(empty).mode == "full"


def test_contract_and_storage_changes_force_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for path in ("contracts/context.py", "storage/schema/001.sql", "pyproject.toml"):
        monkeypatch.setattr(selection, "changed_paths", lambda _root, path=path: (path,))
        assert selection.choose(tmp_path).mode == "full", path


def test_scripts_changes_select_unit_layer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(selection, "changed_paths", lambda _root: ("scripts/check_artifacts.py",))
    result = selection.choose(tmp_path)
    assert result.mode == "affected"
    assert result.tests == ("tests/unit",)


def test_scripts_mixed_with_tests_still_selects_unit_layer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = ("scripts/gate.py", "tests/unit/test_gate.py")
    monkeypatch.setattr(selection, "changed_paths", lambda _root: paths)
    assert selection.choose(tmp_path).tests == ("tests/unit",)


def test_import_closure_selects_only_affected_test_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(
        tmp_path,
        {
            "core/__init__.py": "",
            "core/leaf.py": "VALUE = 1\n",
            "core/branch.py": "from core.leaf import VALUE\n",
            "tests/unit/test_branch.py": (
                "from core.branch import VALUE\n\n\ndef test_value() -> None:\n"
                "    assert VALUE == 1\n"
            ),
            "tests/unit/test_other.py": "def test_other() -> None:\n    assert True\n",
            "tests/unit/test_structure_limits.py": "def test_limits() -> None:\n    assert True\n",
            "tests/unit/test_bulk_0.py": "def test_bulk() -> None:\n    pass\n",
            "tests/unit/test_bulk_1.py": "def test_bulk() -> None:\n    pass\n",
            "tests/unit/test_bulk_2.py": "def test_bulk() -> None:\n    pass\n",
        },
    )
    monkeypatch.setattr(selection, "changed_paths", lambda _root: ("core/leaf.py",))
    result = selection.choose(tmp_path)
    assert result.mode == "affected"
    assert "tests/unit/test_branch.py" in result.tests
    assert "tests/unit/test_other.py" not in result.tests
    # 结构上限随代码改动一起跑：改了源码就可能顶破函数/模块上限。
    assert "tests/unit/test_structure_limits.py" in result.tests


def test_changed_test_module_is_selected_directly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {
        "core/__init__.py": "",
        "core/leaf.py": "VALUE = 1\n",
        "tests/unit/test_leaf.py": "def test_leaf() -> None:\n    assert True\n",
        "tests/unit/test_other.py": "def test_other() -> None:\n    assert True\n",
    }
    _write(tmp_path, files)
    for index in range(6):
        path = f"tests/unit/test_bulk_{index}.py"
        _write(tmp_path, {path: "def test_bulk() -> None:\n    pass\n"})
    monkeypatch.setattr(selection, "changed_paths", lambda _root: ("tests/unit/test_leaf.py",))
    result = selection.choose(tmp_path)
    assert result.mode == "affected"
    assert "tests/unit/test_leaf.py" in result.tests


def test_wide_blast_radius_falls_back_to_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {"core/__init__.py": "", "core/hub.py": "VALUE = 1\n"}
    for index in range(4):
        files[f"tests/unit/test_{index}.py"] = (
            "from core.hub import VALUE\n\n\ndef test_value() -> None:\n"
            f"    assert VALUE == {index}\n"
        )
    _write(tmp_path, files)
    monkeypatch.setattr(selection, "changed_paths", lambda _root: ("core/hub.py",))
    assert selection.choose(tmp_path).mode == "full"


def test_relative_import_resolves_to_package(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "core/__init__.py": "",
            "core/env/__init__.py": "",
            "core/env/service.py": "from . import helpers\nfrom ..clock import Clock\n",
            "core/clock.py": "",
            "core/env/helpers.py": "",
        },
    )
    graph = selection.build_graph(tmp_path)
    assert graph["core.env.service"] == frozenset({"core.env", "core.env.helpers", "core.clock"})


def test_module_name_maps_only_importable_roots() -> None:
    assert selection._module_name("core/env/service.py") == "core.env.service"
    assert selection._module_name("tests/unit/test_x.py") == "tests.unit.test_x"
    assert selection._module_name("core/env/__init__.py") == "core.env"
    assert selection._module_name("scripts/gate.py") == ""
    assert selection._module_name("docs/01-x.md") == ""
