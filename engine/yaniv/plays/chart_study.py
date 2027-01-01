"""Collects the charts of every new day in the evening, and has them read, so that any past day can be tested."""

from __future__ import annotations

import errno
import json
import shutil
import time
from typing import Any

from ..study import RETRY_S, PriceStudy
from .chart_bars import CODE, Bars, Record
from .live_learn import LiveRecord
from .live_model import CODE as LIVE_CODE
from .nightly import Nightly

MONTHS = 125  # of eleven years, nearly
BOTH = f"{CODE}-{LIVE_CODE}"
ROOM = 900 * 1024 * 1024  # eleven years of charts and some air


class ChartStudy(PriceStudy):
    name = "charts"
    module = "yaniv.plays.chart_learn"
    collecting = "Loading the newest charts"
    evening = Nightly.evening
    busy_time = Nightly.busy_time
    _tell = Nightly._tell

    def __init__(self, *args: Any, **more: Any):
        super().__init__(*args, **more)
        self.bars = Bars(self.folder / "bars", self.alpaca, self._tell)
        self.record, self.live = Record(self.folder / "read"), LiveRecord(self.folder / "live")

    def waits_for(self) -> dict[str, Any] | None:
        if no := self.cannot():
            return no
        if self.busy_time():
            return {"close": True}
        done = self.repo.get(self.name) or {}
        return {"next": True} if done.get("evening") == self.evening().isoformat() and done.get("code") == BOTH else None

    async def collect(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        if len(self.bars.months()) < MONTHS and shutil.disk_usage(self.folder).free < ROOM:
            raise OSError(errno.ENOSPC, "no room for eleven years of charts")
        self._until = self.evening()
        await self.bars.collect(self._until)

    def enough(self) -> bool:
        return bool(self.bars.months())

    def job(self) -> dict[str, Any]:
        doc = {"evening": self._until.isoformat()}
        (self.folder / "job.json").write_text(json.dumps(doc))
        return doc

    def save(self, result: dict[str, Any]) -> int:
        if self.why:  # some days are missing, so it is tried again
            self._not_before = time.monotonic() + RETRY_S
        else:
            self.repo.set(self.name, {**result, "evening": self._until.isoformat(), "code": BOTH})
        return 0

    def look(self) -> dict[str, Any]:
        spans = {k: r.span() for k, r in (("read", self.record), ("live", self.live))}
        return {**self.view(), "months": len(self.bars.months()), **{k: s and [d.isoformat() for d in s] for k, s in spans.items()}}
