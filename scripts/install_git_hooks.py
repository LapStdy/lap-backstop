"""安装提交前钩子：pre-commit 跑 scripts/gate.py，未全绿拒绝提交。

只认本脚本所在仓库根：目标根要有 pyproject.toml，且解析后与本脚本所在仓库根
一致，避免临时目录或 cwd 落在别的仓库时把门禁钩子装错地方。钩子装进 git 公共
目录（多 worktree 共用一份）；已有内容不同的旧钩子先备份为
pre-commit.<时刻>.bak 再覆盖，内容一致则只确保可执行位，可重复执行。
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

HOOK_NAME = "pre-commit"
USAGE = """用法：python scripts/install_git_hooks.py [--root <仓库根> | --root=<仓库根>]

把 pre-commit 钩子装进目标仓库的 hooks 目录；目标根必须是本脚本所在仓库
（含 pyproject.toml）；已有内容不同的旧钩子先备份为 .bak。"""
HOOK_TEMPLATE = """#!/bin/sh
# lap-backstop 提交前门禁：完整 gate 全绿才允许提交；由 scripts/install_git_hooks.py 安装。
cd "$(git rev-parse --show-toplevel)" || exit 1
python scripts/gate.py || {
    echo "提交被拒：python scripts/gate.py 未全绿，先整改再提交。" >&2
    exit 1
}
"""

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True, slots=True)
class HookInstall:
    """一次安装的结果；backup_path 是被替换旧钩子的备份，内容一致时为 None。"""

    hook_path: Path
    backup_path: Path | None


def install_pre_commit_hook(repo_root: Path) -> HookInstall:
    """把 pre-commit 钩子写进 repo_root 的 git 公共 hooks 目录。

    Raises:
        OSError: 目录创建、读取旧钩子或写入失败。
    """
    hooks_dir = _hooks_dir(repo_root)
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / HOOK_NAME
    template = HOOK_TEMPLATE.encode("utf-8")
    backup_path: Path | None = None
    if hook_path.is_file() and hook_path.read_bytes() != template:
        backup_path = _reserve_backup_path(hooks_dir)
        backup_path.write_bytes(hook_path.read_bytes())
    hook_path.write_text(HOOK_TEMPLATE, encoding="utf-8", newline="\n")
    hook_path.chmod(0o755)
    return HookInstall(hook_path=hook_path, backup_path=backup_path)


def _reserve_backup_path(hooks_dir: Path) -> Path:
    """备份名带时刻，同一秒内重复覆盖也不互相顶掉。"""
    moment = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_path = hooks_dir / f"{HOOK_NAME}.{moment}.bak"
    counter = 1
    while backup_path.exists():
        backup_path = hooks_dir / f"{HOOK_NAME}.{moment}.{counter}.bak"
        counter += 1
    return backup_path


def _hooks_dir(repo_root: Path) -> Path:
    """返回 repo_root 的 git 公共 hooks 目录。

    git 顶层与 repo_root 不一致或 git 不可用时，退回 repo_root/.git/hooks，
    不向上找别的仓库，免得把钩子装进外层仓。
    """
    fallback = repo_root / ".git" / "hooks"
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--show-toplevel", "--git-common-dir"],
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except OSError:
        return fallback
    lines = completed.stdout.splitlines()
    if completed.returncode != 0 or len(lines) < 2:
        return fallback
    if Path(lines[0].strip()).resolve() != repo_root.resolve():
        return fallback
    common_dir = Path(lines[1].strip())
    if not common_dir.is_absolute():
        common_dir = repo_root / common_dir
    return common_dir / "hooks"


def resolve_repo_root(candidate: Path) -> Path | None:
    """校验 candidate 是本仓库根且有 pyproject.toml；不满足时打印理由并返回 None。"""
    root = candidate.expanduser().resolve()
    problems: list[str] = []
    if not (root / "pyproject.toml").is_file():
        problems.append(f"{root} 下没有 pyproject.toml")
    if root != ROOT:
        problems.append(f"{root} 不是本脚本所在仓库根 {ROOT}")
    if not problems:
        return root
    for problem in problems:
        print(f"拒绝安装：{problem}", file=sys.stderr)
    return None


def parse_root_argument(arguments: list[str]) -> Path | None:
    """解析 ``--root`` 的两种写法；不认识的参数直接报错，避免静默装到默认仓库根。

    Raises:
        ValueError: 出现未知参数、多余位置参数或 --root 缺值。
    """
    root: Path | None = None
    index = 0
    while index < len(arguments):
        argument = arguments[index]
        if argument == "--root":
            if index + 1 >= len(arguments) or not arguments[index + 1]:
                raise ValueError("--root 需要一个仓库根路径")
            root = Path(arguments[index + 1])
            index += 2
            continue
        if argument.startswith("--root="):
            value = argument[len("--root=") :]
            if not value:
                raise ValueError("--root 需要一个仓库根路径")
            root = Path(value)
            index += 1
            continue
        raise ValueError(f"不认识的参数 {argument}")
    return root


def main(argv: list[str] | None = None) -> int:
    """安装到本仓库，或显式 --root 指定的本仓库根；``--help`` 只打印用法。"""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if any(flag in arguments for flag in ("-h", "--help")):
        print(USAGE)
        return 0
    try:
        candidate = parse_root_argument(arguments)
    except ValueError as error:
        print(f"拒绝安装：{error}", file=sys.stderr)
        return 2
    root = ROOT
    if candidate is not None:
        resolved = resolve_repo_root(candidate)
        if resolved is None:
            return 2
        root = resolved
    result = install_pre_commit_hook(root)
    print(f"已安装 {result.hook_path}")
    if result.backup_path is not None:
        print(f"旧钩子备份于 {result.backup_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
