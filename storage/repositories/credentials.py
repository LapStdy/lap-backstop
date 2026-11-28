"""凭据判定与出口投影：哪些键算凭据的唯一真源（docs/05 密钥行）。

值的真源是 settings 表与两张 config JSON 列；本模块回答的是「出口该不该
带出某个键」。判定有三条通道，任一命中即凭据，取 fail-closed（宁掩不漏）：
语义清单（五个 settings 键）、键名规则（整段命中，防 key/tokenizer 这类
子串误伤）、schema 的 ``writeOnly: true`` 声明（``writeOnly: false`` 不能
取消名字规则命中）。

三个投影只改出口形态，不改库内值与运行装配：读取应答走 ``mask_null``，
导出与配置导出走 ``strip_keys``，PUT 回写走 ``restore_masked``。schema
缺失、为空或损坏按「无声明」处理，只按名字与语义清单判定，不让出口报错。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from itertools import pairwise
from typing import Any

# settings 的语义凭据键：值形态无法由键名推出——notify.url 存的是 ntfy 主题
# 地址（知道主题即可收发），notify.heartbeat_url 是外部监控的 ping 地址
# （知道即可伪造或打断心跳），与 token、webhook 同等对待。
SECRET_SETTING_KEYS: frozenset[str] = frozenset(
    {"api.token", "notify.token", "notify.webhook", "notify.url", "notify.heartbeat_url"}
)

# 键名规则的整段命中集合；段按非字母数字与驼峰边界切开后整段比对，
# 避免 key、keys、keyword、tokenizer、secretary 这类子串误伤。
_CREDENTIAL_SEGMENTS: frozenset[str] = frozenset(
    {
        "token",
        "secret",
        "password",
        "passwd",
        "credential",
        "credentials",
        "authorization",
        "webhook",
    }
)

# 相邻两段拼接命中：api_key 这类跨词组合无法用整段集合表达。
_CREDENTIAL_PAIRS: frozenset[str] = frozenset(
    {
        "api_key",
        "access_key",
        "private_key",
        "secret_key",
        "api_token",
        "access_token",
        "auth_token",
        "bearer_token",
    }
)

# 驼峰边界：小写字母或数字后跟大写字母处切开（openaiApiKey → openai Api Key）。
_CAMEL_BOUNDARY = re.compile(r"([a-z0-9])([A-Z])")
_NON_WORD = re.compile(r"[^a-z0-9]+")


def is_credential_key(key: str, schema: Mapping[str, Any] | None = None) -> bool:
    """单个键是否凭据：语义清单、键名规则或该键所在 schema 节点的 writeOnly 声明。

    Args:
        key: 键名；settings 用全名（如 ``plugin.api_key``），嵌套 payload 用
            该层键名。
        schema: 该键所在对象节点对应的 schema 节点；None 表示无声明。

    Returns:
        命中任一通道返回 True；schema 缺失或损坏只降级 writeOnly 通道。
    """
    if key in SECRET_SETTING_KEYS or _name_matches(key):
        return True
    declared = _declared_schema(schema, key)
    return declared is not None and declared.get("writeOnly") is True


def mask_null(
    payload: Mapping[str, Any], schema: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """读取应答投影：命中键的值置 None、键名保留；嵌套与数组逐层同判。

    非命中部分的键序、类型与数组长度不变；命中的复合值整体置 None，不再
    向下递归。
    """
    return _mask_mapping(payload, schema)


def strip_keys(
    payload: Mapping[str, Any], schema: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """导出投影：命中键整键剔除（docs/04-契约-接口.md：凭据键不入包）。"""
    return _strip_mapping(payload, schema)


def restore_masked(
    payload: Mapping[str, Any],
    previous: Mapping[str, Any] | None,
    schema: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """回写投影：命中键的 null 占位按库内同路径旧值还原，无旧值则剔除该键。

    显式给出的非 null 新值照常覆盖；非命中键（含显式 null）原样保留，
    保存边界的整份替换语义不变。
    """
    return _restore_mapping(payload, previous, schema)


def _mask_mapping(payload: Mapping[str, Any], schema: Mapping[str, Any] | None) -> dict[str, Any]:
    """对象节点：命中键值置 None，其余按键下探（子 schema 随行）。"""
    return {
        key: None
        if is_credential_key(key, schema)
        else _mask_value(value, _declared_schema(schema, key))
        for key, value in payload.items()
    }


def _mask_value(value: Any, schema: Mapping[str, Any] | None) -> Any:
    """值节点：容器逐层投影，标量原样。"""
    if isinstance(value, dict):
        return _mask_mapping(value, schema)
    if isinstance(value, list):
        return [_mask_value(item, _items_schema(schema)) for item in value]
    return value


def _strip_mapping(payload: Mapping[str, Any], schema: Mapping[str, Any] | None) -> dict[str, Any]:
    """对象节点：命中键整键剔除，其余按键下探。"""
    return {
        key: _strip_value(value, _declared_schema(schema, key))
        for key, value in payload.items()
        if not is_credential_key(key, schema)
    }


def _strip_value(value: Any, schema: Mapping[str, Any] | None) -> Any:
    """值节点：容器逐层剔除，标量原样。"""
    if isinstance(value, dict):
        return _strip_mapping(value, schema)
    if isinstance(value, list):
        return [_strip_value(item, _items_schema(schema)) for item in value]
    return value


def _restore_mapping(
    payload: Mapping[str, Any],
    previous: Mapping[str, Any] | None,
    schema: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """命中键：null 还原旧值（没有则不落 null）；其余按键递归还原。"""
    previous_map = previous if isinstance(previous, Mapping) else None
    restored: dict[str, Any] = {}
    for key, value in payload.items():
        if is_credential_key(key, schema):
            if value is not None:
                restored[key] = value
            elif previous_map is not None and key in previous_map:
                restored[key] = previous_map[key]
        else:
            child_previous = previous_map.get(key) if previous_map is not None else None
            restored[key] = _restore_value(value, child_previous, _declared_schema(schema, key))
    return restored


def _restore_value(value: Any, previous: Any, schema: Mapping[str, Any] | None) -> Any:
    """值节点：容器逐层还原（数组按位对齐旧值），标量原样。"""
    if isinstance(value, dict):
        return _restore_mapping(value, previous, schema)
    if isinstance(value, list):
        previous_items = previous if isinstance(previous, list) else []
        items = _items_schema(schema)
        return [
            _restore_value(
                item, previous_items[index] if index < len(previous_items) else None, items
            )
            for index, item in enumerate(value)
        ]
    return value


def _declared_schema(schema: Mapping[str, Any] | None, key: str) -> Mapping[str, Any] | None:
    """key 在本对象节点 schema.properties 下的声明；无声明或形态不符返回 None。"""
    if not isinstance(schema, Mapping):
        return None
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return None
    declared = properties.get(key)
    return declared if isinstance(declared, Mapping) else None


def _items_schema(schema: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """数组元素的 schema 声明；无声明或形态不符返回 None。"""
    if not isinstance(schema, Mapping):
        return None
    items = schema.get("items")
    return items if isinstance(items, Mapping) else None


def _name_matches(key: str) -> bool:
    """键名规则：任一段整段命中，或相邻两段拼接命中。"""
    segments = _segments(key)
    if any(segment in _CREDENTIAL_SEGMENTS for segment in segments):
        return True
    return any(f"{left}_{right}" in _CREDENTIAL_PAIRS for left, right in pairwise(segments))


def _segments(key: str) -> list[str]:
    """键名切段：先标驼峰边界，再按非字母数字切，空段丢弃，统一小写。"""
    spaced = _CAMEL_BOUNDARY.sub(r"\1 \2", key)
    return [segment for segment in _NON_WORD.split(spaced.lower()) if segment]


__all__ = [
    "SECRET_SETTING_KEYS",
    "is_credential_key",
    "mask_null",
    "restore_masked",
    "strip_keys",
]
