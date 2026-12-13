"""结构白名单检查器用例：白名单、ADR 命名与跳号、scripts/ 平铺与条件项。

用例都造在 tmp_path 里，不依赖仓库现状；唯一读真实仓库的一条确认当前树干能过本检查。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "check_project_structure.py"


def _load_checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_project_structure_under_test", _SCRIPT_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


checker = _load_checker()


def _write(root: Path, files: dict[str, str]) -> None:
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def _run(root: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = checker.main([str(root)])
    return code, capsys.readouterr().out


def _clean_tree(root: Path) -> None:
    """最小合规树：白名单目录与根文件各取代表，ADR 编号连续。"""
    _write(
        root,
        {
            "core/__init__.py": "",
            "docs/01-总览.md": "# 总览\n",
            "docs/adr/0000-template.md": "# 模板\n",
            "docs/adr/0001-分层与目录结构.md": "# 决策\n",
            "scripts/tool.py": "",
            "README.md": "# 项目\n",
            "AGENTS.md": "# 规矩\n",
            ".gitignore": "data/\n",
        },
    )


def test_clean_tree_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _clean_tree(tmp_path)
    code, output = _run(tmp_path, capsys)
    assert code == 0
    assert "结构白名单：PASS" in output
    assert "跳过：research/" in output
    assert "WARN" not in output


def test_unknown_top_dir_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _clean_tree(tmp_path)
    (tmp_path / "tmpcheck").mkdir()
    code, output = _run(tmp_path, capsys)
    assert code == 1
    assert "tmpcheck/" in output
    assert "顶层目录不在白名单" in output
    assert "改法：" in output


def test_unknown_root_file_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _clean_tree(tmp_path)
    _write(tmp_path, {"NOTES.md": "# 随手记\n"})
    code, output = _run(tmp_path, capsys)
    assert code == 1
    assert "NOTES.md" in output
    assert "根文件不在白名单" in output


def test_adr_0018_exceptions_pass(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _clean_tree(tmp_path)
    (tmp_path / "assets").mkdir()
    _write(tmp_path, {"NOTICE": "第三方声明\n"})
    code, output = _run(tmp_path, capsys)
    assert code == 0, output


def test_runtime_and_tool_dirs_are_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _clean_tree(tmp_path)
    for name in ("data", "logs", ".agents", ".idea", ".trae", "__pycache__", ".pytest_cache"):
        (tmp_path / name).mkdir()
    _write(tmp_path, {"maa-session.json": "{}", ".agents/worktrees/x/a.py": ""})
    code, output = _run(tmp_path, capsys)
    assert code == 0, output


def test_adr_gap_is_warn_not_blocking(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _clean_tree(tmp_path)
    _write(tmp_path, {"docs/adr/0013-HTTP传输用标准库.md": "# 决策\n"})
    code, output = _run(tmp_path, capsys)
    assert code == 0
    assert "WARN docs/adr 0012" in output
    assert "编号应从 0001 连续递增" in output


def test_registered_gap_reason_replaces_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """并行分支先占号时登记的原因要替掉默认文案，登记项本身不能被清空后失效。"""
    _clean_tree(tmp_path)
    _write(tmp_path, {"docs/adr/0013-HTTP传输用标准库.md": "# 决策\n"})
    monkeypatch.setitem(checker.ADR_KNOWN_GAPS, 12, "并行分支先占用该编号")
    code, output = _run(tmp_path, capsys)
    assert code == 0
    registered = [line for line in output.splitlines() if "docs/adr 0012" in line]
    assert len(registered) == 1
    assert "并行分支先占用该编号" in registered[0]
    assert "编号应从 0001 连续递增" not in registered[0]


def test_other_adr_gap_is_warn(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _clean_tree(tmp_path)
    _write(tmp_path, {"docs/adr/0003-通知出站.md": "# 决策\n"})
    code, output = _run(tmp_path, capsys)
    assert code == 0
    assert "WARN docs/adr 0002" in output


def test_adr_duplicate_number_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _clean_tree(tmp_path)
    _write(tmp_path, {"docs/adr/0001-第二个决策.md": "# 决策\n"})
    code, output = _run(tmp_path, capsys)
    assert code == 1
    assert "编号 0001 重复" in output


def test_adr_bad_name_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _clean_tree(tmp_path)
    _write(tmp_path, {"docs/adr/ADR-9.md": "# 决策\n"})
    code, output = _run(tmp_path, capsys)
    assert code == 1
    assert "ADR 文件名不是" in output


def test_scripts_subdirectory_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _clean_tree(tmp_path)
    _write(tmp_path, {"scripts/nested/tool.py": ""})
    code, output = _run(tmp_path, capsys)
    assert code == 1
    assert "scripts/nested/" in output
    assert "只放平铺单文件" in output


def test_scripts_bad_suffix_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _clean_tree(tmp_path)
    _write(tmp_path, {"scripts/notes.txt": ""})
    code, output = _run(tmp_path, capsys)
    assert code == 1
    assert "scripts/notes.txt" in output


def test_scripts_toml_whitelist_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """受管事实白名单按规范库放在 scripts/ 同目录，不算非平铺文件。"""
    _clean_tree(tmp_path)
    _write(tmp_path, {"scripts/guarded_facts.toml": ""})
    code, output = _run(tmp_path, capsys)
    assert code == 0, output


def test_research_requires_index_and_entry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _clean_tree(tmp_path)
    _write(tmp_path, {"research/2026-11-29-主题/01-明细.md": "# 明细\n"})
    code, output = _run(tmp_path, capsys)
    assert code == 1
    assert "research/README.md" in output
    assert "缺少入口文件 00-*.md" in output
    _write(
        tmp_path,
        {"research/README.md": "| 主题 |\n", "research/2026-11-29-主题/00-README.md": "# 任务\n"},
    )
    code, output = _run(tmp_path, capsys)
    assert code == 0, output


def test_top_dir_whitelist_rejects_skills(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Profile B 的顶层白名单不含 skills/ 与 evals/，新增它们仍要先写 ADR。"""
    _clean_tree(tmp_path)
    _write(tmp_path, {"skills/demo/SKILL.md": "---\nname: demo\n---\n正文\n"})
    code, output = _run(tmp_path, capsys)
    assert code == 1
    assert "skills/：顶层目录不在白名单" in output


