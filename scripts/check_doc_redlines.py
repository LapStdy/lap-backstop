#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文档红线 ratchet：三个文档检查器的红线数只许降不许升。

文档尚在分批重写时，三个检查器必然有红；直接把它们的退出码当门禁会让门禁先红。
本检查器比较「当前红线数」与基线文件的记录值：上涨即失败，下降则提示下调记录值。
重写期间每改好一篇就把基线往 0 推一格，口径回潮会立刻被门禁拦住。

三个被比较的检查器默认与本脚本同目录，可用 ``--checkers-dir`` 指向别处。

用法：
    python tools/check_doc_redlines.py [--redlines docs/evidence/redlines.toml]
        [--checkers-dir 目录] [--docs-dir 目录] [--facts 白名单.toml] [--selftest]

退出码：
    0  全部不超过基线
    1  有检查器上涨
    2  基线或检查器不可用
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

DEFAULT_REDLINES = "docs/evidence/redlines.toml"
SINGLE_SOURCE = "check_single_source.py"
DEFAULT_CHECKS = (
    ("nature", "check_doc_nature.py"),
    ("single_source", SINGLE_SOURCE),
    ("bare_numbers", "check_bare_numbers.py"),
)
SUMMARY = re.compile(r"红线 (\d+) 条")
TIMEOUT_SECONDS = 300

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def environment() -> dict[str, str]:
    """子进程统一 UTF-8，避免中文路径与中文输出在 GBK 控制台里报错。"""
    return {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def child_argv(script: Path, docs_dir: Path | None, facts: Path | None) -> list[str]:
    """拼子进程命令行：文档目录全体生效，真源白名单只对单一真源检查器有意义。"""
    argv = [sys.executable, str(script)]
    if docs_dir is not None:
        argv.extend(["--docs-dir", str(docs_dir)])
    if facts is not None and script.name == SINGLE_SOURCE:
        argv.extend(["--facts", str(facts)])
    return argv


def current_count(argv: list[str], cwd: Path) -> int:
    """跑一个检查器并取它打印的红线总数；取不到就说明输出格式被改坏，按失败处理。"""
    completed = subprocess.run(
        argv,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        check=False,
        env=environment(),
    )
    match = SUMMARY.search(completed.stdout)
    if match is None:
        raise ValueError(f"{Path(argv[1]).name} 的输出里找不到「红线 N 条」")
    return int(match.group(1))


def load_baseline(path: Path) -> dict[str, int]:
    """读记录值；缺条目或类型不对都算基线文件坏了，不能当成 0 放行。"""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    baseline: dict[str, int] = {}
    for name, _script in DEFAULT_CHECKS:
        value = data.get(name)
        if not isinstance(value, int):
            raise ValueError(f"{path.name} 缺少整数条目 {name}")
        baseline[name] = value
    return baseline


def checkers_dir(raw: str | None) -> Path:
    """被比较的检查器位置：显式指定优先，缺省与本脚本同目录。"""
    return Path(raw).resolve() if raw else Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    """入口：逐项比较当前红线数与记录值，给出退出码。"""
    parser = argparse.ArgumentParser(description="文档红线数只许降不许升")
    parser.add_argument("--redlines", default=DEFAULT_REDLINES, help="基线 TOML，默认 docs/evidence/redlines.toml")
    parser.add_argument("--checkers-dir", help="三个检查器所在目录，默认本脚本所在目录")
    parser.add_argument("--docs-dir", help="传给检查器的文档目录，缺省由各检查器按 docs 取")
    parser.add_argument("--facts", help="传给单一真源检查器的白名单，缺省用检查器同目录那份")
    parser.add_argument("--selftest", action="store_true", help="内置样例自检")
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    try:
        baseline = load_baseline(Path(args.redlines))
    except (OSError, ValueError, tomllib.TOMLDecodeError) as error:
        print(f"文档红线基线读取失败：{error}")
        return 2
    docs = Path(args.docs_dir) if args.docs_dir else None
    facts = Path(args.facts) if args.facts else None
    rows: list[str] = []
    regressions: list[str] = []
    for name, script in DEFAULT_CHECKS:
        try:
            argv = child_argv(checkers_dir(args.checkers_dir) / script, docs, facts)
            current = current_count(argv, Path.cwd())
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            print(f"文档红线检查器运行失败：{error}")
            return 2
        recorded = baseline[name]
        rows.append(f"{name} {current}/{recorded}")
        if current > recorded:
            regressions.append(f"[doc-ratchet] {name} 红线 {current} 条 > 基线 {recorded} 条")
        elif current < recorded:
            print(f"可下调基线：{name} {recorded} → {current}（写入 {args.redlines}）")
    print("文档红线 ratchet：" + "、".join(rows))
    for line in regressions:
        print(line)
    return 1 if regressions else 0


FAKE_CHECKER = 'print("文档性质检查：1 篇，红线 {count} 条")\n'
SELFTEST_CASES = (
    ("对齐", (0, 0, 0), (0, 0, 0), 0, ""),
    ("上涨", (1, 0, 0), (0, 0, 0), 1, "[doc-ratchet]"),
    ("可下调", (0, 0, 0), (1, 0, 0), 0, "可下调基线"),
)


def write_checkers(directory: Path, counts: tuple[int, int, int]) -> None:
    """造三个同名的假检查器，各自打印固定红线数。"""
    for (_name, script), count in zip(DEFAULT_CHECKS, counts):
        (directory / script).write_text(FAKE_CHECKER.format(count=count), encoding="utf-8")


def write_baseline(path: Path, counts: tuple[int, int, int]) -> None:
    """写一份与假检查器对应的基线 TOML。"""
    rows = [f"{name} = {count}" for (name, _script), count in zip(DEFAULT_CHECKS, counts)]
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


def run_quiet(argv: list[str]) -> tuple[int, str]:
    """跑一次主流程并捕获输出，供自检断言退出码与提示标记。"""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = main(argv)
    return code, buffer.getvalue()


def selftest() -> int:
    """用假检查器与三份基线核对：对齐放行、上涨拦截、下降提示。"""
    ok = True
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        for label, current, recorded, expect_code, expect_marker in SELFTEST_CASES:
            checkers = root / label / "checkers"
            checkers.mkdir(parents=True)
            write_checkers(checkers, current)
            baseline = root / label / "redlines.toml"
            write_baseline(baseline, recorded)
            code, output = run_quiet(
                ["--redlines", str(baseline), "--checkers-dir", str(checkers)]
            )
            passed = code == expect_code and expect_marker in output
            ok = ok and passed
            print(f"自检 {'PASS' if passed else 'FAIL'}  {label}  退出码={code} 期望={expect_code}")
    print("自检结果：" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
