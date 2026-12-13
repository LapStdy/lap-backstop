"""事件写点与写点对账用例：扫描器认得哪些写点，检查器拿它怎么判红。

扫描器把 ``core/``、``storage/`` 里的 ``append_global``／``append_run`` 写点按 ``EventType``
成员归并成载荷键集，契约规格对账拿它当事件键集的真源。前半用临时源码树锁住四种形状：
字面量 dict、``**`` 展开的同模块 helper、经函数参数传入的载荷（回查调用点），以及追不动的
变量载荷与三元事件名——追不动的必须进未解析清单并带 ``路径:行`` 与原因，静默丢会让检查器
把真写出的键判成「多属性」。后半是检查器侧的写点对账：schema 多键、写点多键、载荷类型
声明了却没人写、只进 SSE 帧的心跳，以及仓内真件两两一致。

检查器自己的形状与路由用例在 ``test_check_contract_spec.py``；那边已顶到模块 500 行的规模
上限，写点对账的用例与假源码树放在这里，共用同一份假件构造。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from scripts import check_contract_spec, event_spec_scan
from scripts.event_spec_scan import scan

_REPO_ROOT = Path(event_spec_scan.__file__).resolve().parent.parent
_EVENTS_DIR = _REPO_ROOT / "contracts" / "spec" / "events"

_HELPER_AND_PARAM_SOURCE = """from contracts import EventType


def _versions() -> dict[str, str]:
    return {"target_version": "2.0", "previous_version": "1.0"}


def record(log, detail: str) -> None:
    log.append_global(
        EventType.HOST_EVENT,
        {"event": "host.upgraded", "detail": detail, "ok": True, **_versions()},
        at=None,
    )


def through(log, payload: dict[str, object]) -> None:
    log.append_global(EventType.CORE_EVENT, {"event": "core.x", **payload}, at=None)


def caller(log) -> None:
    through(log, {"detail": "d", "payload": {}})
"""

_UNRESOLVED_SOURCE = """from contracts import EventType


def _unknown():
    return build()


def emit(log, run_id, payload, event) -> None:
    log.append_run(run_id, event, dict(payload), at=None)
    log.append_run(run_id, EventType.RUN_SIGNAL, _unknown(), at=None)
"""

# 假写点：载荷带齐真件写出的键，另加一个 schema 里没有的 ghost，用于写点侧多键判红。
_WRITE_WITH_EXTRA_KEY = """from contracts import EventType


def record(log, detail: str) -> None:
    log.append_global(
        EventType.HOST_EVENT,
        {
            "event": "host.upgraded",
            "detail": detail,
            "jump_seconds": 1.5,
            "ok": True,
            "previous_version": "1.0",
            "target_version": "2.0",
            "ghost": True,
        },
        at=None,
    )
"""

# 假写点：漏掉载荷类型声明过的 detail，用于「两侧缺键」判红。
_WRITE_WITHOUT_DECLARED_KEY = """from contracts import EventType


def record(log) -> None:
    log.append_global(
        EventType.HOST_EVENT,
        {
            "event": "host.upgraded",
            "jump_seconds": 1.5,
            "ok": True,
            "previous_version": "1.0",
            "target_version": "2.0",
        },
        at=None,
    )
