"""运行级推进证据：执行线程登记最近推进时刻，tick 续租据此判活。

证据只回答「推进者最近是否在推进」这一个判据（docs/09 资源租约）：运行状态
的真源仍是状态机与事件流，本容器不参与状态判定。执行线程写、tick 线程读，
共用一把进程内锁；跨进程的推进者在本进程没有登记，按失活处理。
"""

from __future__ import annotations

import threading
from datetime import datetime


class RunProgressRegistry:
    """运行 id 到最近推进时刻的进程内登记。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._touched_at: dict[str, datetime] = {}

    def touch(self, run_id: str, at: datetime) -> None:
        """登记一次推进证据。"""
        with self._lock:
            self._touched_at[run_id] = at

    def forget(self, run_id: str) -> None:
        """清除该运行的证据；执行收尾或租约已被回收后调用。"""
        with self._lock:
            self._touched_at.pop(run_id, None)

    def last_touch(self, run_id: str) -> datetime | None:
        """最近一次推进的时刻；本进程从未登记过该运行返回 None。"""
        with self._lock:
            return self._touched_at.get(run_id)


__all__ = ["RunProgressRegistry"]
