"""测试侧 serve 子进程入口：与 CLI 共用装配，只把单实例互斥量名换成测试名。

serve 的互斥量是机器级资源：测试子进程若取生产名，本机常驻核心在跑时会被判成
第二实例（退出码 3），整包 pytest 随之假红。本入口复用 build_serve_options，
生产 CLI 的启动参数与单实例契约不变（docs/07-行为-宿主与运维.md 单实例一节）。

调用方式：python -m tests.integration.serve_child --data-root <path> --mutex-name <name>
"""

from __future__ import annotations

import argparse
from pathlib import Path

from core.hostops.serve import build_serve_options, run_serve


def main(argv: list[str] | None = None) -> int:
    """按测试参数装配并运行 serve，返回进程退出码。"""
    parser = argparse.ArgumentParser(prog="serve-child", description="测试侧 serve 入口")
    parser.add_argument("--data-root", required=True, help="数据根目录")
    parser.add_argument("--mutex-name", required=True, help="单实例互斥量名，测试名")
    arguments = parser.parse_args(argv)
    data_root = Path(arguments.data_root)
    # 计划任务注册与系统校时是宿主级副作用：测试子进程一律跳过，与 CLI 的测试开关同义。
    options = build_serve_options(
        data_root,
        mutex_name=arguments.mutex_name,
        register_tasks=False,
        run_timesync=False,
    )
    return run_serve(data_root, options)


if __name__ == "__main__":
    raise SystemExit(main())
