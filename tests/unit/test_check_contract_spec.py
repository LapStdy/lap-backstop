"""契约规格检查器用例：真件通过、各类差异逐条判红、操作集与参数名对账。

检查器把 `contracts/spec/openapi.yaml` 与 `core/api/app.py` 的 `ROUTES` 逐条比对，
门禁的「契约规格对账」轴跑同一条命令。本文件覆盖五组判定：仓内真件退出 0；
删一条路由、加一条不存在路由、改错方法、改错路径参数名、复制 operationId 五类假件
各自退出 1 并打印对得上的差异行；同形态不同参数名的假项无论排在真项之前还是之后
都判红；同一路径重复出现报「重复条目」；`paths` 为空按全缺判 1；规格缺失退出 2。
假件一律从真件复制后写进 ``tmp_path``，仓内规格不被触碰；比对逻辑用真检查器跑，
不替身掉。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _REPO_ROOT / "scripts" / "check_contract_spec.py"
_SPEC_PATH = _REPO_ROOT / "contracts" / "spec" / "openapi.yaml"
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
