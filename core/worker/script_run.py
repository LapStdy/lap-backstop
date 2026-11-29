"""脚本生命周期：启动、观察与停止插件脚本，句柄登记在运行范围上。

观察与停止都不改运行状态与租约：阶段结论仍由执行器的阶段编排落库（ADR 0010）。
"""

from __future__ import annotations

import time
from collections.abc import Callable

from contracts import (
    Logger,
    ScriptAdapter,
    ScriptHandle,
    ScriptObservation,
    ScriptRef,
    ScriptState,
    StopMode,
)
from core.worker.run_progress import RunProgressRegistry
from core.worker.run_scope import RunScope
from storage.defaults import default

_MAX_OBSERVATIONS = int(default("worker", "max_observations"))


def _observe_interval() -> float:
    """两次观察之间的等待秒数：取 worker.observe_interval_seconds，越界按配置校验拒绝。"""
    seconds = float(default("worker", "observe_interval_seconds"))
    if not 1 <= seconds <= 30:
        raise ValueError("worker.observe_interval_seconds 必须在 1–30 之间")
    return seconds


_OBSERVE_INTERVAL_SECONDS = _observe_interval()


class ScriptRun:
    """一次运行的脚本生命周期；只管脚本本身，不碰运行状态与租约。"""

    def __init__(
        self,
        script: ScriptAdapter,
        log: Logger,
        sleep: Callable[[float], None] | None = None,
        progress: RunProgressRegistry | None = None,
    ) -> None:
        """注入脚本适配器、日志出口、等待动作与推进证据登记。

        等待动作缺省睡真实时间；测试注入推进虚拟时钟的动作（core_control 同款）。
        证据登记缺省自建一份：单测直接构造时写进去无人读，等价丢弃。
        """
        self._script = script
        self._log = log
        self._sleep = time.sleep if sleep is None else sleep
        self._progress = progress if progress is not None else RunProgressRegistry()

    def launch(self, scope: RunScope) -> ScriptHandle:
        """按模板配置启动脚本，并把句柄记到运行范围上供停止与恢复使用。"""
        handle = self._script.launch(
            ScriptRef(
                id=scope.template.id,
                plugin_id=scope.template.plugin_id,
                config=dict(scope.template.config),
            ),
            scope.context,
        )
        scope.handle = handle
        return handle

    def wait(self, scope: RunScope, handle: ScriptHandle) -> ScriptObservation | None:
        """观察脚本直到结束；两次观察之间按配置间隔等待，到截止时间才返回 None。

        返回 None 只表示到达截止时间，由调用方按超时收尾；观察次数预算
        （worker.max_observations）只是软护栏：到量记一条 WARN，不结束观察。
        停机不提前退出：当前阶段要跑完写清阶段结论，阶段行不留半途（docs/07-行为-宿主与运维.md）；
        取消仍立即返回，取消优先于停机。
        """
        observations = 0
        while True:
            observation = self._script.observe(handle, scope.context)
            # 每次观察返回都是一次推进：执行期证据只在这里有节律地刷新（docs/09）。
            self._progress.touch(scope.run_id, scope.context.clock.utc_now())
            if observation.state is not ScriptState.RUNNING:
                return observation
            if scope.context.cancel.is_cancelled():
                return observation
            if scope.context.clock.utc_now() >= scope.context.deadline_at:
                return None
            observations += 1
            if observations == _MAX_OBSERVATIONS:
                self._log.warn(
                    {
                        "event": "executor.observe_budget_exceeded",
                        "run_id": scope.run_id,
                        "observations": observations,
                        "interval_seconds": _OBSERVE_INTERVAL_SECONDS,
                    }
                )
            self._sleep(_OBSERVE_INTERVAL_SECONDS)

    def stop(self, scope: RunScope, *, graceful: bool = False) -> None:
        """停止脚本并清空句柄；取消时先 graceful，插件没接受再 force。失败只记 WARN。"""
        handle = scope.handle
        if handle is None:
            return
        scope.handle = None
        if graceful and self._attempt(scope, handle, StopMode.GRACEFUL):
            return
        self._attempt(scope, handle, StopMode.FORCE)

    def _attempt(self, scope: RunScope, handle: ScriptHandle, mode: StopMode) -> bool:
        try:
            result = self._script.stop(handle, scope.context, mode)
        except Exception as error:
            self._log.warn(
                {
                    "event": "executor.script_stop_failed",
                    "run_id": scope.run_id,
                    "mode": mode.value,
                    "error": str(error),
                }
            )
            return False
        if result.ok:
            return True
        self._log.warn(
            {
                "event": "executor.script_stop_failed",
                "run_id": scope.run_id,
                "mode": mode.value,
                "error_code": result.error_code or "",
            }
        )
        return False


__all__ = ["ScriptRun"]
