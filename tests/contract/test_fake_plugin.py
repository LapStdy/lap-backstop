"""fake 插件的 manifest、能力签名、七种行为形态与 advisor 四种响应形态。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from contracts import (
    Advisor,
    AdvisorRequest,
    AdvisorResponse,
    AdvisorStatus,
    Capability,
    EnvironmentProbe,
    EnvironmentProvider,
    EnvironmentRef,
    EnvironmentState,
    RecoveryAction,
    RunContext,
    ScriptAdapter,
    ScriptObservation,
    ScriptRef,
    ScriptState,
    StopMode,
    VerdictStatus,
    Verifier,
)
from plugins.fake import plugin as fake
from plugins.fake.plugin import (
    SCENARIOS,
    FakeAdvisor,
    FakeEnvironmentProvider,
    FakeScriptAdapter,
    FakeVerifier,
    load_manifest,
)

NOW = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)


class _CancelFlag:
    def is_cancelled(self) -> bool:
        return False


class _Logger:
    def debug(self, fields: Mapping[str, Any]) -> None:
        return None

    def info(self, fields: Mapping[str, Any]) -> None:
        return None

    def warn(self, fields: Mapping[str, Any]) -> None:
        return None

    def error(self, fields: Mapping[str, Any]) -> None:
        return None


def make_context(
    config: Mapping[str, Any] | None = None,
    evidence_dir: Path | None = None,
) -> RunContext:
    return RunContext(
        run_id="run-1",
        attempt=1,
        template_id="template-1",
        plugin_id="fake",
        environment_id="env-1",
        config={} if config is None else dict(config),
        work_dir=Path("."),
        evidence_dir=Path(".") if evidence_dir is None else evidence_dir,
        deadline_at=NOW + timedelta(minutes=5),
        cancel=_CancelFlag(),
        clock=_Clock(),
        secrets={},
        log=_Logger(),
        emit=lambda event, payload: None,
        record_evidence=lambda kind, path, summary: "evidence-1",
    )


class _Clock:
    def monotonic(self) -> float:
        return 0.0

    def utc_now(self) -> datetime:
        return NOW


def env_ref() -> EnvironmentRef:
    return EnvironmentRef(id="env-1", provider_id="fake")


def advisor_request(kind: str = "screen_triage", call_id: str = "01J9Z6K3T4") -> AdvisorRequest:
    return AdvisorRequest(kind=kind, call_id=call_id, job_run_id="run-1", plugin_id="fake")


def test_manifest_is_valid() -> None:
    manifest = load_manifest()
    assert manifest.id == "fake"
    assert manifest.api_version == 1
    assert manifest.capabilities == ("environment", "script", "verifier", "advisor")


def test_capabilities_match_protocols() -> None:
    assert isinstance(fake.PLUGIN.environment, EnvironmentProvider)
    assert isinstance(fake.PLUGIN.script, ScriptAdapter)
    assert isinstance(fake.PLUGIN.verifier, Verifier)


def _load_config_schema() -> dict[str, Any]:
    path = Path(fake.__file__).with_name("config.schema.json")
    schema = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(schema, dict)
    return schema


def test_config_schema_lists_all_scenarios() -> None:
    schema = _load_config_schema()
    assert set(schema["properties"]["scenario"]["enum"]) == SCENARIOS


def test_instant_probe_is_ready() -> None:
    probe = FakeEnvironmentProvider().probe(env_ref(), make_context({"scenario": "instant"}))
    assert probe.state is EnvironmentState.READY


def test_slow_probe_becomes_ready_after_threshold() -> None:
    provider = FakeEnvironmentProvider()
    ctx = make_context({"scenario": "slow", "slow_probes": 2})
    states = [provider.probe(env_ref(), ctx).state for _ in range(3)]
    assert states == [
        EnvironmentState.BOOTING,
        EnvironmentState.BOOTING,
        EnvironmentState.READY,
    ]


def test_never_ready_prepare_fails_with_wake_timeout() -> None:
    ctx = make_context({"scenario": "never-ready"})
    result = FakeEnvironmentProvider().prepare(env_ref(), ctx)
    assert not result.ok
    assert result.error_code == "E_ENV_WAKE_TIMEOUT"


def test_script_instant_completes() -> None:
    ctx = make_context({"scenario": "instant"})
    adapter = FakeScriptAdapter()
    handle = adapter.launch(ScriptRef(id="script-1", plugin_id="fake"), ctx)
    observation = adapter.observe(handle, ctx)
    assert observation.state is ScriptState.EXITED
    assert observation.last_signal is not None
    assert observation.last_signal.kind == "completed"


def test_script_fail_reports_task_failure() -> None:
    ctx = make_context({"scenario": "fail"})
    adapter = FakeScriptAdapter()
    handle = adapter.launch(ScriptRef(id="script-1", plugin_id="fake"), ctx)
    observation = adapter.observe(handle, ctx)
    assert observation.last_signal is not None
    assert observation.last_signal.kind == "task_failed"


def test_script_hang_reports_hung() -> None:
    ctx = make_context({"scenario": "hang"})
    adapter = FakeScriptAdapter()
    handle = adapter.launch(ScriptRef(id="script-1", plugin_id="fake"), ctx)
    observation = adapter.observe(handle, ctx)
    assert observation.state is ScriptState.HUNG


def test_script_crash_raises() -> None:
    with pytest.raises(RuntimeError):
        FakeScriptAdapter().launch(
            ScriptRef(id="script-1", plugin_id="fake"),
            make_context({"scenario": "crash"}),
        )


def test_verifier_returns_three_states(tmp_path: Path) -> None:
    expected = {
        "instant": VerdictStatus.COMPLETED,
        "fail": VerdictStatus.FAILED,
        "partial": VerdictStatus.UNKNOWN,
        "hang": VerdictStatus.UNKNOWN,
    }
    for scenario, status in expected.items():
        verdict = FakeVerifier().verify(make_context({"scenario": scenario}, evidence_dir=tmp_path))
        assert verdict.status is status
        assert verdict.evidence_ids == ("evidence-1",)


def test_stop_and_recover_are_idempotent() -> None:
    ctx = make_context()
    adapter = FakeScriptAdapter()
    handle = adapter.launch(ScriptRef(id="script-1", plugin_id="fake"), ctx)
    assert adapter.stop(handle, ctx, StopMode.GRACEFUL).ok
    assert adapter.recover(handle, ctx, RecoveryAction.RETRY).ok


def test_repeated_capability_calls_leave_no_extra_side_effects() -> None:
    """docs/13-工程-门禁与交付.md 契约表「幂等」：同一调用重复执行不产生两次副作用。

    fake 的副作用面是环境动作与脚本停启；重复调用后环境仍能一步就绪、
    句柄仍按原场景观察，说明重复执行没有叠加状态。
    """
    provider = FakeEnvironmentProvider()
    adapter = FakeScriptAdapter()
    ctx = make_context()
    ref = env_ref()
    for _ in range(2):
        assert provider.probe(ref, ctx).state is EnvironmentState.READY
        assert provider.prepare(ref, ctx).ok
    handle = adapter.launch(ScriptRef(id="script-1", plugin_id="fake"), ctx)
    for _ in range(2):
        assert adapter.stop(handle, ctx, StopMode.GRACEFUL).ok
        assert adapter.recover(handle, ctx, RecoveryAction.RETRY).ok
    assert provider.probe(ref, ctx).state is EnvironmentState.READY
    assert adapter.observe(handle, ctx).state is ScriptState.EXITED


def test_probe_observed_at_comes_from_clock() -> None:
    probe = FakeEnvironmentProvider().probe(env_ref(), make_context())
    assert isinstance(probe, EnvironmentProbe)
    assert probe.observed_at == NOW


def test_observation_type_contract() -> None:
    ctx = make_context()
    adapter = FakeScriptAdapter()
    handle = adapter.launch(ScriptRef(id="script-1", plugin_id="fake"), ctx)
    assert isinstance(adapter.observe(handle, ctx), ScriptObservation)


def test_manifest_declares_advisor_capability() -> None:
    manifest = load_manifest()
    assert Capability.ADVISOR in manifest.capabilities
    advisor = fake.PLUGIN.advisor
    assert advisor is not None
    assert isinstance(advisor, Advisor)
    response = advisor.advise(make_context(), advisor_request())
    assert isinstance(response, AdvisorResponse)


def test_advisor_echoes_call_id() -> None:
    response = FakeAdvisor().advise(make_context(), advisor_request(call_id="call-42"))
    assert response.call_id == "call-42"
    assert response.model
    assert response.prompt_version


def test_advisor_ok_returns_documented_screen_triage_result() -> None:
    response = FakeAdvisor().advise(make_context({"advisor_scenario": "ok"}), advisor_request())
    assert response.status is AdvisorStatus.OK
    assert response.confidence == 0.9
    result = response.result
    assert set(result) == {"observation", "diagnosis", "action", "fallback"}
    assert isinstance(result["observation"], str) and result["observation"]
    assert isinstance(result["diagnosis"], str) and result["diagnosis"]
    action = result["action"]
    assert isinstance(action, dict) and set(action) == {"type", "target", "why"}
    assert action["type"] in {"click", "wait", "key", "swipe"}
    target = action["target"]
    assert isinstance(target, list) and len(target) == 2
    assert all(isinstance(value, int) and not isinstance(value, bool) for value in target)
    assert all(0 <= value <= 4096 for value in target)
    assert isinstance(action["why"], str) and action["why"]
    assert result["fallback"] in {"none", "wait", "reset_environment"}


def test_advisor_confidence_configurable() -> None:
    response = FakeAdvisor().advise(make_context({"advisor_confidence": 0.55}), advisor_request())
    assert response.confidence == 0.55


def test_advisor_confidence_out_of_range_falls_back_to_default() -> None:
    advisor = FakeAdvisor()
    for bad in (1.5, -0.1, "high", None, True):
        response = advisor.advise(make_context({"advisor_confidence": bad}), advisor_request())
        assert response.confidence == 0.9


def test_advisor_abstain_shape() -> None:
    response = FakeAdvisor().advise(
        make_context({"advisor_scenario": "abstain"}), advisor_request()
    )
    assert response.status is AdvisorStatus.ABSTAIN
    assert response.confidence == 0.0
    assert response.result == {}


def test_advisor_error_carries_readable_reason() -> None:
    response = FakeAdvisor().advise(make_context({"advisor_scenario": "error"}), advisor_request())
    assert response.status is AdvisorStatus.ERROR
    reason = response.result.get("reason")
    assert isinstance(reason, str) and reason
    assert re.search(r"[A-Za-z]:[\\\\/]", reason) is None
    assert not any(word in reason.lower() for word in ("token", "secret", "password"))


def test_advisor_over_budget_reports_usage_cost() -> None:
    response = FakeAdvisor().advise(
        make_context({"advisor_scenario": "over_budget"}), advisor_request()
    )
    assert response.status is AdvisorStatus.OK
    assert response.usage["cost_cny"] == 9.99


def test_advisor_other_kinds_abstain() -> None:
    advisor = FakeAdvisor()
    kinds = ("failure_attribution", "announcement", "recognition_assist", "orchestration_draft")
    for kind in kinds:
        response = advisor.advise(make_context(), advisor_request(kind=kind))
        assert response.status is AdvisorStatus.ABSTAIN
        assert response.result == {}
    error_ctx = make_context({"advisor_scenario": "error"})
    assert advisor.advise(error_ctx, advisor_request(kind="failure_attribution")).status is (
        AdvisorStatus.ABSTAIN
    )


def test_advisor_does_not_write_evidence_or_sleep(tmp_path: Path) -> None:
    ctx = make_context(evidence_dir=tmp_path)
    before = ctx.clock.utc_now()
    start = time.perf_counter()
    response = FakeAdvisor().advise(ctx, advisor_request())
    elapsed = time.perf_counter() - start
    assert response.status is AdvisorStatus.OK
    assert ctx.clock.utc_now() == before
    assert list(tmp_path.iterdir()) == []
    assert elapsed < 1.0


def test_fake_config_schema_documents_advisor_keys() -> None:
    schema = _load_config_schema()
    scenario = schema["properties"]["advisor_scenario"]
    assert set(scenario["enum"]) == {"ok", "abstain", "error", "over_budget"}
    assert scenario["default"] == "ok"
    confidence = schema["properties"]["advisor_confidence"]
    assert confidence["type"] == "number"
    assert confidence["minimum"] == 0
    assert confidence["maximum"] == 1
    assert confidence["default"] == 0.9
    assert schema["additionalProperties"] is False
