"""advisor.* 配置解析：settings 表覆盖 defaults.toml，缺省关闭。

解析除域名解析结果外是纯函数：输入 settings 快照，不写库、不起线程、不持锁；
DNS 变化时非空 base_url 的公网判定可能不同。非法值统一抛 E_CONFIG_INVALID
并在 message 点名 advisor.<键>（docs/12-工程-宪法与规约.md 配置）。未配置不是非法：enabled 但
base_url/api_key/model 缺项时返回 configured=False，由调用方按 docs/08-行为-AI介入.md 降级
表记 advisor.disabled。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from contracts import ContractError, ErrorCode
from core.notify.egress import CATEGORY_LABELS, Resolver, reject_reason
from storage.defaults import default

ENABLED_KEY: Final[str] = "advisor.enabled"
BASE_URL_KEY: Final[str] = "advisor.base_url"
API_KEY: Final[str] = "advisor.api_key"
MODEL_KEY: Final[str] = "advisor.model"
TIMEOUT_KEY: Final[str] = "advisor.timeout_ms"
MAX_CALLS_PER_RUN_KEY: Final[str] = "advisor.max_calls_per_run"
MAX_CALLS_PER_DAY_KEY: Final[str] = "advisor.max_calls_per_day"
MAX_COST_PER_RUN_KEY: Final[str] = "advisor.max_cost_per_run"
MAX_COST_PER_DAY_KEY: Final[str] = "advisor.max_cost_per_day"
CONFIDENCE_KEY: Final[str] = "advisor.confidence_min"
FORBIDDEN_REGIONS_KEY: Final[str] = "advisor.forbidden_regions"
CACHE_TTL_KEY: Final[str] = "advisor.cache_ttl_hours"

# 整数键的取值下界与上界（单位见 defaults.toml 注释），越界与类型不符同样拒绝。
_INT_BOUNDS: Final[dict[str, tuple[int, int]]] = {
    TIMEOUT_KEY: (1, 120_000),
    MAX_CALLS_PER_RUN_KEY: (1, 100),
    MAX_CALLS_PER_DAY_KEY: (1, 10_000),
    CACHE_TTL_KEY: (1, 168),
}

# 浮点键的取值下界与上界：金额（元）与置信度；非有限数同样越界。
_FLOAT_BOUNDS: Final[dict[str, tuple[float, float]]] = {
    MAX_COST_PER_RUN_KEY: (0.0, 1_000.0),
    MAX_COST_PER_DAY_KEY: (0.0, 10_000.0),
    CONFIDENCE_KEY: (0.0, 1.0),
}

# 禁止区域的坐标键与下界：x/y 允许 0，w/h 必须是正数。
_REGION_FIELDS: Final[tuple[tuple[str, int], ...]] = (
    ("x", 0),
    ("y", 0),
    ("w", 1),
    ("h", 1),
)


@dataclass(frozen=True, slots=True)
class AdvisorConfig:
    """生效的 advisor 配置；configured 表示 base_url/api_key/model 三要素齐备。"""

    enabled: bool
    configured: bool
    base_url: str
    api_key: str
    model: str
    timeout_ms: int
    max_calls_per_run: int
    max_calls_per_day: int
    max_cost_per_run: float
    max_cost_per_day: float
    confidence_min: float
    forbidden_regions: tuple[tuple[int, int, int, int], ...]
    cache_ttl_hours: int


def resolve_config(
    settings: Mapping[str, Any], *, resolve: Resolver | None = None
) -> AdvisorConfig:
    """读出生效配置。

    Args:
        settings: settings 表的键值快照，advisor.* 键逐个覆盖 defaults.toml。
        resolve: 域名解析器注入点；缺省走 getaddrinfo，测试注入假解析器。

    Returns:
        各字段按默认值或 settings 解析；configured 只看三要素是否齐备，与
        enabled 无关。

    Raises:
        ContractError: 任一 advisor.* 键类型不符、越界或形态非法，或非空
            base_url 不是公网 http(s) 地址；message 点名出问题的键。
    """
    enabled = _bool(settings, ENABLED_KEY)
    base_url = _string(settings, BASE_URL_KEY)
    api_key = _string(settings, API_KEY)
    model = _string(settings, MODEL_KEY)
    _check_base_url(base_url, resolve)
    return AdvisorConfig(
        enabled=enabled,
        configured=bool(base_url) and bool(api_key) and bool(model),
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout_ms=_int(settings, TIMEOUT_KEY),
        max_calls_per_run=_int(settings, MAX_CALLS_PER_RUN_KEY),
        max_calls_per_day=_int(settings, MAX_CALLS_PER_DAY_KEY),
        max_cost_per_run=_number(settings, MAX_COST_PER_RUN_KEY),
        max_cost_per_day=_number(settings, MAX_COST_PER_DAY_KEY),
        confidence_min=_number(settings, CONFIDENCE_KEY),
        forbidden_regions=_regions(settings),
        cache_ttl_hours=_int(settings, CACHE_TTL_KEY),
    )


def _invalid(message: str) -> ContractError:
    return ContractError(ErrorCode.CONFIG_INVALID, message)


def _value(settings: Mapping[str, Any], key: str) -> Any:
    """键的生效值：settings 优先，缺省回落 defaults.toml。"""
    return settings.get(key, default("advisor", key.removeprefix("advisor.")))


def _bool(settings: Mapping[str, Any], key: str) -> bool:
    value = _value(settings, key)
    if not isinstance(value, bool):
        raise _invalid(f"{key} 必须是布尔值")
    return value


def _string(settings: Mapping[str, Any], key: str) -> str:
    value = _value(settings, key)
    if not isinstance(value, str):
        raise _invalid(f"{key} 必须是字符串")
    return value


def _int(settings: Mapping[str, Any], key: str) -> int:
    low, high = _INT_BOUNDS[key]
    value = _value(settings, key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise _invalid(f"{key} 必须是整数")
    if not low <= value <= high:
        raise _invalid(f"{key} 必须在 {low}–{high} 之间")
    return value


def _number(settings: Mapping[str, Any], key: str) -> float:
    low, high = _FLOAT_BOUNDS[key]
    value = _value(settings, key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{key} 必须是数字")
    number = float(value)
    if not low <= number <= high:
        raise _invalid(f"{key} 必须在 {low}–{high} 之间")
    return number


def _regions(settings: Mapping[str, Any]) -> tuple[tuple[int, int, int, int], ...]:
    """禁止区域清单：JSON 数组解析为内部四元组序列（docs/08-行为-AI介入.md 安全）。"""
    key = FORBIDDEN_REGIONS_KEY
    value = _value(settings, key)
    if not isinstance(value, list):
        raise _invalid(f"{key} 必须是数组")
    return tuple(_region(item, key) for item in value)


def _region(item: Any, key: str) -> tuple[int, int, int, int]:
    """单个禁止区域：{x,y,w,h} 整数像素，x/y≥0、w/h≥1；缺键或形态非法拒绝。"""
    if not isinstance(item, Mapping):
        raise _invalid(f"{key} 的每一项都必须是含 x/y/w/h 的对象")
    missing = "/".join(name for name, _ in _REGION_FIELDS if name not in item)
    if missing:
        raise _invalid(f"{key} 的每一项都必须含 x/y/w/h，缺少 {missing}")
    values: dict[str, int] = {}
    for name, low in _REGION_FIELDS:
        value = item[name]
        if isinstance(value, bool) or not isinstance(value, int):
            raise _invalid(f"{key} 的 {name} 必须是整数")
        if value < low:
            raise _invalid(f"{key} 的 {name} 不能小于 {low}")
        values[name] = value
    return (values["x"], values["y"], values["w"], values["h"])


def _check_base_url(base_url: str, resolve: Resolver | None) -> None:
    """非空 base_url 必须是公网 http(s) 地址（docs/12-工程-宪法与规约.md 出站判定）；空串是未配置。

    解析失败不算策略拒绝（reject_reason 返回 None），交给既有网络失败路径收口；
    地址形态连 urlsplit 都通不过时按非法配置收口，与统一错误契约同形。

    Raises:
        ContractError: 地址被拒，message 点名 advisor.base_url 并带类别文案。
    """
    if not base_url:
        return
    try:
        if resolve is None:
            reason = reject_reason(base_url)
        else:
            reason = reject_reason(base_url, resolve=resolve)
    except ValueError:
        raise _invalid(f"{BASE_URL_KEY} 不可用：地址形态非法，只允许公网 http(s) 地址") from None
    if reason is None:
        return
    label = CATEGORY_LABELS.get(reason, "地址类别受限")
    raise _invalid(f"{BASE_URL_KEY} 不可用：{label}，只允许公网 http(s) 地址")


__all__ = [
    "API_KEY",
    "BASE_URL_KEY",
    "CACHE_TTL_KEY",
    "CONFIDENCE_KEY",
    "ENABLED_KEY",
    "FORBIDDEN_REGIONS_KEY",
    "MAX_CALLS_PER_DAY_KEY",
    "MAX_CALLS_PER_RUN_KEY",
    "MAX_COST_PER_DAY_KEY",
    "MAX_COST_PER_RUN_KEY",
    "MODEL_KEY",
    "TIMEOUT_KEY",
    "AdvisorConfig",
    "resolve_config",
]
