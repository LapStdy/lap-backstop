"""Advisor 服务：预算、缓存、并发槽、校验、审计与事件的内核编排。

调用按序收口：关闭即缺席、预算先于缓存、命中不计费、全局单并发槽、非法
响应拒绝、真实调用必落审计；缺席四路径一律弃权且不抛异常（docs/08-行为-AI介入.md 降级一节）。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from contracts import (
    Advisor,
    AdvisorRequest,
    AdvisorResponse,
    AdvisorStatus,
    Clock,
    EventType,
    RunContext,
)
from core.advisor.audit import Attempt, Invocation, call_row
from core.advisor.budget import BudgetExhaustion, check_budget
from core.advisor.cache import ResponseCache, build_cache_key
from core.advisor.config import AdvisorConfig
from core.advisor.schemas import validate_response
from core.logging import NullLogger
from storage.db.transaction import transaction
from storage.defaults import default
from storage.repositories.advisor_calls import AdvisorCallRepository, AdvisorCallRow
from storage.repositories.events import EventLog

_LOGGER = logging.getLogger(__name__)
_TIMEZONE_KEY: Final[str] = "scheduler.timezone"
_STREAK_WARN_AT: Final[int] = 3


@dataclass
class _SharedRuntime:
    """进程级共享运行时（A5 每请求建实例）；字段只在并发槽 ``_SLOT`` 内读写。"""

    cache: ResponseCache
    cache_ttl_hours: int
    degradation_streak: int = 0


_SLOT: Final[threading.Lock] = threading.Lock()
_SHARED: _SharedRuntime | None = None


def _shared(config: AdvisorConfig) -> _SharedRuntime:
    """取进程级运行时；TTL 与当前配置不符时整仓重建（设置变更即时生效）。"""
    global _SHARED
    if _SHARED is None or _SHARED.cache_ttl_hours != config.cache_ttl_hours:
        _SHARED = _SharedRuntime(
            cache=ResponseCache(ttl=timedelta(hours=config.cache_ttl_hours)),
            cache_ttl_hours=config.cache_ttl_hours,
        )
    return _SHARED


def reset_shared_runtime() -> None:
    """丢弃进程级缓存与降级连击；测试隔离收口点，生产路径不调用。"""
    global _SHARED
    _SHARED = None


@dataclass(frozen=True, slots=True)
class _NeverCancelled:
    """建议调用不响应运行取消：建议缺席与否不影响作业主路径（docs/08-行为-AI介入.md）。"""

    def is_cancelled(self) -> bool:
        return False


class AdvisorService:
    """内核侧建议编排；对外一律返回契约响应，缺席路径不抛异常。

    并发槽与缓存、降级计数都是进程级共享（模块级 ``_SLOT`` 与 ``_SHARED``），
    每请求新建实例的接线方式（A5）共享同一份运行时；槽覆盖从预算核对到
    审计落盘的全程，各实例自带的连接访问因此严格串行（docs/08-行为-AI介入.md 预算与缓存）。
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        clock: Clock,
        config: AdvisorConfig,
        advisor: Advisor,
    ) -> None:
        self._connection = connection
        self._clock = clock
        self._config = config
        self._advisor = advisor
        self._calls = AdvisorCallRepository(connection)
        self._events = EventLog(connection)

    def advise(
        self,
        request: AdvisorRequest,
        *,
        run_id: str | None = None,
        cache_key: str | None = None,
    ) -> AdvisorResponse:
        """请求一次建议，返回契约响应；缺席四路径返回弃权响应。

        Args:
            request: 契约请求，kind 决定校验 schema，call_id 必须在响应中回带。
            run_id: 运行归属；None 时事件跳过并记 WARN，审计行 run_id 存 NULL。
            cache_key: 缓存键的首段（如截图 sha256）；缺省用 evidence 摘要。

        Returns:
            采纳时返回 Advisor 的响应；关闭、预算、锁超时、被拒或降级一律弃权。
        """
        timeout = max(request.deadline_ms, 0) / 1000
        if not _SLOT.acquire(timeout=timeout):
            return self._slot_timeout(request, run_id)
        try:
            return self._advise_locked(request, run_id, cache_key)
        finally:
            _SLOT.release()

    def _advise_locked(
        self,
        request: AdvisorRequest,
        run_id: str | None,
        cache_key: str | None,
    ) -> AdvisorResponse:
        """持槽后的主流程：关闭 → 预算 → 缓存 → 调用 → 校验 → 收口。"""
        attempt = Attempt(request=request, run_id=run_id, at=self._clock.utc_now(), invocation=None)
        if not self._config.enabled or not self._config.configured:
            return self._absent_disabled(attempt)
        exhaustion = check_budget(
            self._calls, self._config, run_id=run_id, day_window=self._day_window(attempt.at)
        )
        if exhaustion is not None:
            return self._absent_budget(attempt, exhaustion)
        runtime = _shared(self._config)
        key = build_cache_key(request, cache_key)
        cached = runtime.cache.get(key, now=attempt.at)
        if cached is not None:
            return replace(cached, call_id=request.call_id)
        self._persist(attempt, None, ((EventType.ADVISOR_REQUESTED, _requested_payload(attempt)),))
        attempt = replace(attempt, invocation=self._invoke(request, run_id))
        invocation = attempt.invocation
        if invocation is None or invocation.response is None:
            reason = invocation.error_type if invocation is not None else None
            return self._degraded(attempt, reason=reason or "AdvisorError")
        rejection = validate_response(
            request, invocation.response, forbidden_regions=self._config.forbidden_regions
        )
        if rejection is not None:
            return self._rejected(attempt, reason=rejection)
        if invocation.response.status == AdvisorStatus.ERROR:
            return self._degraded(attempt, reason=_error_reason(invocation.response))
        return self._adopted(attempt, key)

    def _invoke(self, request: AdvisorRequest, run_id: str | None) -> Invocation:
        """调用注入的 Advisor 实现：异常折成类型名，耗时用单调钟计量。"""
        started = self._clock.monotonic()
        try:
            response = self._advisor.advise(_plugin_context(self._clock, request, run_id), request)
        except Exception as error:
            return Invocation(
                response=None,
                duration_ms=_elapsed_ms(started, self._clock),
                error_type=type(error).__name__,
            )
        return Invocation(
            response=response, duration_ms=_elapsed_ms(started, self._clock), error_type=None
        )

    def _absent_disabled(self, attempt: Attempt) -> AdvisorResponse:
        """关闭或缺三要素：不调用、不占预算、不落审计，记 advisor.disabled。"""
        reason = "disabled" if not self._config.enabled else "unconfigured"
        self._persist(
            attempt, None, ((EventType.ADVISOR_DISABLED, _reason_payload(attempt, reason)),)
        )
        return _abstain(attempt.request)

    def _absent_budget(self, attempt: Attempt, exhaustion: BudgetExhaustion) -> AdvisorResponse:
        """预算用尽：不调用、不落审计，记 advisor.budget_exhausted。"""
        payload: dict[str, object] = {
            "run_id": attempt.run_id,
            "scope": exhaustion.scope,
            "limit": exhaustion.limit,
        }
        self._persist(attempt, None, ((EventType.ADVISOR_BUDGET_EXHAUSTED, payload),))
        return _abstain(attempt.request)

    def _slot_timeout(self, request: AdvisorRequest, run_id: str | None) -> AdvisorResponse:
        """等槽超时：未发生调用，只记 degraded，不落审计、不计降级连击。"""
        attempt = Attempt(request=request, run_id=run_id, at=self._clock.utc_now(), invocation=None)
        self._persist(
            attempt,
            None,
            ((EventType.ADVISOR_DEGRADED, _reason_payload(attempt, "slot_wait_timeout")),),
        )
        return _abstain(request)

    def _degraded(self, attempt: Attempt, *, reason: str) -> AdvisorResponse:
        """异常或 error 形态：弃权、落审计行、记 degraded 并累计降级连击。"""
        row = call_row(attempt, self._config, adopted=False, degrade_reason=reason)
        self._persist(
            attempt, row, ((EventType.ADVISOR_DEGRADED, _reason_payload(attempt, reason)),)
        )
        self._count_degradation(reason)
        return _abstain(attempt.request)

    def _rejected(self, attempt: Attempt, *, reason: str) -> AdvisorResponse:
        """校验拒绝：丢弃响应、弃权、落审计行、记 rejected，不重试。"""
        row = call_row(attempt, self._config, adopted=False, degrade_reason=reason)
        self._persist(
            attempt, row, ((EventType.ADVISOR_REJECTED, _reason_payload(attempt, reason)),)
        )
        return _abstain(attempt.request)

    def _adopted(self, attempt: Attempt, cache_key: str) -> AdvisorResponse:
        """采纳：落审计行、记 responded、缓存响应并清零降级连击。"""
        invocation = attempt.invocation
        if invocation is None or invocation.response is None:
            return _abstain(attempt.request)
        row = call_row(attempt, self._config, adopted=True, degrade_reason=None)
        written = self._persist(
            attempt, row, ((EventType.ADVISOR_RESPONDED, _responded_payload(attempt)),)
        )
        runtime = _shared(self._config)
        runtime.degradation_streak = 0
        if not written:
            # 审计是每次真实调用的硬约束：落不了账按缺席收口，不返回无账响应。
            return _abstain(attempt.request)
        runtime.cache.put(cache_key, invocation.response, now=attempt.at)
        return invocation.response

    def _persist(
        self,
        attempt: Attempt,
        row: AdvisorCallRow | None,
        events: tuple[tuple[EventType, Mapping[str, object]], ...],
    ) -> bool:
        """审计行与事件在同一事务落盘；写失败记 ERROR，由调用方按缺席收口。"""
        try:
            with transaction(self._connection):
                if row is not None:
                    self._calls.insert(row)
                for event_type, payload in events:
                    self._write_event(attempt, event_type, payload)
        except sqlite3.Error:
            _LOGGER.error(
                "advisor.persist_failed event=%s run_id=%s purpose=%s",
                _event_names(events),
                attempt.run_id,
                attempt.request.kind,
                exc_info=True,
            )
            return False
        return True

    def _write_event(
        self, attempt: Attempt, event_type: EventType, payload: Mapping[str, object]
    ) -> None:
        """运行作用域事件写入 run_events；无运行上下文跳过并记 WARN。"""
        if attempt.run_id is None:
            _LOGGER.warning(
                "advisor.event_skipped event=%s reason=no_run_context", event_type.value
            )
            return
        self._events.append_run(attempt.run_id, event_type, payload, at=attempt.at)

    def _count_degradation(self, reason: str) -> None:
        """连续降级计数（进程级）：第 3 次记一次 WARN，采纳成功后清零。"""
        runtime = _shared(self._config)
        runtime.degradation_streak += 1
        if runtime.degradation_streak == _STREAK_WARN_AT:
            _LOGGER.warning(
                "advisor.degraded_streak consecutive=%d last_reason=%s",
                runtime.degradation_streak,
                reason,
            )

    def _day_window(self, now: datetime) -> tuple[datetime, datetime]:
        """当前自然日的 UTC 起止；日界按 settings 的 scheduler.timezone 换算。"""
        local = now.astimezone(self._zone())
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, start + timedelta(days=1)

    def _zone(self) -> ZoneInfo:
        """日界时区：settings 的 scheduler.timezone 优先，缺省回落 defaults.toml。"""
        name = self._setting_timezone() or str(default("scheduler", "timezone"))
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            return ZoneInfo(str(default("scheduler", "timezone")))

    def _setting_timezone(self) -> str | None:
        """settings 表里的时区名；缺行、坏值或读库失败返回 None。"""
        try:
            row = self._connection.execute(
                "SELECT value FROM settings WHERE key = ?", (_TIMEZONE_KEY,)
            ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        try:
            value = json.loads(str(row["value"]))
        except ValueError:
            return None
        return value if isinstance(value, str) and value else None


def _plugin_context(clock: Clock, request: AdvisorRequest, run_id: str | None) -> RunContext:
    """能力调用的最小运行上下文：只满足协议签名，Advisor 不经它写文件。"""
    return RunContext(
        run_id=run_id or request.job_run_id or "advisor:kernel",
        attempt=0,
        template_id="",
        plugin_id=request.plugin_id,
        environment_id="",
        config={},
        work_dir=Path("."),
        evidence_dir=Path("."),
        deadline_at=clock.utc_now() + timedelta(milliseconds=request.deadline_ms),
        cancel=_NeverCancelled(),
        clock=clock,
        secrets={},
        log=NullLogger(),
        emit=_no_emit,
        record_evidence=_no_record,
    )


def _abstain(request: AdvisorRequest) -> AdvisorResponse:
    """缺席四路径的统一响应：弃权、零置信、空结果、回带请求 call_id。"""
    return AdvisorResponse(
        status=AdvisorStatus.ABSTAIN, confidence=0.0, result={}, call_id=request.call_id
    )


def _error_reason(response: AdvisorResponse) -> str:
    """error 形态的降级原因：取响应自报的 reason，缺省记 advisor_error。"""
    reason = response.result.get("reason")
    return reason if isinstance(reason, str) and reason else "advisor_error"


def _requested_payload(attempt: Attempt) -> dict[str, object]:
    """advisor.requested 载荷：run_id、purpose 与请求预算。"""
    return {
        "run_id": attempt.run_id,
        "purpose": attempt.request.kind,
        "budget": dict(attempt.request.budget),
    }


def _responded_payload(attempt: Attempt) -> dict[str, object]:
    """advisor.responded 载荷：run_id、purpose、status、confidence 与耗时。"""
    invocation = attempt.invocation
    response = invocation.response if invocation is not None else None
    return {
        "run_id": attempt.run_id,
        "purpose": attempt.request.kind,
        "status": str(response.status) if response is not None else "abstain",
        "confidence": response.confidence if response is not None else 0.0,
        "duration_ms": invocation.duration_ms if invocation is not None else 0,
    }


def _reason_payload(attempt: Attempt, reason: str) -> dict[str, object]:
    """rejected/degraded/disabled 共用的载荷：run_id、purpose 与原因。"""
    return {"run_id": attempt.run_id, "purpose": attempt.request.kind, "reason": reason}


def _event_names(events: tuple[tuple[EventType, Mapping[str, object]], ...]) -> str:
    """一次落盘批次涉及的事件名，供失败日志检索。"""
    return "、".join(event_type.value for event_type, _payload in events)


def _elapsed_ms(started: float, clock: Clock) -> int:
    """单调钟耗时（毫秒）。"""
    return int((clock.monotonic() - started) * 1000)


def _no_emit(event: str, payload: Mapping[str, Any]) -> None:
    """能力上下文的事件出口：内核编排已经负责落盘，这里不再转发。"""
    return None


def _no_record(kind: str, path: Path, sha256: str) -> str:
    """能力上下文的证据出口：Advisor 只读证据，无证据写入。"""
    return ""


__all__ = ["AdvisorService", "reset_shared_runtime"]
