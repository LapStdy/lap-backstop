"""插件配置的 schema 校验：docs/05 关键字子集，不引入第三方依赖。

校验只覆盖 schema 声明的约束；不认识的关键字一律忽略，schema 缺失、为空或
不含受支持关键字也直接放行——缺 schema 不该挡住保存。unknown 键是否拒绝由
调用方通过 ``reject_unknown_keys`` 决定，保存边界缺省不拒绝，保住「未知字段
原样回写」的前向兼容口径。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final, TypeGuard

# JSON Schema 的 type 名与 Python 判定对应；未认识的 type 名不拦（宽松前向兼容）。
_KNOWN_TYPES: Final[frozenset[str]] = frozenset(
    {"object", "array", "string", "integer", "number", "boolean", "null"}
)


def validate_config(
    value: object,
    schema: Mapping[str, Any] | None,
    *,
    reject_unknown_keys: bool = False,
) -> list[str]:
    """按插件配置 schema 校验一个 JSON 值。

    Args:
        value: 已解析的 JSON 值（通常是配置 payload）。
        schema: 插件配置 JSON Schema；None 或空 schema 直接放行。
        reject_unknown_keys: 为真时按 ``additionalProperties: false`` 拒绝
            未声明键；保存边界缺省为假。

    Returns:
        「字段路径 + 一句话原因」列表，按 schema 声明顺序；空列表表示通过。
    """
    if not isinstance(schema, Mapping):
        return []
    validator = _Validator(reject_unknown_keys)
    validator.visit(value, schema, "")
    return validator.errors


class _Validator:
    """单份 schema 的递归校验；违规按节点累积进 errors。"""

    def __init__(self, reject_unknown_keys: bool) -> None:
        self._reject_unknown_keys = reject_unknown_keys
        self.errors: list[str] = []

    def visit(self, value: object, schema: Mapping[str, Any], path: str) -> None:
        """校验一个节点：类型不过就停在该节点，其余关键字逐个核对。"""
        if not self._check_type(value, schema, path):
            return
        self._check_enum(value, schema, path)
        self._check_bounds(value, schema, path)
        self._check_pattern(value, schema, path)
        self._check_object(value, schema, path)
        self._check_items(value, schema, path)

    def _check_type(self, value: object, schema: Mapping[str, Any], path: str) -> bool:
        """type 关键字：声明了且不匹配时报错并让该节点跳过其余检查。"""
        expected = schema.get("type")
        if not isinstance(expected, str) or expected not in _KNOWN_TYPES:
            return True
        if _matches_type(expected, value):
            return True
        self.errors.append(_message(path, f"必须是 {expected}"))
        return False

    def _check_enum(self, value: object, schema: Mapping[str, Any], path: str) -> None:
        """enum：取值不在此列即违规；布尔与整数按 JSON 语义区分。"""
        allowed = schema.get("enum")
        if not isinstance(allowed, list):
            return
        if not any(_same_json_value(value, item) for item in allowed):
            self.errors.append(_message(path, f"取值必须是 {_display_list(allowed)} 之一"))

    def _check_bounds(self, value: object, schema: Mapping[str, Any], path: str) -> None:
        """minimum/maximum：只对数值生效，边界本身必须是数值。"""
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if _is_number(minimum) and value < minimum:
            self.errors.append(_message(path, f"不能小于 {minimum}"))
        if _is_number(maximum) and value > maximum:
            self.errors.append(_message(path, f"不能大于 {maximum}"))

    def _check_pattern(self, value: object, schema: Mapping[str, Any], path: str) -> None:
        """pattern：只对字符串生效；pattern 本身写坏按拒绝处理，不放行任何值。"""
        pattern = schema.get("pattern")
        if not isinstance(value, str) or not isinstance(pattern, str):
            return
        try:
            matched = re.search(pattern, value) is not None
        except re.error:
            self.errors.append(_message(path, f"pattern 无法编译，拒绝该值：{pattern}"))
            return
        if not matched:
            self.errors.append(_message(path, f"不满足 pattern：{pattern}"))

    def _check_object(self, value: object, schema: Mapping[str, Any], path: str) -> None:
        """object 节点：必填、声明字段递归、未知键（按开关）逐项核对。"""
        if not isinstance(value, dict):
            return
        self._check_required(value, schema, path)
        self._check_properties(value, schema, path)
        self._check_unknown_keys(value, schema, path)

    def _check_required(
        self, value: Mapping[str, Any], schema: Mapping[str, Any], path: str
    ) -> None:
        """required：每个缺失键单独报一条，路径精准到缺失键本身。"""
        required = schema.get("required")
        if not isinstance(required, list):
            return
        for key in required:
            if isinstance(key, str) and key not in value:
                self.errors.append(_message(_join(path, key), "必填字段缺失"))

    def _check_properties(
        self, value: Mapping[str, Any], schema: Mapping[str, Any], path: str
    ) -> None:
        """properties：声明过的键递归校验，子路径以点连接。"""
        properties = schema.get("properties")
        if not isinstance(properties, Mapping):
            return
        for key, child_schema in properties.items():
            if isinstance(key, str) and key in value:
                self.visit(value[key], child_schema, _join(path, key))

    def _check_unknown_keys(
        self, value: Mapping[str, Any], schema: Mapping[str, Any], path: str
    ) -> None:
        """additionalProperties: false：仅在开关打开时拒绝未声明键。"""
        if not self._reject_unknown_keys or schema.get("additionalProperties") is not False:
            return
        properties = schema.get("properties")
        declared = properties if isinstance(properties, Mapping) else {}
        for key in sorted(set(value) - set(declared)):
            self.errors.append(_message(_join(path, key), "是未知字段"))

    def _check_items(self, value: object, schema: Mapping[str, Any], path: str) -> None:
        """items：数组逐元素递归，子路径以 [序号] 连接。"""
        items = schema.get("items")
        if not isinstance(value, list) or not isinstance(items, Mapping):
            return
        for index, item in enumerate(value):
            self.visit(item, items, f"{path}[{index}]")


def _matches_type(expected: str, value: object) -> bool:
    """单个 type 名的判定；boolean 先于 integer 判，bool 是 int 的子类。"""
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    return value is None


def _same_json_value(left: object, right: object) -> bool:
    """JSON 值相等：布尔与整数分属不同类型，不按 Python 的 True == 1 处理。"""
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    return left == right


def _is_number(value: object) -> TypeGuard[int | float]:
    """schema 里的数值边界；布尔不算数。"""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _display_list(values: list[Any]) -> str:
    """枚举取值的人话列表：字符串原样，其余按字面量。"""
    return "、".join(item if isinstance(item, str) else repr(item) for item in values)


def _join(path: str, key: str) -> str:
    """子字段路径：根下直接用键名，嵌套用点连接。"""
    return key if not path else f"{path}.{key}"


def _message(path: str, reason: str) -> str:
    """一条违规：根节点只留原因，其余带字段路径。"""
    return reason if not path else f"{path} {reason}"


__all__ = ["validate_config"]
