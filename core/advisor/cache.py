"""建议缓存：进程内 LRU + TTL（v1 口径，不落库）。

键由调用方 cache_key（缺省 evidence 摘要）、kind 与 context 摘要构成，
call_id 不参与键；命中返回缓存响应，call_id 由服务层替换为本次请求值。
线程安全由服务层的并发槽保证，本模块不加锁。
"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Final

from contracts import AdvisorRequest, AdvisorResponse

CACHE_CAPACITY: Final[int] = 256


class ResponseCache:
    """命中返回缓存响应；超容量按最久未用淘汰，过期键即取即删。"""

    def __init__(self, *, ttl: timedelta, capacity: int = CACHE_CAPACITY) -> None:
        self._ttl = ttl
        self._capacity = capacity
        self._entries: OrderedDict[str, tuple[AdvisorResponse, datetime]] = OrderedDict()

    def get(self, key: str, *, now: datetime) -> AdvisorResponse | None:
        """命中返回响应并刷新最近使用；缺失或过期返回 None。"""
        entry = self._entries.get(key)
        if entry is None:
            return None
        response, expires_at = entry
        if now >= expires_at:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return response

    def put(self, key: str, response: AdvisorResponse, *, now: datetime) -> None:
        """写入缓存；超出容量时淘汰最久未用项。"""
        self._entries[key] = (response, now + self._ttl)
        self._entries.move_to_end(key)
        while len(self._entries) > self._capacity:
            self._entries.popitem(last=False)


def build_cache_key(request: AdvisorRequest, cache_key: str | None) -> str:
    """缓存键：cache_key（缺省 evidence 摘要）+ kind + context 摘要的单向摘要。"""
    base = cache_key if cache_key else _digest(list(request.evidence))
    return _digest({"key": base, "kind": request.kind, "context": request.context})


def _digest(payload: object) -> str:
    """排序键 JSON 的 sha256，作为键组成或摘要兜底。"""
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = ["CACHE_CAPACITY", "ResponseCache", "build_cache_key"]
