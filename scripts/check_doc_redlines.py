"""文档红线 ratchet：三个文档检查器的红线数只许降不许升。

P0 记录基线时 43 篇文档尚未重写，三个检查器必然有红；直接把它们的退出码当门禁
会让门禁先红。本检查器改为比较「当前红线数」与 ``docs/evidence/redlines.toml``
的记录值：上涨即失败，下降则提示下调记录值。这样重写期间每改好一篇就把基线往 0
推一格，口径回潮会立刻被门禁拦住。

用法::

    python scripts/check_doc_redlines.py

退出码：0 全部不超过基线；1 有检查器上涨；2 基线文件缺失或读不出来。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
BASELINE = ROOT / "docs" / "evidence" / "redlines.toml"
CHECKS = (
    ("nature", "check_doc_nature.py"),
    ("single_source", "check_single_source.py"),
    ("bare_numbers", "check_bare_numbers.py"),
)
SUMMARY = re.compile(r"红线 (\d+) 条")
TIMEOUT_SECONDS = 300

_reconfigure = getattr(sys.stdout, "reconfigure", None)
if _reconfigure is not None:
    _reconfigure(encoding="utf-8", errors="replace")


def environment() -> dict[str, str]:
    """子进程统一 UTF-8，避免中文路径与中文输出在 GBK 控制台里报错。"""
    return {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def current_count(script: str) -> int:
    """跑一个检查器并取它打印的红线总数；取不到就说明输出格式被改坏，按失败处理。"""
    completed = subprocess.run(
        [sys.executable, str(SCRIPTS / script)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        check=False,
    )
    match = SUMMARY.search(completed.stdout)
    if match is None:
        raise ValueError(f"{script} 的输出里找不到「红线 N 条」")
    return int(match.group(1))


def load_baseline() -> dict[str, int]:
    """读记录值；缺条目或类型不对都算基线文件坏了，不能当成 0 放行。"""
    data = tomllib.loads(BASELINE.read_text(encoding="utf-8"))
    baseline: dict[str, int] = {}
    for name, _script in CHECKS:
        value = data.get(name)
        if not isinstance(value, int):
            raise ValueError(f"{BASELINE.name} 缺少整数条目 {name}")
        baseline[name] = value
    return baseline


def main(argv: list[str] | None = None) -> int:
    """入口：逐项比较当前红线数与记录值，给出退出码。"""
    del argv
    try:
        baseline = load_baseline()
    except (OSError, ValueError, tomllib.TOMLDecodeError) as error:
        print(f"文档红线基线读取失败：{error}")
        return 2
    rows: list[str] = []
    regressions: list[str] = []
    for name, script in CHECKS:
        try:
            current = current_count(script)
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            print(f"文档红线检查器运行失败：{error}")
            return 2
        recorded = baseline[name]
        rows.append(f"{name} {current}/{recorded}")
        if current > recorded:
            regressions.append(f"[doc-ratchet] {name} 红线 {current} 条 > 基线 {recorded} 条")
        elif current < recorded:
            print(f"可下调基线：{name} {recorded} → {current}（改 docs/evidence/redlines.toml）")
    print("文档红线 ratchet：" + "、".join(rows))
    for line in regressions:
        print(line)
    return 1 if regressions else 0


if __name__ == "__main__":
    raise SystemExit(main())
