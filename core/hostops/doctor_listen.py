"""doctor 第 15 项：库内监听配置的取值核对（docs/07-行为-宿主与运维.md Tailscale 一节）。

判定与保存期、启动期同源（core.listen_policy）；库读不出只 WARN 不抛异常——
doctor 是只读报告工具，核对失败不给人错误信号比误报更糟，但不给启动路径添新面。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from core.hostops.doctor import DATABASE_FILENAME, CheckResult, DoctorDeps, Level
from core.listen_policy import (
    API_HOST_KEY,
    API_PORT_KEY,
    REMOTE_ENABLED_KEY,
    settings_problem,
)

CHECK_NUMBER = 15
CHECK_NAME = "API 监听配置"
# 越界值的恢复动作（docs/07-行为-宿主与运维.md 单实例）：改回 127.0.0.1 或删除该键后重启内核。
FIX_HINT = "改正或删除该键后重启内核"


def check_api_listen_config(deps: DoctorDeps) -> CheckResult:
    """第 15 项：库内监听三键取值越界 FAIL，合法或缺省 PASS，库读不出 WARN。"""
    try:
        values = _read_listen_settings(deps.data_root / DATABASE_FILENAME)
    except (sqlite3.Error, ValueError, OSError) as error:
        return CheckResult(CHECK_NUMBER, CHECK_NAME, Level.WARN, f"读不到监听配置：{error}")
    problem = settings_problem(values)
    if problem is None:
        return CheckResult(CHECK_NUMBER, CHECK_NAME, Level.PASS, "监听配置在允许集合内")
    return CheckResult(CHECK_NUMBER, CHECK_NAME, Level.FAIL, f"{problem}；{FIX_HINT}")


def _read_listen_settings(database: Path) -> dict[str, object]:
    """只读打开库取监听三键的落库 JSON 值；键缺席时不出现，缺省按合法处理。

    Raises:
        sqlite3.Error: 库打不开或查询失败。
        ValueError: 键值不是合法 JSON，或库文件不是数据库。
    """
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    try:
        rows = connection.execute(
            "SELECT key, value FROM settings WHERE key IN (?, ?, ?)",
            (API_HOST_KEY, API_PORT_KEY, REMOTE_ENABLED_KEY),
        ).fetchall()
    finally:
        connection.close()
    values: dict[str, object] = {}
    for key, raw in rows:
        values[str(key)] = json.loads(str(raw))
    return values


__all__ = ["CHECK_NAME", "CHECK_NUMBER", "check_api_listen_config"]
