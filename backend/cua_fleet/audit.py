"""Append-only JSONL audit trail for all fleet tool calls, approvals, and tasks."""

from __future__ import annotations

import json
import threading
from collections import deque
from pathlib import Path
from typing import TextIO

from cua_fleet.models import AuditEntry


class AuditLog:
    def __init__(self, path: Path, memory_limit: int = 500) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._recent: deque[AuditEntry] = deque(maxlen=memory_limit)
        self._fh: TextIO | None = None
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._load_tail()
        self._open_append_handle()

    def _open_append_handle(self) -> None:
        try:
            # Line-buffered handle avoids repeated open/close syscalls on every tool call
            self._fh = self._path.open("a", encoding="utf-8", buffering=1)
        except OSError:
            self._fh = None

    def _load_tail(self) -> None:
        if not self._path.exists():
            return
        try:
            with self._path.open("r", encoding="utf-8") as fh:
                lines = deque(fh, maxlen=self._recent.maxlen)
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    self._recent.append(AuditEntry.model_validate_json(line))
                except Exception:
                    continue
        except OSError:
            pass

    def record(self, entry: AuditEntry) -> None:
        line = json.dumps(entry.model_dump(mode="json"), separators=(",", ":"))
        with self._lock:
            self._recent.append(entry)
            try:
                if self._fh is None or self._fh.closed:
                    self._open_append_handle()
                if self._fh is not None:
                    self._fh.write(line + "\n")
            except OSError:
                self._fh = None

    def list_recent(
        self,
        limit: int = 100,
        machine_id: str | None = None,
        caller: str | None = None,
    ) -> list[AuditEntry]:
        with self._lock:
            items = list(self._recent)
        if machine_id:
            items = [e for e in items if e.machine_id == machine_id]
        if caller:
            items = [e for e in items if e.caller == caller]
        return list(reversed(items[-limit:]))

    def clear(self) -> int:
        with self._lock:
            removed = len(self._recent)
            self._recent.clear()
            if self._fh is not None and not self._fh.closed:
                try:
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None
            try:
                self._path.write_text("", encoding="utf-8")
            except OSError:
                pass
            self._open_append_handle()
        return removed

    def close(self) -> None:
        with self._lock:
            if self._fh is not None and not self._fh.closed:
                try:
                    self._fh.close()
                except OSError:
                    pass
                self._fh = None
