"""fake 插件：确定性的环境、脚本、验证器与建议，供内核测试使用。

七种形态由配置的 ``scenario`` 选择：instant、slow、never-ready、fail、hang、partial、crash。
advisor 能力按 ``advisor_scenario`` 返回 ok、abstain、error、over_budget 四种响应形态。
不读写真实系统、不联网、不 sleep；耗时与超时由调用方注入的虚拟时钟驱动。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from contracts import (
    Advisor,
    AdvisorRequest,
    AdvisorResponse,
    AdvisorStatus,
    CheckResult,
    CheckStatus,
    EnvironmentProbe,
    EnvironmentProvider,
    EnvironmentRef,
    EnvironmentState,
    Manifest,
    PhaseResult,
    RecoveryAction,
    RecoveryResult,
    RunContext,
    ScriptAdapter,
    ScriptHandle,
    ScriptObservation,
    ScriptRef,
    ScriptState,
    Signal,
    StopMode,
    StopResult,
    Verdict,
    VerdictStatus,
    Verifier,
)

SCENARIOS = frozenset({"instant", "slow", "never-ready", "fail", "hang", "partial", "crash"})
DEFAULT_SCENARIO = "instant"
DEFAULT_SLOW_PROBES = 3
DEFAULT_POLICY_ID = "fake-policy"
ADVISOR_SCENARIOS = frozenset({"ok", "abstain", "error", "over_budget"})
DEFAULT_ADVISOR_SCENARIO = "ok"
DEFAULT_ADVISOR_CONFIDENCE = 0.9
ADVISOR_MODEL = "fake-advisor"
ADVISOR_PROMPT_VERSION = "fake/advisor-1"
ADVISOR_OVER_BUDGET_COST_CNY = 9.99

_MANIFEST_PATH = Path(__file__).with_name("plugin.json")


class FakeEnvironmentProvider:
    """按 scenario 返回探针与动作结果；slow 形态按探测次数逐步就绪。"""

    def __init__(self) -> None:
        self._probes: dict[str, int] = {}
        self.calls: list[str] = []

    def probe(self, env: EnvironmentRef, ctx: RunContext) -> EnvironmentProbe:
        """返回当前场景的探测结果；slow 形态按探测次数逐步就绪。"""
        self.calls.append("probe")
        scenario = _scenario(ctx.config)
        now = ctx.clock.utc_now()
        if scenario == "never-ready":
            state = EnvironmentState.BOOTING
        elif scenario == "slow":
            count = self._probes.get(env.id, 0) + 1
            self._probes[env.id] = count
            threshold = _slow_probes(ctx.config)
            state = EnvironmentState.READY if count > threshold else EnvironmentState.BOOTING
        else:
            state = EnvironmentState.READY
        return EnvironmentProbe(state=state, detail=f"fake:{scenario}", observed_at=now)

    def prepare(self, env: EnvironmentRef, ctx: RunContext) -> PhaseResult:
        """按场景给出准备结果；never-ready 形态返回唤醒超时。"""
        self.calls.append("prepare")
        scenario = _scenario(ctx.config)
        now = ctx.clock.utc_now()
        if scenario == "never-ready":
            return PhaseResult(
                ok=False,
                error_code="E_ENV_WAKE_TIMEOUT",
                detail="fake 环境不会就绪",
                started_at=now,
                ended_at=now,
            )
        return PhaseResult(ok=True, detail="fake 准备完成", started_at=now, ended_at=now)

    def reset(self, env: EnvironmentRef, ctx: RunContext) -> PhaseResult:
        """复位环境；fake 总是成功。"""
        self.calls.append("reset")
        return PhaseResult(ok=True, detail="fake 复位完成")

    def cleanup(self, env: EnvironmentRef, ctx: RunContext, keep_warm: bool) -> PhaseResult:
        """清理环境；fake 总是成功并回显 keep_warm。"""
        self.calls.append("cleanup")
        return PhaseResult(ok=True, detail=f"fake 清理完成 keep_warm={keep_warm}")

    def warm(self, env: EnvironmentRef, ctx: RunContext, minutes: int) -> PhaseResult:
        """维持保温；fake 总是成功并回显分钟数。"""
        self.calls.append("warm")
        return PhaseResult(ok=True, detail=f"fake 保温 {minutes} 分钟")


class FakeScriptAdapter:
    """按 scenario 返回脚本观察结果；fail 形态可按 fail_times 先失败若干次。"""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self._failures: dict[str, int] = {}

    def launch(self, script: ScriptRef, ctx: RunContext) -> ScriptHandle:
        """启动脚本；crash 形态在这里抛异常。"""
        self.calls.append("launch")
        scenario = _scenario(ctx.config)
        if scenario == "crash":
            raise RuntimeError("fake 脚本启动即崩溃")
        return ScriptHandle(id=f"fake-{ctx.run_id}", meta={"scenario": scenario})

    def observe(self, handle: ScriptHandle, ctx: RunContext) -> ScriptObservation:
        """上报脚本状态与信号；hang 形态只报挂起。"""
        self.calls.append("observe")
        scenario = _scenario(ctx.config)
        now = ctx.clock.utc_now()
        if scenario == "hang":
            return ScriptObservation(state=ScriptState.HUNG, since=now)
        kind = _signal_kind(scenario, ctx, self._failures)
        signal = Signal(kind=kind, payload={"scenario": scenario}, at=now)
        progress = 1.0 if scenario in {"instant", "fail"} else 0.5
        return ScriptObservation(
            state=ScriptState.EXITED,
            signals=(signal,),
            last_signal=signal,
            progress=progress,
            since=now,
        )

    def stop(self, handle: ScriptHandle, ctx: RunContext, mode: StopMode) -> StopResult:
        """停止脚本；fake 总是成功并回显停止方式。"""
        self.calls.append("stop")
        return StopResult(ok=True, detail=f"fake 停止 {mode.value}")

    def recover(
        self,
        handle: ScriptHandle,
        ctx: RunContext,
        action: RecoveryAction,
    ) -> RecoveryResult:
        """执行恢复动作；fake 总是成功并回显动作。"""
        self.calls.append("recover")
        return RecoveryResult(ok=True, detail=f"fake 恢复 {action.value}")


class FakeVerifier:
    """按 scenario 返回三态结论；partial 与 hang 形态给 unknown。"""

    def verify(self, ctx: RunContext) -> Verdict:
        """按场景生成结论与证据；partial 与 hang 给 unknown。"""
        scenario = _scenario(ctx.config)
        now = ctx.clock.utc_now()
        evidence_dir = Path(ctx.evidence_dir)
        evidence_dir.mkdir(parents=True, exist_ok=True)
        (evidence_dir / "fake.log").write_text(f"fake {scenario}\n", encoding="utf-8")
        evidence_id = ctx.record_evidence("log", Path("fake.log"), f"fake {scenario}")
        if scenario in {"partial", "hang"}:
            status = VerdictStatus.UNKNOWN
            reason = "部分任务完成" if scenario == "partial" else "脚本挂起"
            check_status = CheckStatus.UNKNOWN
        elif scenario == "fail":
            if _fail_times(ctx.config) > 0:
                status = VerdictStatus.COMPLETED
                reason = "重试后完成"
                check_status = CheckStatus.OK
            else:
                status = VerdictStatus.FAILED
                reason = "任务失败"
                check_status = CheckStatus.FAILED
        else:
            status = VerdictStatus.COMPLETED
            reason = "任务完成"
            check_status = CheckStatus.OK
        return Verdict(
            status=status,
            policy_id=_policy_id(ctx.config),
            confidence=0.5 if scenario in {"partial", "hang"} else 1.0,
            reason=reason,
            checks=(
                CheckResult(
                    name="fake",
                    status=check_status,
                    detail=reason,
                    evidence_ids=(evidence_id,),
                    at=now,
                ),
            ),
            evidence_ids=(evidence_id,),
            created_at=now,
        )


class FakeAdvisor:
    """按 advisor_scenario 返回四种响应形态；非 screen_triage 一律弃权。

    能力契约名 ``Advisor``（docs/05），依赖 ``api_version=1``。只读请求与插件配置，
    不联网、不起线程、不写文件、不 sleep；调用失败用 ``status=error`` 表达，不抛异常。
    """

    def advise(self, ctx: RunContext, request: AdvisorRequest) -> AdvisorResponse:
        """按场景生成建议响应；``call_id`` 与请求一致，调用方据此核对。"""
        if request.kind != "screen_triage":
            return _abstain_response(request.call_id)
        scenario = _advisor_scenario(ctx.config)
        if scenario == "abstain":
            return _abstain_response(request.call_id)
        if scenario == "error":
            return AdvisorResponse(
                status=AdvisorStatus.ERROR,
                confidence=0.0,
                result={"reason": "fake advisor error 形态：模拟建议调用失败"},
                call_id=request.call_id,
                model=ADVISOR_MODEL,
                prompt_version=ADVISOR_PROMPT_VERSION,
            )
        confidence = _advisor_confidence(ctx.config)
        if scenario == "over_budget":
            return AdvisorResponse(
                status=AdvisorStatus.OK,
                confidence=confidence,
                usage={"cost_cny": ADVISOR_OVER_BUDGET_COST_CNY},
                call_id=request.call_id,
                model=ADVISOR_MODEL,
                prompt_version=ADVISOR_PROMPT_VERSION,
            )
        return AdvisorResponse(
            status=AdvisorStatus.OK,
            confidence=confidence,
            result=_screen_triage_result(),
            call_id=request.call_id,
            model=ADVISOR_MODEL,
            prompt_version=ADVISOR_PROMPT_VERSION,
        )


@dataclass(frozen=True, slots=True)
class FakePlugin:
    """插件入口对象：manifest 与按能力分组的实现。"""

    manifest: Manifest
    environment: EnvironmentProvider
    script: ScriptAdapter
    verifier: Verifier
    advisor: Advisor


def load_manifest(path: Path = _MANIFEST_PATH) -> Manifest:
    """读取并校验 plugin.json。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("plugin.json 根必须是对象")
    return Manifest.from_dict(data)