"""


def _source_tree(tmp_path: Path, files: dict[str, str]) -> Path:
    """把假源码写进临时目录，返回扫描根；根下按文件相对路径落盘。"""
    root = tmp_path / "core"
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _event_dir(tmp_path: Path) -> Path:
    """仓内事件 schema 目录的整份副本：每个用例从它出发造差异。"""
    target = tmp_path / "events"
    shutil.copytree(_EVENTS_DIR, target)
    return target


def _edit_schema(directory: Path, event: str, mutate: Any) -> None:
    """改一份假件 schema：读出文档、套用 ``mutate``、原样写回。"""
    path = directory / f"{event}.schema.json"
    document: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    mutate(document)
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", "utf-8")


def _run_events(capsys: pytest.CaptureFixture[str], directory: Path) -> tuple[int, str]:
    """跑检查器的事件侧对账，返回退出码与标准输出。"""
    code = check_contract_spec.main(["--events", str(directory)])
    return code, capsys.readouterr().out


def test_scan_collects_literal_write_sites(tmp_path: Path) -> None:
    """字面量、``**`` helper 与参数载荷三种写点都扫出正确键集，且没有未解析项。"""
    root = _source_tree(tmp_path, {"sample.py": _HELPER_AND_PARAM_SOURCE})

    result = scan([root])

    assert result.keys["HOST_EVENT"] == frozenset(
        {"event", "detail", "ok", "target_version", "previous_version"}
    )
    assert result.keys["CORE_EVENT"] == frozenset({"event", "detail", "payload"})
    assert result.unresolved == ()
    assert result.sites == 2


def test_unresolved_sites_are_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """变量载荷与三元事件名两类写点进未解析清单：带 ``路径:行`` 与原因，并逐条打印。"""
    root = _source_tree(tmp_path, {"sample.py": _UNRESOLVED_SOURCE})

    result = scan([root])

    assert result.keys == {}
    assert [(site.line, site.reason) for site in result.unresolved] == [
        (9, "事件类型不是写死的 EventType 成员"),
        (10, "载荷键集追不出（变量、跨函数传递或非字面量返回）"),
    ]
    assert all(site.where().startswith("core/sample.py:") for site in result.unresolved)

    assert event_spec_scan.main(["--root", str(root)]) == 0
    printed = capsys.readouterr().out
    assert "未解析写点：core/sample.py:9 —— 事件类型不是写死的 EventType 成员" in printed
    assert "未解析写点：core/sample.py:10 —— 载荷键集追不出" in printed


def test_repo_scan_matches_runtime_write_keys() -> None:
    """仓内真件：两个顶层事件类型的键集是写点并集，心跳只进帧、没有任何写点。"""
    result = scan([_REPO_ROOT / "core", _REPO_ROOT / "storage"])

    assert result.keys["HOST_EVENT"] == frozenset(
        {"event", "detail", "jump_seconds", "ok", "previous_version", "target_version"}
    )
    assert result.keys["CORE_EVENT"] == frozenset({"event", "detail", "payload"})
    assert "heartbeat" in result.frames
    assert "HEARTBEAT" not in result.keys
    assert result.sites > len(result.unresolved)


def test_events_reject_schema_key_missing_from_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """schema 多出写点没有的键：退出 1，并点名事件与键。"""
    directory = _event_dir(tmp_path)
    _edit_schema(
        directory,
        "host.event",
        lambda doc: doc["properties"].update({"shadow": {"type": "string"}}),
    )

    code, printed = _run_events(capsys, directory)

    assert code == 1
    assert "多属性：host.event —— shadow" in printed


def test_events_reject_write_key_missing_from_schema(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """写点多出 schema 没有的键：退出 1，并点名事件与键。"""
    source = tmp_path / "src"
    source.mkdir()
    (source / "sample.py").write_text(_WRITE_WITH_EXTRA_KEY, encoding="utf-8")

    code = check_contract_spec.main(
        ["--events", str(_event_dir(tmp_path)), "--source", str(source)]
    )
    printed = capsys.readouterr().out

    assert code == 1
    assert "缺属性：host.event —— ghost" in printed


def test_events_reject_key_declared_but_never_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """载荷类型声明过、schema 与写点都没有的键：退出 1，按「两侧缺键」点名。"""
    source = tmp_path / "src"
    source.mkdir()
    (source / "sample.py").write_text(_WRITE_WITHOUT_DECLARED_KEY, encoding="utf-8")

    code = check_contract_spec.main(
        ["--events", str(_event_dir(tmp_path)), "--source", str(source)]
    )
    printed = capsys.readouterr().out

    assert code == 1
    assert "两侧缺键：host.event —— detail" in printed


def test_frame_only_events_are_classified(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """心跳只进 SSE 帧、不落库：归入帧面，键集与载荷注解比，不参与写点比对。"""
    result = scan([_REPO_ROOT / "core", _REPO_ROOT / "storage"])
    directory = _event_dir(tmp_path)
    _edit_schema(
        directory,
        "heartbeat",
        lambda doc: doc["properties"].update({"extra": {"type": "string"}}),
    )

    code, printed = _run_events(capsys, directory)

    assert result.categories(check_contract_spec.MEMBER_OF)["heartbeat"] == event_spec_scan.FRAME
    assert "heartbeat" in result.frames
    assert "HEARTBEAT" not in result.keys
    assert code == 1
    assert "多属性：heartbeat —— extra" in printed
    assert "缺属性：heartbeat" not in printed


def test_real_event_schemas_match_write_sites(capsys: pytest.CaptureFixture[str]) -> None:
    """仓库真 schema 与真写点一致：退出 0，无缺属性与多属性，分类与未解析账都打印。"""
    result = scan([_REPO_ROOT / "core", _REPO_ROOT / "storage"])

    assert check_contract_spec.main([]) == 0
    printed = capsys.readouterr().out
    assert "缺属性：" not in printed
    assert "多属性：" not in printed
    assert "写点分类：" in printed
    assert f"未解析 {len(result.unresolved)} 处" in printed
