"""install_git_hooks 用例：钩子内容、可重复执行、备份、公共 hooks 落点与参数校验。"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "install_git_hooks.py"


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location("install_git_hooks_under_test", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


install_git_hooks = _load_script()


def _git(repo: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """在临时仓库里跑一条 git 命令；失败直接断言，避免用例在半个仓库上继续跑。"""
    completed = subprocess.run(
        ["git", "-C", str(repo), *arguments],
        capture_output=True,
        check=False,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    return completed


def _init_repo_with_commit(repo: Path) -> None:
    """建一个能加 linked worktree 的最小仓库：身份与首个提交都落在临时目录里。"""
    repo.mkdir()
    _git(repo, "init", "--quiet")
    _git(repo, "config", "user.name", "install-git-hooks-test")
    _git(repo, "config", "user.email", "install-git-hooks-test@example.invalid")
    _git(repo, "commit", "--allow-empty", "--quiet", "-m", "init")


def test_installs_hook_with_gate_command(tmp_path: Path) -> None:
    result = install_git_hooks.install_pre_commit_hook(tmp_path)
    content = result.hook_path.read_text(encoding="utf-8")
    assert content == install_git_hooks.HOOK_TEMPLATE
    assert "python scripts/gate.py" in content
    assert "\r\n" not in content
    if os.name != "nt":
        assert result.hook_path.stat().st_mode & 0o111
    assert result.backup_path is None


def test_reinstall_without_changes_keeps_no_backup(tmp_path: Path) -> None:
    first = install_git_hooks.install_pre_commit_hook(tmp_path)
    second = install_git_hooks.install_pre_commit_hook(tmp_path)
    assert second.hook_path.read_text(encoding="utf-8") == first.hook_path.read_text(
        encoding="utf-8"
    )
    assert second.backup_path is None


def test_install_backs_up_foreign_hook(tmp_path: Path) -> None:
    hooks = tmp_path / ".git" / "hooks"
    hooks.mkdir(parents=True)
    hooks.joinpath("pre-commit").write_text("echo legacy\n", encoding="utf-8")
    result = install_git_hooks.install_pre_commit_hook(tmp_path)
    assert result.backup_path is not None
    assert result.backup_path.read_text(encoding="utf-8") == "echo legacy\n"
    assert result.hook_path.read_text(encoding="utf-8") == install_git_hooks.HOOK_TEMPLATE


def test_reinstall_after_backup_keeps_single_backup(tmp_path: Path) -> None:
    hooks = tmp_path / ".git" / "hooks"
    hooks.mkdir(parents=True)
    hooks.joinpath("pre-commit").write_text("echo legacy\n", encoding="utf-8")
    install_git_hooks.install_pre_commit_hook(tmp_path)
    again = install_git_hooks.install_pre_commit_hook(tmp_path)
    assert again.backup_path is None
    assert len(list(hooks.glob("*.bak"))) == 1


def test_rejects_foreign_root_without_installing(tmp_path: Path) -> None:
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    assert install_git_hooks.main(["--root", str(foreign)]) == 2
    assert not (foreign / ".git").exists()


def test_nested_subdir_keeps_hook_in_target_root(tmp_path: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git 不可用，无法构造外层仓")
    outer = tmp_path / "outer"
    target = outer / "inner"
    target.mkdir(parents=True)
    completed = subprocess.run(
        ["git", "-C", str(outer), "init", "--quiet"],
        capture_output=True,
        check=False,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    result = install_git_hooks.install_pre_commit_hook(target)
    assert result.hook_path == target / ".git" / "hooks" / "pre-commit"
    assert result.hook_path.read_text(encoding="utf-8") == install_git_hooks.HOOK_TEMPLATE
    assert not (outer / ".git" / "hooks" / "pre-commit").exists()


def test_resolve_repo_root_accepts_repo_root_and_relative_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(_REPO_ROOT)
    assert install_git_hooks.resolve_repo_root(_REPO_ROOT) == _REPO_ROOT.resolve()
    assert install_git_hooks.resolve_repo_root(Path(".")) == _REPO_ROOT.resolve()
    assert install_git_hooks.resolve_repo_root(Path("./scripts/..")) == _REPO_ROOT.resolve()


def _record_installs(monkeypatch: pytest.MonkeyPatch, installed: list[Path]) -> None:
    """替换真实安装：只记录落点，参数校验用例不碰仓库自己的 hooks 目录。"""

    def fake_install(repo_root: Path) -> Any:
        installed.append(repo_root)
        return install_git_hooks.HookInstall(repo_root / "hooks" / "pre-commit", None)

    monkeypatch.setattr(install_git_hooks, "install_pre_commit_hook", fake_install)


def test_main_rejects_root_without_value(monkeypatch: pytest.MonkeyPatch) -> None:
    installed: list[Path] = []
    _record_installs(monkeypatch, installed)
    assert install_git_hooks.main(["--root"]) == 2
    assert installed == []


def test_main_rejects_empty_root_value(monkeypatch: pytest.MonkeyPatch) -> None:
    installed: list[Path] = []
    _record_installs(monkeypatch, installed)
    assert install_git_hooks.main(["--root", ""]) == 2
    assert installed == []


def test_linked_worktree_installs_into_common_hooks(tmp_path: Path) -> None:
    """linked worktree 的 `.git` 是文件，钩子必须落到公共 hooks 而不是 worktree 自己的路径。"""
    if shutil.which("git") is None:
        pytest.skip("git 不可用，无法构造 linked worktree")
    repo = tmp_path / "repo"
    _init_repo_with_commit(repo)
    worktree = tmp_path / "linked"
    _git(repo, "worktree", "add", "--quiet", str(worktree))
    common_raw = _git(worktree, "rev-parse", "--git-common-dir").stdout.strip()
    common_dir = Path(common_raw)
    if not common_dir.is_absolute():
        common_dir = worktree / common_dir
    result = install_git_hooks.install_pre_commit_hook(worktree)
    expected = common_dir / "hooks" / "pre-commit"
    assert (worktree / ".git").is_file()
    assert expected.resolve() == (repo / ".git" / "hooks" / "pre-commit").resolve()
    assert result.hook_path.resolve() == expected.resolve()
    assert result.hook_path.read_text(encoding="utf-8") == install_git_hooks.HOOK_TEMPLATE