def _scenario(config: Mapping[str, Any]) -> str:
    value = config.get("scenario", DEFAULT_SCENARIO)
    scenario = value if isinstance(value, str) else DEFAULT_SCENARIO
    if scenario not in SCENARIOS:
        raise ValueError(f"未知 fake 形态：{scenario!r}")
    return scenario


def _slow_probes(config: Mapping[str, Any]) -> int:
    value = config.get("slow_probes", DEFAULT_SLOW_PROBES)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return DEFAULT_SLOW_PROBES


def _fail_times(config: Mapping[str, Any]) -> int:
    value = config.get("fail_times", 0)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0


def _signal_kind(scenario: str, ctx: RunContext, failures: dict[str, int]) -> str:
    if scenario == "partial":
        return "partial"
    if scenario != "fail":
        return "completed"
    fail_times = _fail_times(ctx.config)
    if fail_times == 0:
        return "task_failed"
    count = failures.get(ctx.run_id, 0) + 1
    failures[ctx.run_id] = count
    return "task_failed" if count <= fail_times else "completed"


def _policy_id(config: Mapping[str, Any]) -> str:
    value = config.get("policy_id", DEFAULT_POLICY_ID)
    return value if isinstance(value, str) and value else DEFAULT_POLICY_ID


def _advisor_scenario(config: Mapping[str, Any]) -> str:
    value = config.get("advisor_scenario", DEFAULT_ADVISOR_SCENARIO)
    scenario = value if isinstance(value, str) else DEFAULT_ADVISOR_SCENARIO
    if scenario not in ADVISOR_SCENARIOS:
        raise ValueError(f"未知 advisor 形态：{scenario!r}")
    return scenario


