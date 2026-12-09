"""AI 建议端点：鉴权、入口校验、缺席应答、转发映射与事件审计边界（docs/03）。

Advisor 以桩注入：只消费 request、忽略 ctx，不联网；运行数据用 JobRunService 造。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from contracts import AdvisorRequest, AdvisorResponse, RunContext
from core.advisor.service import reset_shared_runtime
from core.api.app import ApiApp, ApiDeps
from core.api.store import TOKEN_KEY, put_settings
from core.api.wire import ApiRequest, ApiResponse, encode_json
from core.clock import VirtualClock
from core.jobs.run_service import JobRunService
from storage import migrate, open_database
from storage.repositories.job_runs import NewRun
from tests.advisor_support import audit_row_count, ok_response

NOW = datetime(2026, 11, 23, 10, 0, tzinfo=UTC)
TOKEN = "secret-token"
API_KEY = "sk-advisor-secret"
TEMPLATE_ID = "template-adv"
DATABASE_NAME = "state.db"
SUGGEST_PATH = "/api/v1/advisor/suggest"
# 公网 IP 字面量：出站判定不依赖 DNS 与网络（docs/11），地址不会被真实拨号。
BASE_URL = "https://8.8.8.8"
ENABLED_SETTINGS: dict[str, Any] = {
    "advisor.enabled": True,
    "advisor.base_url": BASE_URL,
    "advisor.api_key": API_KEY,
}
VALID_BODY: dict[str, Any] = {"kind": "screen_triage", "call_id": "call-abc"}
SUGGESTION_FIELDS = frozenset(
    {"call_id", "status", "confidence", "result", "usage", "model", "prompt_version"}
)


@pytest.fixture(autouse=True)
def _fresh_shared_runtime() -> Iterator[None]:
    """A3 的响应缓存与降级连击是进程级状态，用例间重置避免缓存命中跳过桩调用。"""
    reset_shared_runtime()
    yield
    reset_shared_runtime()


@pytest.fixture
def database(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / DATABASE_NAME
    connection = open_database(path)
    try:
        migrate(connection)
        put_settings(connection, {TOKEN_KEY: TOKEN}, at=NOW)
        connection.execute(
            "INSERT INTO job_templates (id, name, plugin_id, environment_id, "
            "config_schema_version, verification_policy, recovery_policy, enabled, "
            "created_at, updated_at) VALUES (?, '建议', 'fake', 'env-adv', '1', '{}', "
            "'{}', 1, ?, ?)",
            (TEMPLATE_ID, NOW.isoformat(), NOW.isoformat()),
        )
    finally:
        connection.close()
    yield path


@pytest.fixture
def app(database: Path) -> ApiApp:
    return ApiApp(database, clock=VirtualClock(NOW))


@dataclass(frozen=True, slots=True)
class CallOptions:
    """call 的可选请求要素：token 为 None 时不带鉴权头。"""

    body: bytes = b""
    token: str | None = TOKEN


_DEFAULT_CALL_OPTIONS = CallOptions()


def call(
    app: ApiApp, method: str, path: str, options: CallOptions = _DEFAULT_CALL_OPTIONS
) -> ApiResponse:
    headers = {} if options.token is None else {"authorization": f"Bearer {options.token}"}
    return app.handle(ApiRequest(method, path, {}, headers, options.body))


def suggest(app: ApiApp, payload: object) -> ApiResponse:
    """POST /advisor/suggest 的一次 JSON 调用。"""
    return call(app, "POST", SUGGEST_PATH, CallOptions(body=json.dumps(payload).encode("utf-8")))


def body_of(response: ApiResponse) -> dict[str, Any]:
    assert isinstance(response.payload, dict)
    return response.payload


def error_of(response: ApiResponse) -> tuple[str, str]:
    error = body_of(response)["error"]
    assert isinstance(error, dict)
    return str(error["code"]), str(error["message"])


def write_settings(database: Path, settings: dict[str, Any]) -> None:
    connection = open_database(database)
    try:
        put_settings(connection, settings, at=NOW)
    finally:
        connection.close()


def advisor_calls(database: Path) -> int:
    connection = open_database(database)
    try:
        return audit_row_count(connection)
    finally:
        connection.close()


def run_event_types(database: Path, run_id: str) -> list[str]:
    connection = open_database(database)
    try:
        rows = connection.execute(
            "SELECT type FROM run_events WHERE run_id = ? ORDER BY seq", (run_id,)
        ).fetchall()
        return [str(row["type"]) for row in rows]
    finally:
        connection.close()


def seed_run(database: Path) -> str:
    """照 test_api_runs 的 seed_run：JobRunService.create_scheduled 造一条运行。"""
    connection = open_database(database)
    try:
        service = JobRunService(connection, VirtualClock(NOW))
        record, _created = service.create_scheduled(
            NewRun(
                template_id=TEMPLATE_ID,
                schedule_id=None,
                scheduled_at=NOW,
                created_at=NOW,
                idempotency_key=f"seed:{NOW.isoformat()}",
                priority=0,
                deadline_at=NOW + timedelta(hours=3),
            )
        )
        return record.id
    finally:
        connection.close()


class RecordingAdvisor:
    """桩 Advisor：记录收到的请求，返回回带 call_id 的最小合法分诊响应。"""

    def __init__(self) -> None:
        self.requests: list[AdvisorRequest] = []

    def advise(self, ctx: RunContext, request: AdvisorRequest) -> AdvisorResponse:
        self.requests.append(request)
        return ok_response(call_id=request.call_id)


def assert_disabled_abstain(response: ApiResponse, *, call_id: str) -> None:
    """缺席应答的完整形态：200、disabled=true、abstain 弃权与 call_id 回填。"""
    assert response.status == 200
    payload = body_of(response)
    assert payload["disabled"] is True
    suggestion = payload["suggestion"]
    assert isinstance(suggestion, dict)
    assert set(suggestion) == set(SUGGESTION_FIELDS)
    assert suggestion["status"] == "abstain"
    assert suggestion["confidence"] == 0.0
    assert suggestion["result"] == {}
    assert suggestion["call_id"] == call_id


def test_suggest_requires_bearer_token(app: ApiApp, database: Path) -> None:
    body = json.dumps(dict(VALID_BODY)).encode("utf-8")
    missing = call(app, "POST", SUGGEST_PATH, CallOptions(body=body, token=None))
    assert missing.status == 401
    assert error_of(missing)[0] == "E_AUTH"
    wrong = call(app, "POST", SUGGEST_PATH, CallOptions(body=body, token="wrong"))
    assert wrong.status == 401
    assert error_of(wrong)[0] == "E_AUTH"
    valid = call(app, "POST", SUGGEST_PATH, CallOptions(body=body))
    assert valid.status == 200
    health = call(app, "GET", "/api/v1/health")
    assert "advisor" in body_of(health)["capabilities"]
    assert advisor_calls(database) == 0


@pytest.mark.parametrize(
    "payload",
    [
        [1, 2, 3],
        {"kind": "screen_triage", "unknown": 1},
        {"call_id": "call-1"},
        {"kind": "weather_report"},
        {"kind": "screen_triage", "context": ["verify"]},
        {"kind": "screen_triage", "budget": 800},
        {"kind": "screen_triage", "evidence": "ev-1"},
        {"kind": "screen_triage", "evidence": [1]},
    ],
    ids=[
        "non-object-body",
        "unknown-field",
        "missing-kind",
        "kind-outside-five",
        "context-not-object",
        "budget-not-object",
        "evidence-not-array",
        "evidence-item-not-string",
    ],
)
def test_bad_body_shapes_return_400_not_500(app: ApiApp, database: Path, payload: object) -> None:
    response = suggest(app, payload)
    assert response.status == 400
    assert error_of(response)[0] == "E_BAD_REQUEST"
    assert advisor_calls(database) == 0


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "screen_triage", "evidence": ["C:\\runs\\end.webp"]},
        {"kind": "screen_triage", "evidence": ["runs/../secret.webp"]},
        {"kind": "screen_triage", "evidence": ["/etc/passwd"]},
        {"kind": "screen_triage", "deadline_ms": 0},
        {"kind": "screen_triage", "deadline_ms": 120001},
        {"kind": "screen_triage", "deadline_ms": "20000"},
        {"kind": "screen_triage", "deadline_ms": True},
        {"kind": "screen_triage", "context": None},
        {"kind": "screen_triage", "budget": None},
        {"kind": "screen_triage", "evidence": None},
        {"kind": "screen_triage", "job_run_id": None},
        {"kind": "screen_triage", "schema_version": 2},
        {"kind": "screen_triage", "schema_version": "1"},
        {"kind": "screen_triage", "schema_version": True},
        {"kind": "screen_triage", "schema_version": None},
    ],
    ids=[
        "evidence-windows-path",
        "evidence-dotdot-segment",
        "evidence-absolute-posix",
        "deadline-zero",
        "deadline-over-max",
        "deadline-not-int",
        "deadline-bool",
        "context-null",
        "budget-null",
        "evidence-null",
        "job-run-id-null",
        "schema-version-not-one",
        "schema-version-not-int",
        "schema-version-bool",
        "schema-version-null",
    ],
)
def test_bad_body_values_return_400_not_500(app: ApiApp, database: Path, payload: object) -> None:
    response = suggest(app, payload)
    assert response.status == 400
    assert error_of(response)[0] == "E_BAD_REQUEST"
    assert advisor_calls(database) == 0


def test_unknown_run_and_invalid_config_return_4xx(app: ApiApp, database: Path) -> None:
    unknown = suggest(app, {"kind": "screen_triage", "job_run_id": "run-missing"})
    assert unknown.status == 404
    assert error_of(unknown)[0] == "E_NOT_FOUND"
    write_settings(database, {"advisor.timeout_ms": 0})
    invalid = suggest(app, dict(VALID_BODY))
    code, message = error_of(invalid)
    assert invalid.status == 400
    assert code == "E_CONFIG"
    assert "advisor.timeout_ms" in message
    assert advisor_calls(database) == 0


def test_disabled_unconfigured_and_absent_return_disabled(app: ApiApp, database: Path) -> None:
    stub = RecordingAdvisor()
    enabled_app = ApiApp(database, clock=VirtualClock(NOW), deps=ApiDeps(advisor=stub))
    assert_disabled_abstain(suggest(app, dict(VALID_BODY)), call_id="call-abc")
    assert stub.requests == []
    write_settings(database, {"advisor.enabled": True})
    assert_disabled_abstain(suggest(enabled_app, dict(VALID_BODY)), call_id="call-abc")
    assert stub.requests == []
    write_settings(database, dict(ENABLED_SETTINGS))
    assert_disabled_abstain(suggest(app, dict(VALID_BODY)), call_id="call-abc")
    assert advisor_calls(database) == 0


def test_enabled_suggest_returns_suggestion(database: Path) -> None:
    stub = RecordingAdvisor()
    write_settings(database, dict(ENABLED_SETTINGS))
    app = ApiApp(database, clock=VirtualClock(NOW), deps=ApiDeps(advisor=stub))
    payload = {
        "kind": "screen_triage",
        "context": {"phase": "verify"},
        "evidence": ["runs/run-1/end.webp"],
        "budget": {"max_output_tokens": 800},
        "job_run_id": "",
        "plugin_id": "maa",
        "call_id": "call-abc",
        "deadline_ms": 5000,
        "schema_version": 1,
    }
    response = suggest(app, payload)
    assert response.status == 200
    payload_out = body_of(response)
    assert payload_out["disabled"] is False
    suggestion = payload_out["suggestion"]
    assert isinstance(suggestion, dict)
    assert set(suggestion) == set(SUGGESTION_FIELDS)
    assert suggestion["call_id"] == "call-abc"
    assert suggestion["status"] == "ok"
    assert suggestion["confidence"] == 0.9
    assert suggestion["result"]["fallback"] == "none"
    assert len(stub.requests) == 1
    received = stub.requests[0]
    assert received.kind == "screen_triage"
    assert received.call_id == "call-abc"
    assert received.schema_version == 1
    assert received.context == {"phase": "verify"}
    assert received.evidence == ("runs/run-1/end.webp",)
    assert received.budget == {"max_output_tokens": 800}
    assert received.job_run_id == ""
    assert received.plugin_id == "maa"
    assert received.deadline_ms == 5000


def test_enabled_suggest_backfills_missing_call_id(database: Path) -> None:
    stub = RecordingAdvisor()
    write_settings(database, dict(ENABLED_SETTINGS))
    app = ApiApp(database, clock=VirtualClock(NOW), deps=ApiDeps(advisor=stub))
    response = suggest(app, {"kind": "screen_triage", "evidence": ["runs/r/other.webp"]})
    assert response.status == 200
    suggestion = body_of(response)["suggestion"]
    assert isinstance(suggestion, dict)
    backfilled = suggestion["call_id"]
    assert isinstance(backfilled, str)
    assert len(backfilled) == 32
    assert int(backfilled, 16) >= 0
    assert len(stub.requests) == 1
    assert stub.requests[0].call_id == backfilled


def test_response_excludes_credentials_and_absolute_paths(database: Path, tmp_path: Path) -> None:
    stub = RecordingAdvisor()
    write_settings(database, dict(ENABLED_SETTINGS))
    app = ApiApp(database, clock=VirtualClock(NOW), deps=ApiDeps(advisor=stub))
    enabled = suggest(app, {"kind": "screen_triage", "evidence": ["runs/r/end.webp"]})
    absent_app = ApiApp(database, clock=VirtualClock(NOW))
    absent = suggest(absent_app, dict(VALID_BODY))
    for response in (enabled, absent):
        text = encode_json(response.payload).decode("utf-8")
        assert API_KEY not in text
        assert TOKEN not in text
        assert str(tmp_path) not in text
        assert ":\\" not in text


def test_enabled_suggest_audits_once_without_events(database: Path) -> None:
    stub = RecordingAdvisor()
    write_settings(database, dict(ENABLED_SETTINGS))
    app = ApiApp(database, clock=VirtualClock(NOW), deps=ApiDeps(advisor=stub))
    response = suggest(app, {"kind": "screen_triage", "evidence": ["runs/r/end.webp"]})
    assert response.status == 200
    assert body_of(response)["disabled"] is False
    assert advisor_calls(database) == 1
    connection = open_database(database)
    try:
        total = connection.execute("SELECT COUNT(*) FROM run_events").fetchone()
        assert total is not None and int(total[0]) == 0
    finally:
        connection.close()


def test_run_scoped_suggest_writes_events_once(database: Path) -> None:
    run_id = seed_run(database)
    stub = RecordingAdvisor()
    write_settings(database, dict(ENABLED_SETTINGS))
    app = ApiApp(database, clock=VirtualClock(NOW), deps=ApiDeps(advisor=stub))
    payload = {"kind": "screen_triage", "job_run_id": run_id, "evidence": ["runs/r/end.webp"]}
    response = suggest(app, payload)
    assert response.status == 200
    assert body_of(response)["disabled"] is False
    events = run_event_types(database, run_id)
    assert events.count("advisor.requested") == 1
    assert events.count("advisor.responded") == 1
    assert advisor_calls(database) == 1
