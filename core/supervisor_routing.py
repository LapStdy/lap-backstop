"""Supervisor 的派发路由：候选构建、占租让位与排队候选按插件降级实时取舍。

Supervisor 只保留 tick 的推进顺序与调度决策；候选构建、占租让位、降级跳过、
全部降级的错误口径与路由留痕归本模块（docs/05 多插件路由与降级、docs/09 资源
租约）。降级原因每次路由实时读取注册表，不缓存跨请求的通道状态。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from contracts import ErrorCode, Logger
from core.resources.service import LeaseService
from storage.repositories.job_runs import JobRunRecord
from storage.repositories.job_templates import JobTemplateRepository

# 一次路由最多查看的排队运行数；窗口内全是同一降级插件的运行时按现状派发队首。
ROUTE_WINDOW: Final = 8
# 全部候选插件都降级时的错误码；沿用既有插件故障约定（contracts/errors.py）。
ALL_DEGRADED_CODE: Final = ErrorCode.PLUGIN.value
ROUTE_SKIPPED_EVENT: Final = "core.route.skipped"
ROUTE_ALL_DEGRADED_EVENT: Final = "core.route.all_degraded"
# 派发预检让位占租候选的结构化日志（docs/09 资源租约）。
DISPATCH_CANDIDATE_SKIPPED_BUSY: Final = "dispatch.candidate_skipped_busy"


@dataclass(frozen=True, slots=True)
class RouteCandidate:
    """一个排队运行与其目标插件。"""

    run: JobRunRecord
    plugin_id: str


@dataclass(frozen=True, slots=True)
class RouteSkip:
    """因降级未参与本轮派发的候选。"""

    run_id: str
    plugin_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """一轮路由的结论：派发哪个候选、哪些候选被跳过、是否全部降级。"""

    chosen: RouteCandidate | None
    skipped: tuple[RouteSkip, ...]
    error_code: str | None


@dataclass(frozen=True, slots=True)
class CandidateSources:
    """构建派发候选的协作件：执行线程查重、模板解析与让位日志出口。"""

    inflight_of: Callable[[str], bool]
    templates: JobTemplateRepository
    log: Logger


def busy_environments(leases: LeaseService) -> frozenset[str] | None:
    """当前有活跃租约的资源 id 集；查询失败返回 None 表示预检不可用。

    排队候选只认领环境一个资源且容量固定为 1，有活跃租约即认租必失败
    （docs/09 资源租约）；认租仍由执行线程最终裁决，预检只决定本轮让位，
    查询失败宁可让执行器去失败，也不因预检故障饿死派发。
    """
    try:
        return frozenset(lease.resource_id for lease in leases.active())
    except sqlite3.Error:
        return None


def dispatch_candidates(
    queued: tuple[JobRunRecord, ...],
    busy: frozenset[str] | None,
    sources: CandidateSources,
) -> tuple[RouteCandidate, ...]:
    """把排队运行映射成本轮参选的候选：已有执行线程与目标被占用的运行不参选。

    已有执行线程在推进的运行不进候选：同一段派发里不重复启动一次运行（docs/07-行为-宿主与运维.md）。
    目标环境已有活跃租约的候选本轮让位并各记一条 info 日志（docs/09 资源租约）；
    busy 为 None 表示预检不可用，全部候选照旧进路由。模板缺失按空插件 id 交
    执行器按配置错误收尾。
    """
    candidates: list[RouteCandidate] = []
    for run in queued:
        if sources.inflight_of(run.id):
            continue
        template = sources.templates.get(run.template_id)
        plugin_id = template.plugin_id if template is not None else ""
        if busy is not None and template is not None and template.environment_id in busy:
            sources.log.info(
                {
                    "event": DISPATCH_CANDIDATE_SKIPPED_BUSY,
                    "run_id": run.id,
                    "environment_id": template.environment_id,
                }
            )
            continue
        candidates.append(RouteCandidate(run=run, plugin_id=plugin_id))
    return tuple(candidates)


def route_dispatch(
    candidates: tuple[RouteCandidate, ...],
    degradation_of: Callable[[str], str | None],
) -> RouteDecision:
    """按出队顺序选第一个可用插件的候选；全部降级且不止一个插件时不派发。

    Args:
        candidates: 按出队顺序排列的排队候选；空元组是合法输入，结论为不派发。
        degradation_of: 插件 id 到降级原因的实时查询；None 表示可用。

    Returns:
        RouteDecision：chosen 与 error_code 都为空表示无可派发候选；error_code
        非空表示全部降级，候选原地等待降级窗口过去；单插件降级时维持现状派发
        队首，交执行器按既有恢复路径收尾。
    """
    if not candidates:
        return RouteDecision(None, (), None)
    skips: list[RouteSkip] = []
    for candidate in candidates:
        reason = degradation_of(candidate.plugin_id)
        if reason is None:
            return RouteDecision(candidate, tuple(skips), None)
        skips.append(RouteSkip(candidate.run.id, candidate.plugin_id, reason))
    if len({candidate.plugin_id for candidate in candidates}) > 1:
        return RouteDecision(None, tuple(skips), ALL_DEGRADED_CODE)
    return RouteDecision(candidates[0], (), None)


class RouteAnnouncer:
    """路由留痕：每次决策写调试日志，降级参与情况按事件种类边沿写全局事件。

    同一种事件里同一插件的降级只报一次，插件真恢复后重新武装；跳过与全部降级
    各记各的账，全部降级后恢复一方的插件再被跳过时仍会补写跳过事件。
    """

    def __init__(
        self,
        log: Logger,
        emit_global: Callable[[str, Mapping[str, Any]], None],
        degradation_of: Callable[[str], str | None],
    ) -> None:
        self._log = log
        self._emit_global = emit_global
        self._degradation_of = degradation_of
        self._reported: dict[str, set[str]] = {}

    def record(self, decision: RouteDecision) -> None:
        """留痕一次路由决策；同一插件的降级在同种事件里只在参与集变化时补写。"""
        self._log.debug(
            {
                "event": "supervisor.route",
                "chosen_run_id": decision.chosen.run.id if decision.chosen else "",
                "skipped_run_ids": [skip.run_id for skip in decision.skipped],
                "error_code": decision.error_code or "",
            }
        )
        self._rearm(decision)
        event_name = self._event_name(decision)
        if event_name is None:
            return
        seen = self._reported.setdefault(event_name, set())
        fresh = {skip.plugin_id for skip in decision.skipped} - seen
        if not fresh:
            return
        seen |= fresh
        self._emit(event_name, decision)

    def _rearm(self, decision: RouteDecision) -> None:
        """按本轮参与情况解除已上报插件的武装；仍在降级的不解除。"""
        participants = {skip.plugin_id for skip in decision.skipped}
        for seen in self._reported.values():
            for plugin_id in sorted(seen - participants):
                if self._degradation_of(plugin_id) is None:
                    seen.discard(plugin_id)

    def _event_name(self, decision: RouteDecision) -> str | None:
        """本轮决策对应的留痕事件；无降级参与时不留事件，只留调试日志。"""
        if decision.error_code is not None:
            return ROUTE_ALL_DEGRADED_EVENT
        if decision.skipped:
            return ROUTE_SKIPPED_EVENT
        return None

    def _emit(self, event_name: str, decision: RouteDecision) -> None:
        """把参与判定与各自降级原因写成全局事件；全部降级时带约定错误码。"""
        plugins = [
            {"run_id": skip.run_id, "plugin_id": skip.plugin_id, "reason": skip.reason}
            for skip in decision.skipped
        ]
        if event_name == ROUTE_ALL_DEGRADED_EVENT:
            self._emit_global(
                event_name,
                {"plugins": plugins, "error_code": decision.error_code},
            )
            return
        chosen = decision.chosen
        if chosen is None:
            return
        self._emit_global(
            event_name,
            {
                "plugins": plugins,
                "chosen_run_id": chosen.run.id,
                "chosen_plugin_id": chosen.plugin_id,
            },
        )


__all__ = [
    "ALL_DEGRADED_CODE",
    "DISPATCH_CANDIDATE_SKIPPED_BUSY",
    "ROUTE_ALL_DEGRADED_EVENT",
    "ROUTE_SKIPPED_EVENT",
    "ROUTE_WINDOW",
    "CandidateSources",
    "RouteAnnouncer",
    "RouteCandidate",
    "RouteDecision",
    "RouteSkip",
    "busy_environments",
    "dispatch_candidates",
    "route_dispatch",
]
