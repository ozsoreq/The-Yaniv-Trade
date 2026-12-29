"""The coach: tests settings and signal weights on past days by itself, and proposes what clearly worked better.

The search runs in a process of its own (coach_search.py), whenever the engine has nothing more important to do. It
is stopped before trading starts and goes on afterwards. Nothing changes until the owner approves a proposal.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import sys
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import desc, select, update

from . import gates
from .capabilities import trading_id
from .market.profiles import MIN_DAYS
from .store import db
from .store.files import BarStore
from .store.repo import Repo
from .strategy.model import family
from .testlab.manager import SAFE_ENV

log = logging.getLogger(__name__)
CHECK_DAYS = 20  # the newest days, which only the final candidate sees
LEARN_DAYS = 40  # at least
NEW_DAYS = 5  # before it looks at the newest days again
NEEDS = MIN_DAYS + LEARN_DAYS + CHECK_DAYS
RETRY_S = 1800
LOOK_S = 60  # how often it checks whether there is something to do


class Coach:
    def __init__(self, repo: Repo, store: BarStore, tell: Callable[[dict[str, Any], int], Any], command: list[str] | None = None):
        self.repo, self.store, self.tell = repo, store, tell
        self.folder = Path(store.root) / "coach"
        self.command = command or [sys.executable, "-m", "yaniv.coach_search"]
        self.progress: dict[str, Any] = {}
        self.error: str | None = None
        self._started_from: dict[str, Any] | None = None
        self._task: asyncio.Task | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._not_before = 0.0
        self.waiting = any(r["status"] == "proposed" for r in self.reports(1))  # a proposal waits for the owner

    @property
    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    # -- when ------------------------------------------------------------------------------------------------

    def waits_for(self) -> dict[str, Any] | None:
        """Why there is nothing to learn from now, or None when it is time."""
        _, settings = self.repo.settings()
        if not settings["all"]["weekly_retune"]["enabled"]:
            return {"off": True}
        days = self.store.days()
        if len(days) < NEEDS:
            return {"stored": len(days), "needs": NEEDS}
        last = self.repo.get("coach_looked_to")
        fresh = sum(d.isoformat() > last for d in days) if last else NEW_DAYS
        return {"new_days": fresh, "needs_new": NEW_DAYS} if fresh < NEW_DAYS else None

    def _base(self) -> dict[str, Any]:
        """The setup that a run starts from and compares with."""
        settings = self.repo.settings()[1]
        return {"trading": trading_id(settings, self.repo.instructions()[1]), "weights": self.repo.active_weights()[0].version,
                "train_days": int(settings["all"]["weekly_retune"]["train_days"])}

    def outdated(self) -> bool:
        """The run was switched off, or compares with a setup that is no longer in use."""
        if not self.repo.settings()[1]["all"]["weekly_retune"]["enabled"]:
            return True
        return self._started_from not in (None, self._base())

    def job(self) -> dict[str, Any]:
        """What to study. An unfinished job goes on, unless the setup it started from has changed."""
        _, settings = self.repo.settings()
        _, instructions = self.repo.instructions()
        weights, _ = self.repo.active_weights()
        base = self._base()
        days = self.store.days()
        path = self.folder / "job.json"
        with contextlib.suppress(OSError, ValueError, KeyError):
            old = json.loads(path.read_text())
            if old["base"] == base and sum(d.isoformat() > old["check"][-1] for d in days) < NEW_DAYS:
                return old
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(parents=True)
        usable = days[MIN_DAYS:]
        learn, check = usable[:-CHECK_DAYS][-base["train_days"]:], usable[-CHECK_DAYS:]
        job = {
            "base": base, "root": str(self.store.root), "all_days": [d.isoformat() for d in days], "learn": [d.isoformat() for d in learn],
            "check": [d.isoformat() for d in check], "settings": settings, "instructions": instructions, "fees": self.repo.fees(),
            "weights": {"table": weights.table, "kind": weights.kind}, "events": [e.to_dict() for e in self.repo.events(learn[0], check[-1])],
            "source": "synthetic" if any(self.store.source(d) == "synthetic" for d in (learn[0], check[-1])) else self.store.source(check[-1]),
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(job, default=str))
        tmp.replace(path)
        return job

    def view(self) -> dict[str, Any]:
        return {"running": self.active, "error": self.error, "waits_for": None if self.active else self.waits_for(), **(self.progress if self.active else {})}

    # -- running ---------------------------------------------------------------------------------------------

    async def due(self) -> bool:
        if self.active or time.monotonic() < self._not_before:
            return False
        self._not_before = time.monotonic() + LOOK_S
        return await asyncio.to_thread(self.waits_for) is None

    def start(self) -> None:
        if not self.active:
            self._task = asyncio.create_task(self._run())

    async def pause(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
            self._not_before = 0.0

    async def _run(self) -> None:
        self.progress, self._started_from = {}, None
        result = None
        try:
            self._started_from = (await asyncio.to_thread(self.job))["base"]
            self._proc = p = await asyncio.create_subprocess_exec(
                *self.command, str(self.folder), stdout=asyncio.subprocess.PIPE, limit=16 * 1024 * 1024,
                env={k: os.environ[k] for k in SAFE_ENV if k in os.environ})
            assert p.stdout is not None
            async for line in p.stdout:
                m = json.loads(line)
                if "result" in m:
                    result = m["result"]
                else:
                    self.error = None
                    self.progress = {"step": m["step"], "done": m["done"], "total": m["total"], "minutes_left": max(1, round(m["left"] / 60))}
            await p.wait()
            if result is None:
                raise RuntimeError(f"the search ended with code {p.returncode}")
            version = await asyncio.to_thread(self.save, result)
            self.error = None
            self.tell(result, version)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("the coach failed")
            self.error = "The last run stopped before it was done. It goes on in half an hour."
            self._not_before = time.monotonic() + RETRY_S
        finally:
            if self._proc and self._proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self._proc.kill()
                await self._proc.wait()
            self._proc = None

    # -- reports ---------------------------------------------------------------------------------------------

    def save(self, result: dict[str, Any]) -> int:
        t = db.coach_reports
        with self.repo.engine.begin() as c:  # an older proposal was made with less data
            c.execute(update(t).where(t.c.status == "proposed").values(status="replaced"))
        v = self.repo.add_version(t, result, result.get("why") or "", status="proposed" if result["better"] else "nothing")
        self.waiting = result["better"]
        # Without new days another run would find the same, and looking at the same days again only finds luck
        self.repo.set("coach_looked_to", result["check"]["to"])
        self.repo.audit("engine", "coach proposed new settings" if result["better"] else "coach found nothing better", {"version": v})
        shutil.rmtree(self.folder, ignore_errors=True)
        return v

    def reports(self, limit: int = 12) -> list[dict[str, Any]]:
        t = db.coach_reports.c
        rows = self.repo._rows(select(t.version, t.status, t.doc, t.created_at).order_by(desc(t.version)).limit(limit))
        return [{"version": r["version"], "status": r["status"], "created_at": r["created_at"],
                 **{k: v for k, v in r["doc"].items() if k not in ("settings", "table", "base")}} for r in rows]

    def decide(self, version: int, approve: bool, who: str, check: Callable[[dict], dict]) -> None:
        """Approve or reject a proposal. `check` validates settings for the current mode. Raises ValueError with a sentence."""
        t = db.coach_reports
        r = self.repo._one(select(t).where(t.c.version == version))
        if r is None or r["status"] != "proposed":
            raise ValueError("That proposal is no longer waiting for a decision.")
        if approve:
            self._use(version, r["doc"], who, check)
        with self.repo.engine.begin() as c:
            c.execute(update(t).where(t.c.version == version).values(status="approved" if approve else "rejected"))
        self.waiting = False
        self.repo.audit(who, f"coach proposal {'approved' if approve else 'rejected'}", {"version": version})

    def _use(self, version: int, doc: dict[str, Any], who: str, check: Callable[[dict], dict]) -> None:
        _, now = self.repo.settings()
        _, instructions = self.repo.instructions()
        if doc["base"]["trading"] != trading_id(now, instructions) or doc["base"]["weights"] != self.repo.active_weights()[0].version:
            raise ValueError("The settings or signal weights changed after the coach tested this, so its result no longer applies. It will look again when there are new days.")
        # Alerts and the coach's own checkbox are not trading settings, and may have changed since
        new = check({**doc["settings"], "all": {**doc["settings"]["all"], **{k: now["all"][k] for k in ("phone_alerts", "weekly_retune")}}})
        if doc["table"]:
            v = self.repo.add_version(
                db.weights, doc["table"], f"{'XGBoost trees' if family(doc['table']) == 'trees' else 'Weights'} learned by the coach, report {version}", status="proposed", trained_from=date.fromisoformat(doc["learn"]["from"]),
                trained_to=date.fromisoformat(doc["learn"]["to"]),
                metrics={"kind": "fitted", "source": doc["source"], "coach": version, **{k: doc["checked"][k] for k in ("current", "new")}, "fit_quality": doc["fit_quality"],
                         "gate2": gates.lineage(self.repo, new, instructions, doc["base"]["train_days"], family(doc["table"]))})
            self.repo.decide_weights(v, True)
        if new != now:
            self.repo.add_version(db.capabilities, new, f"From the coach, report {version}")
        # These settings were chosen on those days, so gate 2 can no longer count them as unseen
        self.repo.set("tuned_to", max(self.repo.get("tuned_to") or "", doc["check"]["to"]))


def in_words(result: dict[str, Any]) -> str:
    if not result["better"]:
        return f"The coach tried {result['tried']} setups and changes nothing. {result['why']}"
    a, b = result["checked"]["current"]["net"], result["checked"]["new"]["net"]
    return (f"The coach found a better setup: {b:+,.2f} dollars instead of {a:+,.2f} on {result['check']['days']} days it had not seen. "
            "Open the Coach screen to approve or reject it.")



