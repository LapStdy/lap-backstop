"""证据服务：插件把文件放进证据目录，内核算哈希、分配 id 并落库。"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from contracts import Clock, EventType, EvidenceKind, EvidenceSource
from core.text_limits import EVIDENCE_SUMMARY_MAX_CHARS, check_length
from storage.db.transaction import transaction
from storage.repositories.events import EventLog
from storage.repositories.evidence import EvidenceRepository, EvidenceRow


@dataclass(frozen=True, slots=True)
class EvidenceFile:
    """已定位的证据文件；流由调用方负责关闭。"""

    path: str
    stream: BinaryIO
    size: int


@dataclass(frozen=True, slots=True)
class EvidenceDraft:
    """待登记的证据：文件与描述；id 与哈希由内核登记时补齐。"""

    kind: EvidenceKind
    path: Path
    summary: str
    source: EvidenceSource = EvidenceSource.PLUGIN


class EvidenceService:
    """证据文件的唯一入口；路径必须落在证据根目录内。"""

    def __init__(
        self,
        connection: sqlite3.Connection,
        evidence_root: Path,
        clock: Clock,
    ) -> None:
        self._connection = connection
        self._root = evidence_root.resolve()
        self._clock = clock
        self._evidence = EvidenceRepository(connection)
        self._events = EventLog(connection)

    def record(self, run_id: str, draft: EvidenceDraft) -> str:
        """登记一份证据，返回内核分配的 id。

        Raises:
            TextTooLong: summary 超过人读文本上限；不落库。
            ValueError: 路径逃出证据根目录。
            FileNotFoundError: 证据文件不存在。
        """
        check_length("evidence.summary", draft.summary, EVIDENCE_SUMMARY_MAX_CHARS)
        absolute = self._resolve(draft.path)
        relative = absolute.relative_to(self._root)
        digest = _file_digest(absolute)
        evidence_id = uuid4().hex
        now = self._clock.utc_now()
        with transaction(self._connection):
            self._evidence.insert(
                EvidenceRow(
                    id=evidence_id,
                    run_id=run_id,
                    kind=draft.kind,
                    source=draft.source,
                    path=relative.as_posix(),
                    sha256=digest,
                    summary=draft.summary,
                    created_at=now,
                )
            )
            self._events.append_run(
                run_id,
                EventType.EVIDENCE,
                {
                    "run_id": run_id,
                    "kind": draft.kind.value,
                    "path": relative.as_posix(),
                    "sha256": digest,
                },
                at=now,
            )
        return evidence_id

    def for_run(self, run_id: str) -> tuple[EvidenceRow, ...]:
        """某个运行的全部证据。"""
        return self._evidence.for_run(run_id)

    def open_file(self, run_id: str, evidence_id: str) -> EvidenceFile | None:
        """打开某运行的一条证据文件供读取，与写入共用同一路径判定。

        Returns:
            打开的文件流、存储路径与大小；记录不存在返回 None。

        Raises:
            ValueError: 记录的路径逃出证据根目录。
            FileNotFoundError: 记录在而文件已被保留策略删除。
        """
        record = self._evidence.get_for_run(run_id, evidence_id)
        if record is None:
            return None
        absolute = self._resolve(Path(record.path))
        stream = absolute.open("rb")
        try:
            size = os.fstat(stream.fileno()).st_size
        except OSError:
            stream.close()
            raise
        return EvidenceFile(path=record.path, stream=stream, size=size)

    def known_ids(self, run_id: str) -> frozenset[str]:
        """某个运行已登记的证据 id。"""
        return self._evidence.known_ids(run_id)

    def _resolve(self, path: Path) -> Path:
        candidate = path if path.is_absolute() else self._root / path
        resolved = candidate.resolve()
        if not resolved.is_relative_to(self._root):
            raise ValueError(f"证据路径逃出证据根目录：{path}")
        return resolved


def _file_digest(path: Path) -> str:
    """流式算 SHA-256：登记证据的内存峰值与文件大小无关，摘要仍覆盖整份文件。"""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


__all__ = ["EvidenceDraft", "EvidenceFile", "EvidenceService"]
