"""Writes engine records to the database in the background. Trading never waits for it."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Any

from .store.repo import Repo

log = logging.getLogger(__name__)


class Recorder:
    """While the database is down, records queue up in order and `ok` is False."""

    PING_S = 5

    def __init__(self, repo: Repo, retry_s: float = 2.0):
        self.repo = repo
        self.retry_s = retry_s
        self.ok = True
        self._q: deque[tuple[str, str, dict[str, Any]]] = deque()
        self._wake = threading.Event()
        self._stop = False
        self._thread = threading.Thread(target=self._run, name="recorder", daemon=True)
        self._thread.start()

    def put(self, mode: str, kind: str, record: dict[str, Any]) -> None:
        self._q.append((mode, kind, record))
        self._wake.set()

    @property
    def waiting(self) -> int:
        """Records that are not saved yet."""
        return len(self._q)

    def _run(self) -> None:
        checked = time.monotonic()
        while not self._stop or self._q:
            self._wake.wait(1.0)
            self._wake.clear()
            try:
                while self._q:
                    n = min(len(self._q), 200)
                    batch = [self._q[i] for i in range(n)]
                    mode = batch[0][0]
                    same = [(k, r) for m, k, r in batch if m == mode]
                    if len(same) < len(batch):
                        n = next(i for i, b in enumerate(batch) if b[0] != mode)
                        same = [(k, r) for _, k, r in batch[:n]]
                    self.repo.save_batch(mode, same)
                    for _ in range(n):
                        self._q.popleft()
                    checked = time.monotonic()
                if time.monotonic() - checked > self.PING_S:
                    self.repo.ping()
                    checked = time.monotonic()
                if not self.ok:
                    log.warning("database is back")
                self.ok = True
            except Exception as e:
                if self.ok:
                    log.error("database write failed, %d records waiting: %s", len(self._q), type(e).__name__)
                self.ok = False
                if self._stop:
                    return
                time.sleep(self.retry_s)
                self._wake.set()

    def flush(self, wait_s: float) -> bool:
        """Wait until everything is saved. False when the database did not take it in time."""
        end = time.monotonic() + wait_s
        while self._q and time.monotonic() < end:
            time.sleep(0.02)
        return not self._q

    def close(self, wait_s: float = 10) -> None:
        self._stop = True
        self._wake.set()
        self._thread.join(wait_s)
