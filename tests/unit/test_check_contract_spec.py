"""契约规格检查器用例：真件通过、路由侧与事件侧的差异逐条判红。

检查器把 `contracts/spec/openapi.yaml` 与 `core/api/app.py` 的 `ROUTES` 逐条比对，
并把 `contracts/spec/events/` 的事件 JSON-Schema 与事件写点对账；门禁的「契约规格对账」轴
跑同一条命令。路由侧覆盖：仓内真件退出 0；删一条路由、加一条不存在路由、改错方法、改错
路径参数名、复制 operationId 五类假件各自退出 1 并打印对得上的差异行；同形态不同参数名的
假项无论排在真项之前还是之后都判红；同一路径重复出现报「重复条目」；`paths` 为空按全缺判
1；规格缺失退出 2。事件侧覆盖：仓内 33 份 schema 的属性键集等于该事件写点键集并集或载荷
注解；缺 schema、多 schema、缺属性、多属性、形状不符五类假件各自退出 1 并点名事件名；
事件名解析不到载荷类型退出 2。禁项与边界覆盖：`required` 写在顶层、`allOf` 之下、`if` 之下、
属性之下四种形态各自退出 1 并点名位置；属性值为 `null`、子目录里藏 schema、`events/` 下的
符号链接三类假件退出 1 并点名事件或相对路径；名为 `*.schema.json` 的目录不算 schema，既不
误报也不退出 2；`$schema`、`title`、`type` 三条形状检查各有一条用例，删掉对应检查即红。
假件一律从真件复制后写进 ``tmp_path``，真件不被触碰；比对逻辑用真检查器跑，不替身掉。
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from contracts import events as real_events

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "check_contract_spec.py"
_SPEC_PATH = _REPO_ROOT / "contracts" / "spec" / "openapi.yaml"
_EVENTS_DIR = _REPO_ROOT / "contracts" / "spec" / "events"
_REAL_EVIDENCE = "/api/v1/runs/{id}/evidence/{name}"
_FAKE_EVIDENCE = "/api/v1/runs/{runId}/evidence/{name}"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("check_contract_spec_under_test", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # importlib 加载的模块先注册进 sys.modules，避免机制按名回查时找不到。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


check_contract_spec = _load()


def _document() -> dict[str, Any]:
    """真件规格的独立副本：每个用例从它出发造差异，互不影响。"""
    document: dict[str, Any] = json.loads(_SPEC_PATH.read_text(encoding="utf-8"))
    return document


def _operation(operation_id: str) -> dict[str, Any]:
    """假件用的合法 operation：唯一 operationId、summary 与 2xx 应答齐备。"""
    return {
        "operationId": operation_id,
        "summary": "假件操作。",
        "responses": {"200": {"description": "假件应答。"}},
    }


def _evidence_operation(operation_id: str) -> dict[str, Any]:
    """同形态假项：operationId 唯一、路径参数声明自洽，只有参数名与真项不同。"""
    return {
        "operationId": operation_id,
        "summary": "假件操作。",
        "parameters": [
            {"in": "path", "name": "runId", "required": True, "schema": {"type": "string"}},
            {"in": "path", "name": "name", "required": True, "schema": {"type": "string"}},
        ],
        "responses": {"200": {"description": "假件应答。"}},
    }


def _run(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    document: dict[str, Any],
) -> tuple[int, str]:
    """把假件写到临时文件后跑检查器，返回退出码与标准输出。"""
    spec_path = tmp_path / "openapi.yaml"
    spec_path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", "utf-8")
    code = check_contract_spec.main(["--spec", str(spec_path)])
    return code, capsys.readouterr().out


def _event_dir(tmp_path: Path) -> Path:
    """仓内事件 schema 目录的整份副本：每个用例从它出发造差异。"""
    target = tmp_path / "events"
    shutil.copytree(_EVENTS_DIR, target)
    return target


def _run_events(capsys: pytest.CaptureFixture[str], directory: Path) -> tuple[int, str]:
    """跑检查器的事件侧对账，返回退出码与标准输出。"""
    code = check_contract_spec.main(["--events", str(directory)])
    return code, capsys.readouterr().out


def _edit_schema(directory: Path, event: str, mutate: Any) -> None:
    """改一份假件 schema：读出文档、套用 ``mutate``、原样写回。"""
    path = directory / f"{event}.schema.json"
    document: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    mutate(document)
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", "utf-8")


def test_repo_spec_passes(capsys: pytest.CaptureFixture[str]) -> None:
    """仓内规格与 ROUTES 一致：退出 0，并报出操作条数。"""
    assert check_contract_spec.main([]) == 0
    printed = capsys.readouterr().out
    assert "契约规格对账：PASS" in printed
    assert "操作 36 条" in printed


def test_missing_route_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """删掉一条路由：退出 1，并点名缺的「方法 路径」。"""
    document = _document()
    document["paths"].pop("/api/v1/health")

    code, printed = _run(capsys, tmp_path, document)

    assert code == 1
    assert "缺条目：GET /api/v1/health" in printed


def test_extra_route_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """加一条 ROUTES 里没有的路由：退出 1，并点名多的「方法 路径」。"""
    document = _document()
    document["paths"]["/api/v1/shadow"] = {"get": _operation("getShadow")}

    code, printed = _run(capsys, tmp_path, document)

    assert code == 1
    assert "多条目：GET /api/v1/shadow" in printed


def test_method_mismatch_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """把 GET 改成 POST：退出 1，差异行同时给出两侧的方法与路径。"""
    document = _document()
    health = document["paths"]["/api/v1/health"]
    health["post"] = health.pop("get")

    code, printed = _run(capsys, tmp_path, document)

    assert code == 1
    assert "方法不符：/api/v1/health" in printed
    assert "POST /api/v1/health" in printed
    assert "GET /api/v1/health" in printed


def test_path_param_mismatch_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """路径参数名改错：退出 1，差异行给出规格与 ROUTES 各自的参数名。"""
    document = _document()
    paths = document["paths"]
    operation = paths.pop("/api/v1/runs/{id}")
    operation["get"]["parameters"][0]["name"] = "runId"
    paths["/api/v1/runs/{runId}"] = operation

    code, printed = _run(capsys, tmp_path, document)

    assert code == 1
    assert "路径参数名不符：GET /api/v1/runs/{id}" in printed
    assert "{runId}" in printed
    assert "{id}" in printed


def test_duplicate_operation_id_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """复制一个 operationId：退出 1，并列出同名的两处操作。"""
    document = _document()
    paths = document["paths"]
    paths["/api/v1/status"]["get"]["operationId"] = paths["/api/v1/health"]["get"]["operationId"]

    code, printed = _run(capsys, tmp_path, document)

    assert code == 1
    assert "operationId 重复：getHealth" in printed
    assert "GET /api/v1/health" in printed
    assert "GET /api/v1/status" in printed


def test_spec_matches_routes_and_params() -> None:
    """规格操作集与 ROUTES 集逐条相等，路径参数名逐条相等。"""
    routes = check_contract_spec.route_entries()
    spec = check_contract_spec.spec_entries(_document())

    assert {(entry.method, entry.path) for entry in spec} == {
        (entry.method, entry.path) for entry in routes
    }
    assert {entry.path: entry.params for entry in spec} == {
        entry.path: entry.params for entry in routes
    }


def test_missing_spec_exits_two(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """规格文件不存在：退出 2，与「有差异」的 1 分开。"""
    code = check_contract_spec.main(["--spec", str(tmp_path / "absent.yaml")])

    assert code == 2
    assert "规格不成立" in capsys.readouterr().err


@pytest.mark.parametrize("fake_first", [True, False], ids=["假项在前", "假项在后"])
def test_shape_collision_detected_in_both_orders(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    fake_first: bool,
) -> None:
    """同形态不同参数名的假项与真项并存：假项在前、在后都判红，不被合并吞掉。"""
    document = _document()
    paths = document["paths"]
    real = paths.pop(_REAL_EVIDENCE)
    fake = {"get": _evidence_operation("getEvidenceFileFake")}
    if fake_first:
        paths[_FAKE_EVIDENCE] = fake
        paths[_REAL_EVIDENCE] = real
    else:
        paths[_REAL_EVIDENCE] = real
        paths[_FAKE_EVIDENCE] = fake

    code, printed = _run(capsys, tmp_path, document)

    assert code == 1
    assert f"路径参数名不符：GET {_REAL_EVIDENCE}" in printed


def test_duplicate_entry_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """同一精确路径在同一层写两次：退出 1，并报「重复条目」。"""
    text = _SPEC_PATH.read_text(encoding="utf-8")
    repeated = (
        '"/api/v1/health": {"get": {"operationId": "getHealthAgain", '
        '"summary": "假件操作。", "responses": {"200": {"description": "假件应答。"}}}}, '
    )
    spec_path = tmp_path / "openapi.yaml"
    # 假件插在 paths 首位、真件仍在原处：JSON 允许重复键，解析时后写者胜出。
    spec_path.write_text(text.replace('"paths": {', '"paths": { ' + repeated, 1), "utf-8")

    code = check_contract_spec.main(["--spec", str(spec_path)])
    printed = capsys.readouterr().out

    assert code == 1
    assert "重复条目：/api/v1/health" in printed


def test_empty_paths_reports_missing_routes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """paths 是空对象：这是合法规格，退出 1 并把 ROUTES 逐条报成缺条目。"""
    document = _document()
    document["paths"] = {}

    code, printed = _run(capsys, tmp_path, document)

    assert code == 1
    assert "缺条目：GET /api/v1/health" in printed
    assert "差异 36 处" in printed


def test_repo_event_schemas_match(capsys: pytest.CaptureFixture[str]) -> None:
    """仓内 33 份 schema：事件集与枚举相等，属性集与写点键集（无写点事件改用载荷注解）相等。"""
    schemas = check_contract_spec.load_events(_EVENTS_DIR)
    names = {event.value for event in check_contract_spec.EVENTS.EventType}
    scan = check_contract_spec.scan(check_contract_spec.SOURCES)
    assert check_contract_spec.main([]) == 0
    assert "事件 schema 33 份" in capsys.readouterr().out
    assert len(schemas) == 33 and set(schemas) == names
    for event in sorted(names):
        written = scan.keys.get(check_contract_spec.MEMBER_OF[event])
        expect = written if written is not None else check_contract_spec.payload_keys(event)
        assert set(schemas[event]["properties"]) == set(expect)


def test_missing_event_schema_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """删掉一份 schema：退出 1，并点名缺的事件名。"""
    directory = _event_dir(tmp_path)
    (directory / "run.created.schema.json").unlink()

    code, printed = _run_events(capsys, directory)

    assert code == 1
    assert "缺事件：run.created" in printed


def test_extra_event_schema_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """多一份枚举里没有的事件 schema：退出 1，并点名多的事件名。"""
    directory = _event_dir(tmp_path)
    shutil.copy(directory / "heartbeat.schema.json", directory / "ghost.event.schema.json")

    code, printed = _run_events(capsys, directory)

    assert code == 1
    assert "多事件：ghost.event" in printed


def test_event_property_missing_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """删一个属性：退出 1，并点名事件与属性。"""
    directory = _event_dir(tmp_path)
    _edit_schema(directory, "run.created", lambda doc: doc["properties"].pop("template_id"))

    code, printed = _run_events(capsys, directory)

    assert code == 1
    assert "缺属性：run.created —— template_id" in printed


def test_event_property_extra_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """加一个载荷类型里没有的属性：退出 1，并点名事件与属性。"""
    directory = _event_dir(tmp_path)
    _edit_schema(
        directory,
        "run.created",
        lambda doc: doc["properties"].update({"shadow": {"type": "string"}}),
    )

    code, printed = _run_events(capsys, directory)

    assert code == 1
    assert "多属性：run.created —— shadow" in printed


def test_event_schema_shape_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """去掉 additionalProperties: false：退出 1，并点名事件与形状项。"""
    directory = _event_dir(tmp_path)
    _edit_schema(directory, "run.created", lambda doc: doc.pop("additionalProperties"))

    code, printed = _run_events(capsys, directory)

    assert code == 1
    assert "形状不符：run.created —— additionalProperties" in printed


def test_events_reject_required_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """给 schema 加 required：退出 1，并点名事件与 required 禁项。"""
    directory = _event_dir(tmp_path)
    _edit_schema(directory, "run.created", lambda doc: doc.update({"required": ["run_id"]}))

    code, printed = _run_events(capsys, directory)

    assert code == 1
    assert "形状不符：run.created —— 不得写 required" in printed


@pytest.mark.parametrize(
    ("mutate", "where"),
    [
        (lambda doc: doc.update({"allOf": [{"required": ["run_id"]}]}), "$.allOf[0].required"),
        (lambda doc: doc.update({"if": {"required": ["run_id"]}}), "$.if.required"),
        (
            lambda doc: doc["properties"].update({"run_id": {"required": ["run_id"]}}),
            "$.properties.run_id.required",
        ),
    ],
    ids=["allOf 之下", "if 之下", "属性之下"],
)
def test_events_reject_required_at_any_depth(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mutate: Any,
    where: str,
) -> None:
    """required 藏在 allOf、if 或属性值对象里：退出 1，并点名所在位置。"""
    directory = _event_dir(tmp_path)
    _edit_schema(directory, "run.created", mutate)

    code, printed = _run_events(capsys, directory)

    assert code == 1
    assert "形状不符：run.created —— 不得写 required" in printed
    assert f"位置 {where}" in printed


def test_events_reject_nested_schema_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """在子目录里多放一份 schema：退出 1，并按「多文件：」点名相对路径。"""
    directory = _event_dir(tmp_path)
    nested = directory / "ghost"
    nested.mkdir()
    shutil.copy(directory / "heartbeat.schema.json", nested / "x.schema.json")

    code, printed = _run_events(capsys, directory)

    assert code == 1
    assert "多文件：ghost/x.schema.json" in printed


def test_events_reject_symlink_entry(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """events/ 下的符号链接入口：退出 1 并点名链接名，不跟随进仓外目录。"""
    directory = _event_dir(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.copy(directory / "heartbeat.schema.json", outside / "hidden.schema.json")
    try:
        os.symlink(outside, directory / "linked", target_is_directory=True)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"当前环境建不了符号链接：{error}")

    code, printed = _run_events(capsys, directory)

    assert code == 1
    assert "多文件：linked" in printed


def test_events_ignore_schema_suffixed_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """子目录里名为 fake.schema.json 的目录不是 schema 文件：退出 0，不报「多文件」。"""
    directory = _event_dir(tmp_path)
    (directory / "ghost").mkdir()
    (directory / "ghost" / "fake.schema.json").mkdir()

    code, printed = _run_events(capsys, directory)

    assert code == 0
    assert "多文件" not in printed


def test_events_ignore_schema_suffixed_top_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """顶层名为 phantom.schema.json 的目录不是 schema 文件：退出 0，不按读不了退出 2。"""
    directory = _event_dir(tmp_path)
    (directory / "phantom.schema.json").mkdir()

    code, printed = _run_events(capsys, directory)

    assert code == 0
    assert "规格不成立" not in printed


def test_events_reject_null_property(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """把某个属性的值改成 null：退出 1，并点名事件与属性。"""
    directory = _event_dir(tmp_path)
    _edit_schema(directory, "run.created", lambda doc: doc["properties"].update({"run_id": None}))

    code, printed = _run_events(capsys, directory)

    assert code == 1
    assert "形状不符：run.created —— 属性 run_id 的值必须是对象" in printed


@pytest.mark.parametrize(
    ("key", "reason"),
    [
        ("$schema", "$schema 必须是"),
        ("title", "缺 title"),
        ("type", "type 必须是 object"),
    ],
    ids=["$schema", "title", "type"],
)
def test_shape_checks_are_covered(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    key: str,
    reason: str,
) -> None:
    """删掉形状项之一：退出 1，并点名事件与该形状项，三条检查各留一条兜底用例。"""
    directory = _event_dir(tmp_path)
    _edit_schema(directory, "run.created", lambda doc: doc.pop(key))

    code, printed = _run_events(capsys, directory)

    assert code == 1
    assert f"形状不符：run.created —— {reason}" in printed


def test_event_naming_convention_unresolved(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """事件名按命名约定解析不到载荷类型：退出 2，与「有差异」的 1 分开。"""

    class _Event:
        def __init__(self, value: str) -> None:
            self.value = value

    class _Events:
        """事件枚举多一个幽灵事件、载荷类型仍取真模块的假模块。"""

        EventType = [_Event(item.value) for item in real_events.EventType] + [_Event("ghost.event")]

        def __getattr__(self, name: str) -> Any:
            return getattr(real_events, name)

    directory = _event_dir(tmp_path)
    shutil.copy(directory / "heartbeat.schema.json", directory / "ghost.event.schema.json")
    monkeypatch.setattr(check_contract_spec, "EVENTS", _Events())

    code = check_contract_spec.main(["--events", str(directory)])

    assert code == 2
    assert "GhostEventPayload" in capsys.readouterr().err