def _skill_problems(tmp_path: Path) -> list[str]:
    return [finding.problem for finding in checker.check_skills(tmp_path)]


def test_skill_name_must_match_directory(tmp_path: Path) -> None:
    """条件项按函数验：白名单经 ADR 扩展出 skills/ 后直接生效。"""
    _write(tmp_path, {"skills/demo/SKILL.md": "---\nname: other\n---\n正文\n"})
    assert any("与目录名不一致" in problem for problem in _skill_problems(tmp_path))
    _write(tmp_path, {"skills/demo/SKILL.md": "---\nname: demo\n---\n正文\n"})
    assert _skill_problems(tmp_path) == []


def test_skill_without_skill_md_fails(tmp_path: Path) -> None:
    _write(tmp_path, {"skills/demo/README.md": "# 说明\n"})
    assert any("缺少 SKILL.md" in problem for problem in _skill_problems(tmp_path))


def _eval_problems(tmp_path: Path) -> list[str]:
    return [finding.where for finding in checker.check_evals(tmp_path)]


def test_eval_must_have_same_named_skill_or_script(tmp_path: Path) -> None:
    _write(tmp_path, {"evals/orphan/cases/a.md": ""})
    assert _eval_problems(tmp_path) == ["evals/orphan/"]
    _write(tmp_path, {"scripts/orphan.py": ""})
    assert _eval_problems(tmp_path) == []
    _write(tmp_path, {"skills/orphan/SKILL.md": "---\nname: orphan\n---\n正文\n"})
    assert _eval_problems(tmp_path) == []


def test_missing_root_returns_environment_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checker.main([str(tmp_path / "missing")])
    assert capsys.readouterr().err.strip().startswith("根目录不存在")


def test_repo_itself_passes(capsys: pytest.CaptureFixture[str]) -> None:
    """树干自身必须过本检查：白名单漏项会让门禁在每台机器上假红。"""
    code, output = _run(_REPO_ROOT, capsys)
    assert code == 0, output
    assert "结构白名单：PASS" in output
