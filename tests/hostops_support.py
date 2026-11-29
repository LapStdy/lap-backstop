"""宿主与子进程测试的共享脚手架：测试互斥量名、独立控制台、有界收尾与带超时管道读。

真源是规则 testing「测试只依赖它自己造的世界」与 windows-process「强杀先隔离」：
测试不碰生产级命名互斥量，真实子进程不共享调用者控制台，管道读与收尾都有时限。
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import uuid
from typing import IO, Any

CREATE_NO_WINDOW = 0x08000000


def unique_mutex_name(purpose: str) -> str:
    """带 pid 与随机后缀的测试互斥量名：不碰生产名，同进程多用例也不互相阻塞。"""
    return f"Global\\lap-backstop-test-{purpose}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


def no_window_flags() -> int:
    """Windows 上给子进程独立控制台；其余平台传 0（非零 creationflags 会被 Popen 拒绝）。"""
    return CREATE_NO_WINDOW if sys.platform == "win32" else 0


def kill_process(process: subprocess.Popen[Any], *, timeout: float = 10.0) -> None:
    """结束子进程并回收：不用信号，先 kill 再有界 wait。"""
    if process.poll() is None:
        process.kill()
    process.wait(timeout=timeout)


class LineReader:
    """后台线程逐行读管道；调用方按超时取行，超时断言失败时带上已读缓冲。"""

    def __init__(self, stream: IO[str]) -> None:
        self._lines: list[str] = []
        self._queue: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._pump, args=(stream,), daemon=True).start()

    def _pump(self, stream: IO[str]) -> None:
        try:
            for line in stream:
                self._lines.append(line)
                self._queue.put(line)
        except (OSError, ValueError):
            return
        finally:
            self._queue.put(None)

    def readline(self, *, timeout: float) -> str:
        """取一行；超过 timeout 或管道关闭时断言失败，并附上已读缓冲。"""
        try:
            line = self._queue.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(
                f"{timeout:g} 秒内没有新行；已读 {len(self._lines)} 行：{self._lines[-5:]}"
            ) from None
        if line is None:
            raise AssertionError(f"管道已关闭；已读 {len(self._lines)} 行：{self._lines[-5:]}")
        return line