def _advisor_confidence(config: Mapping[str, Any]) -> float:
    """越界或非数字按默认值处理；fake 不因配置脏值中断使用。"""
    value = config.get("advisor_confidence", DEFAULT_ADVISOR_CONFIDENCE)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_ADVISOR_CONFIDENCE
    if 0.0 <= value <= 1.0:
        return float(value)
    return DEFAULT_ADVISOR_CONFIDENCE


def _abstain_response(call_id: str) -> AdvisorResponse:
    """建议缺席：置信 0.0、空结果，调用方按规则路径继续。"""
    return AdvisorResponse(
        status=AdvisorStatus.ABSTAIN,
        confidence=0.0,
        call_id=call_id,
        model=ADVISOR_MODEL,
        prompt_version=ADVISOR_PROMPT_VERSION,
    )


def _screen_triage_result() -> dict[str, Any]:
    """docs/08-行为-AI介入.md screen_triage 的合法形状；每次调用新建，不共享可变载荷。"""
    return {
        "observation": "活动公告弹窗，右下角有确认按钮",
        "diagnosis": "固定弹窗挡路",
        "action": {"type": "click", "target": [1000, 640], "why": "关闭公告"},
        "fallback": "wait",
    }


PLUGIN = FakePlugin(
    manifest=load_manifest(),
    environment=FakeEnvironmentProvider(),
    script=FakeScriptAdapter(),
    verifier=FakeVerifier(),
    advisor=FakeAdvisor(),
)
