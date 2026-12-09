"""worker 子进程协议：行分隔 JSON 消息与 RunContext 载荷。

唯一真源是 ADR 0010。内核与 worker 只交换 JSON，不共享内存；协议常量、消息编解码
在这里，契约类型的编解码在 ``core/plugins/rpc_types.py``。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from contracts import PLUGIN_EVENTS, EventType, RunContext
from core.plugins.errors import WorkerPayloadError, WorkerUnparsableLineError

PROTOCOL_VERSION: Final = 1

CALL: Final = "call"
RESULT: Final = "result"
CALLBACK: Final = "callback"
CALLBACK_RESULT: Final = "callback_result"
NOTIFY: Final = "notify"
READY: Final = "ready"
FAULT: Final = "fault"
CANCEL: Final = "cancel"
SHUTDOWN: Final = "shutdown"

LOG_LEVELS: Final = frozenset({"debug", "info", "warn", "error"})


@dataclass(frozen=True, slots=True)
class ContextPayload:
    """随一次 call 下发的 RunContext 可序列化字段。"""

    run_id: str
    attempt: int
    template_id: str
    plugin_id: str
    environment_id: str
    config: Mapping[str, Any]
    work_dir: Path
    evidence_dir: Path
    deadline_at: datetime
    secrets: Mapping[str, str]
    verification_policy: Mapping[str, Any]
    # 内核声明了 Advisor 网关时为 True；worker 侧据此重建 ctx.advisor 代理。
    advisor: bool = False


def plugin_event(name: str) -> EventType:
    """插件只能写 PLUGIN_EVENTS 里的事件；其余事件由内核写（docs/04-契约-接口.md）。

    Raises:
        WorkerPayloadError: 事件名不存在或不属于插件可写集合。
    """
    try:
        event = EventType(name)
    except ValueError as error:
        raise WorkerPayloadError(f"未知事件类型：{name}") from error
    if event not in PLUGIN_EVENTS:
        raise WorkerPayloadError(f"插件不能写内核事件：{name}")
    return event


def check_plugin_payload(event: EventType, payload: Mapping[str, Any]) -> None:
    """校验插件事件载荷；run.signal 必须带非空 kind 与对象形态 payload。

    Raises:
        WorkerPayloadError: 载荷不符合 docs/04-契约-接口.md 对 run.signal 的要求。
    """
    if event is not EventType.RUN_SIGNAL:
        return
    kind = payload.get("kind")
    if not isinstance(kind, str) or not kind:
        raise WorkerPayloadError("run.signal 的 kind 必须是非空字符串")
    signal_payload = payload.get("payload", {})
    if not isinstance(signal_payload, Mapping):
        raise WorkerPayloadError("run.signal 的 payload 必须是对象")


def encode_line(message: Mapping[str, Any]) -> str:
    """把一条消息编码成单行 JSON；消息里的换行会被转义。"""
    return json.dumps(dict(message), ensure_ascii=True, separators=(",", ":"))


def decode_line(line: str) -> dict[str, Any]:
    """解码一条消息；非法 JSON、非对象、非字符串键或嵌套过深抛 ``WorkerPayloadError``。

    嵌套过深折成 ``WorkerUnparsableLineError``，通道层按「行无法解析」收尾，不再把
    解析栈溢出当成进程退出。
    """
    try:
        value = json.loads(line)
    except json.JSONDecodeError as error:
        raise WorkerPayloadError(f"协议行不是合法 JSON：{line[:120]!r}") from error
    except RecursionError as error:
        raise WorkerUnparsableLineError("协议行 JSON 嵌套过深") from error
    if not isinstance(value, dict):
        raise WorkerPayloadError("协议消息必须是 JSON 对象")
    if not all(isinstance(key, str) for key in value):
        raise WorkerPayloadError("协议消息的键必须是字符串")
    return {key: item for key, item in value.items() if isinstance(key, str)}


def encode_context(ctx: RunContext) -> dict[str, Any]:
    """把 RunContext 里可跨进程的字段编码成 JSON。"""
    return {
        "run_id": ctx.run_id,
        "attempt": ctx.attempt,
        "template_id": ctx.template_id,
        "plugin_id": ctx.plugin_id,
        "environment_id": ctx.environment_id,
        "config": dict(ctx.config),
        "work_dir": str(ctx.work_dir),
        "evidence_dir": str(ctx.evidence_dir),
        "deadline_at": ctx.deadline_at.astimezone(UTC).isoformat(),
        "secrets": dict(ctx.secrets),
        "verification_policy": dict(ctx.verification_policy),
        "advisor": ctx.advisor is not None,
    }


def decode_context(value: object) -> ContextPayload:
    """解码 RunContext 载荷；缺字段或类型不符抛 ``WorkerPayloadError``。

    ``verification_policy`` 与 ``advisor`` 是可选字段：缺省回退空映射与 False，
    兼容旧消息；出现但类型不符时抛错。
    """
    data = _mapping(value, "context")
    return ContextPayload(
        run_id=_text(data, "run_id", "context"),
        attempt=_integer(data, "attempt", "context"),
        template_id=_text(data, "template_id", "context"),
        plugin_id=_text(data, "plugin_id", "context"),
        environment_id=_text(data, "environment_id", "context"),
        config=_json_object(_required(data, "config", "context"), "context.config"),
        work_dir=Path(_text(data, "work_dir", "context")),
        evidence_dir=Path(_text(data, "evidence_dir", "context")),
        deadline_at=_required_time(data, "deadline_at", "context"),
        secrets=_text_map(_required(data, "secrets", "context"), "context.secrets"),
        verification_policy=_json_object(
            data.get("verification_policy", {}), "context.verification_policy"
        ),
        advisor=_advisor_flag(data),
    )


def _advisor_flag(data: Mapping[str, Any]) -> bool:
    flag = data.get("advisor", False)
    if not isinstance(flag, bool):
        raise WorkerPayloadError("context.advisor 应为布尔值")
    return flag


def _mapping(value: object, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise WorkerPayloadError(f"{where} 应为 JSON 对象")
    if not all(isinstance(key, str) for key in value):
        raise WorkerPayloadError(f"{where} 的键必须是字符串")
    return {key: item for key, item in value.items() if isinstance(key, str)}


def _json_object(value: object, where: str) -> Mapping[str, Any]:
    return dict(_mapping(value, where))


def _text_map(value: object, where: str) -> Mapping[str, str]:
    data = _mapping(value, where)
    result: dict[str, str] = {}
    for key, item in data.items():
        if not isinstance(item, str):
            raise WorkerPayloadError(f"{where}.{key} 应为字符串")
        result[key] = item
    return result


def _required(data: Mapping[str, Any], key: str, where: str) -> object:
    if key not in data:
        raise WorkerPayloadError(f"{where} 缺少字段 {key}")
    return data[key]


def _text(data: Mapping[str, Any], key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise WorkerPayloadError(f"{where}.{key} 应为字符串")
    return value


def _integer(data: Mapping[str, Any], key: str, where: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise WorkerPayloadError(f"{where}.{key} 应为整数")
    return value


def _required_time(data: Mapping[str, Any], key: str, where: str) -> datetime:
    value = _required(data, key, where)
    if not isinstance(value, str):
        raise WorkerPayloadError(f"{where}.{key} 应为 ISO 8601 字符串")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as error:
        raise WorkerPayloadError(f"{where}.{key} 不是合法时刻：{value!r}") from error
    if moment.tzinfo is None:
        raise WorkerPayloadError(f"{where}.{key} 必须带时区")
    return moment.astimezone(UTC)
