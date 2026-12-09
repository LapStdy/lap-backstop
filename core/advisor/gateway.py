"""Advisor 网关：RunContext.advisor 的内核实现，编排证据、prompt 与服务调用。

调用链只有一条：调用方插件 → ctx.advisor（本网关）→ AdvisorService → Advisor
插件；网关不直调插件能力，对插件调用的超时覆盖与重试由 ``RetryGuardAdvisor``
在服务与插件之间收口。禁用、组装失败与服务异常都收口成 abstain，不向调用方
插件抛异常（docs/04 降级表）。
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final, Protocol

from contracts import (
    Advisor,
    AdvisorGateway,
    AdvisorRequest,
    AdvisorResponse,
    AdvisorStatus,
    Clock,
    EventType,
    Logger,
    RunContext,
)
from contracts.errors import ContractError
from core.advisor.config import AdvisorConfig, resolve_config
from core.advisor.evidence import (
    AssemblerServices,
    Cv2ScreenshotEncoder,
    EvidenceAssembler,
    EvidenceAssemblerLike,
)
from core.advisor.prompt import render_prompt, resolve_prompt_version
from core.api.store import all_settings
from core.events.evidence import EvidenceService
from core.plugins.errors import WorkerTimeoutError
from core.plugins.registry import PluginRegistry
from storage.repositories.events import EventLog
from storage.repositories.job_runs import JobRunRecord
from storage.repositories.job_templates import JobTemplateRepository

_MAX_ATTEMPTS: Final = 2
_RETRYABLE_ERRORS: Final = (WorkerTimeoutError, TimeoutError, OSError)


class AdvisorUnavailableError(Exception):
    """Advisor 插件重试耗尽仍不可用；由 AdvisorService 的降级路径收口成 abstain。"""


class AdvisorServiceLike(Protocol):
    """AdvisorService 的卡面签名；实现落地前由测试替身注入。"""

    def advise(
        self,
        request: AdvisorRequest,
        *,
        run_id: str | None = None,
        cache_key: str | None = None,
    ) -> AdvisorResponse:
        """执行一次建议调用：预算、缓存、校验、审计与事件都由实现收口。"""
        ...


ServiceProvider = Callable[[sqlite3.Connection, Clock, AdvisorConfig, Advisor], AdvisorServiceLike]
AdvisorFactory = Callable[[JobRunRecord], AdvisorGateway | None]


class RetryGuardAdvisor:
    """服务与插件之间的守卫：按请求 deadline_ms 覆盖单次超时，可重试失败重试一次。"""

    def __init__(self, plugin: Advisor) -> None:
        self._plugin = plugin

    def advise(self, ctx: RunContext, request: AdvisorRequest) -> AdvisorResponse:
        """contracts.Advisor：重试耗尽抛 AdvisorUnavailableError，其余形态原样返回。"""
        # 下发给插件上下文一律摘掉 advisor 网关：同一插件既当调用方又当 Advisor
        # 会经网关递归回调自身（docs/05 Advisor 网关）。
        plugin_ctx = replace(ctx, advisor=None)
        for attempt in range(_MAX_ATTEMPTS):
            exhausted = attempt == _MAX_ATTEMPTS - 1
            try:
                response = self._plugin.advise(plugin_ctx, request)
            except _RETRYABLE_ERRORS as error:
                if exhausted:
                    raise AdvisorUnavailableError(
                        f"advisor 插件网络类失败，重试耗尽：{type(error).__name__}"
                    ) from error
                continue
            if not _retryable_response(response):
                return response
            if exhausted:
                raise AdvisorUnavailableError("advisor 插件返回可重试错误，重试耗尽")
        raise AdvisorUnavailableError("advisor 重试循环意外退出")


def _retryable_response(response: AdvisorResponse) -> bool:
    """error 形态里可重试的两类：服务端 5xx 与显式 retryable 标记（docs/04 预算表）。"""
    if response.status is not AdvisorStatus.ERROR:
        return False
    result = response.result
    if not isinstance(result, Mapping):
        return False
    status = result.get("http_status")
    if isinstance(status, int) and not isinstance(status, bool) and 500 <= status <= 599:
        return True
    return result.get("retryable") is True


@dataclass(frozen=True, slots=True)
class GatewayDeps:
    """一次运行的网关协作件：服务、配置、settings 快照、组装器与事件出口。"""

    service: AdvisorServiceLike
    config: AdvisorConfig
    settings: Mapping[str, Any]
    run_id: str
    plugin_id: str
    assembler: EvidenceAssemblerLike
    events: EventLog
    clock: Clock
    log: Logger


class AdvisorRunGateway:
    """AdvisorGateway 的实现；一个实例只服务一次运行。"""

    def __init__(self, deps: GatewayDeps) -> None:
        self._deps = deps

    def advise(self, request: AdvisorRequest) -> AdvisorResponse:
        """AdvisorGateway：禁用与一切失败都返回 abstain，不向调用方抛异常。"""
        if not (self._deps.config.enabled and self._deps.config.configured):
            self._record_disabled(request.kind)
            return _abstain(request.call_id)
        try:
            return self._advise_enabled(request)
        except Exception as error:
            self._deps.log.error(
                {
                    "event": "advisor.gateway_error",
                    "run_id": self._deps.run_id,
                    "error": type(error).__name__,
                }
            )
            return _abstain(request.call_id)

    def _advise_enabled(self, request: AdvisorRequest) -> AdvisorResponse:
        call_id = request.call_id or uuid.uuid4().hex
        version = resolve_prompt_version(self._deps.settings, self._deps.log)
        prompt = render_prompt(version, request)
        assembled = self._deps.assembler.assemble(
            self._deps.run_id, call_id, request.context, prompt
        )
        filled = replace(
            request,
            call_id=call_id,
            schema_version=1,
            job_run_id=self._deps.run_id,
            plugin_id=self._deps.plugin_id,
            deadline_ms=self._deps.config.timeout_ms,
            evidence=assembled.paths,
            context=assembled.context,
        )
        return self._deps.service.advise(
            filled, run_id=self._deps.run_id, cache_key=assembled.cache_key
        )

    def _record_disabled(self, purpose: str) -> None:
        """禁用或未配置仍被调用时按 docs/04 降级表记 advisor.disabled。"""
        fields: dict[str, Any] = {
            "run_id": self._deps.run_id,
            "purpose": purpose,
            "reason": "disabled_or_unconfigured",
        }
        self._deps.log.warn({"event": "advisor.disabled", **fields})
        self._deps.events.append_run(
            self._deps.run_id,
            EventType.ADVISOR_DISABLED,
            fields,
            at=self._deps.clock.utc_now(),
        )


def _abstain(call_id: str) -> AdvisorResponse:
    """建议缺席的统一形态：置信度 0、空结果，call_id 回带请求原值。"""
    return AdvisorResponse(status=AdvisorStatus.ABSTAIN, confidence=0.0, result={}, call_id=call_id)


@dataclass(frozen=True, slots=True)
class AdvisorFactoryDeps:
    """网关注入的装配依赖；service_provider 由装配点提供（A3 未落地前替身注入）。"""

    connection: sqlite3.Connection
    clock: Clock
    registry: PluginRegistry
    templates: JobTemplateRepository
    evidence: EvidenceService
    events: EventLog
    data_root: Path
    log: Logger
    service_provider: ServiceProvider


def build_advisor_factory(deps: AdvisorFactoryDeps) -> AdvisorFactory:
    """构造按运行注入网关的工厂；未启用、未配置、无插件或配置非法都不注入。

    settings 快照在装配时读取一次，配置中途变化从下一运行生效。
    """
    settings = all_settings(deps.connection)
    config = _resolved_config(deps, settings)
    plugin_id = _advisor_plugin_id(deps) if config is not None else None
    if config is None or plugin_id is None:
        return _no_advisor
    guarded = RetryGuardAdvisor(deps.registry.advisor(plugin_id))
    service = deps.service_provider(deps.connection, deps.clock, config, guarded)
    encoder = Cv2ScreenshotEncoder()
    log = deps.log

    def factory(run: JobRunRecord) -> AdvisorGateway | None:
        """按运行绑定 run_id 与来源插件，产出当次运行可用的网关。"""
        template = deps.templates.get(run.template_id)
        assembler = EvidenceAssembler(
            AssemblerServices(
                evidence=deps.evidence,
                events=deps.events,
                evidence_dir=deps.data_root / "evidence" / run.id,
                encoder=encoder,
                log=log,
            )
        )
        return AdvisorRunGateway(
            GatewayDeps(
                service=service,
                config=config,
                settings=settings,
                run_id=run.id,
                plugin_id="" if template is None else template.plugin_id,
                assembler=assembler,
                events=deps.events,
                clock=deps.clock,
                log=log,
            )
        )

    return factory


def _no_advisor(run: JobRunRecord) -> AdvisorGateway | None:
    """advisor 缺席的工厂形态：上下文 advisor 保持 None，调用方按缺席处理。"""
    return None


def _resolved_config(deps: AdvisorFactoryDeps, settings: Mapping[str, Any]) -> AdvisorConfig | None:
    """解析生效配置；非法配置按旁路收口成不注入，不让运行失败（docs/04 降级表）。"""
    try:
        config = resolve_config(settings)
    except ContractError as error:
        deps.log.warn({"event": "advisor.config_invalid", "error": type(error).__name__})
        return None
    if not (config.enabled and config.configured):
        return None
    return config


def _advisor_plugin_id(deps: AdvisorFactoryDeps) -> str | None:
    """唯一声明 advisor 能力的插件 id；零个 None，多个取字典序第一个并 WARN。"""
    declared = [
        plugin_id
        for plugin_id in deps.registry.plugin_ids()
        if deps.registry.get(plugin_id).advisor is not None
    ]
    if not declared:
        return None
    if len(declared) > 1:
        deps.log.warn(
            {
                "event": "advisor.plugin_ambiguous",
                "chosen": declared[0],
                "candidates": list(declared),
            }
        )
    return declared[0]


__all__ = [
    "AdvisorFactory",
    "AdvisorFactoryDeps",
    "AdvisorRunGateway",
    "AdvisorServiceLike",
    "AdvisorUnavailableError",
    "GatewayDeps",
    "RetryGuardAdvisor",
    "build_advisor_factory",
]
