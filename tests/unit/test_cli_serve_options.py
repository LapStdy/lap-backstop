"""CLI serve 的装配口径：生产路径只按开关映射，不覆盖互斥量名。

测试子进程入口换测试互斥量名是一种测试侧能力；生产 CLI 必须继续走装配函数的
默认值（docs/07-行为-宿主与运维.md 单实例一节）。这个用例守住两条路径的边界。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core import __main__ as core_main
from core.hostops import serve as serve_module
from core.hostops.serve_options import ServeOptions


def test_serve_command_uses_shared_assembly_with_production_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, object]] = []

    def fake_build(data_root: Path, **kwargs: object) -> ServeOptions:
        calls.append({"data_root": data_root, **kwargs})
        return ServeOptions()

    monkeypatch.setattr(serve_module, "build_serve_options", fake_build)
    monkeypatch.setattr(serve_module, "run_serve", lambda _root, _options: 0)

    assert core_main.main(["serve", "--data-root", str(tmp_path)]) == 0
    assert (
        core_main.main(
            ["serve", "--data-root", str(tmp_path), "--no-register-tasks", "--no-timesync"]
        )
        == 0
    )

    # 精确相等同时守住「CLI 不得传 mutex_name」：生产装配只认默认的生产名。
    assert calls[0] == {"data_root": tmp_path, "register_tasks": True, "run_timesync": True}
    assert calls[1] == {"data_root": tmp_path, "register_tasks": False, "run_timesync": False}
