"""Starts test workers, relays what they say to the interface, and stores their results."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path
from typing import Any

from ..capabilities import SettingsError, settings_hash, validate
from ..market.profiles import MIN_DAYS
from ..model import Sec
from ..store.files import BarStore
from ..store.repo import Repo
from ..universe import SYMBOLS
from . import report

log = logging.getLogger(__name__)
FORGOTTEN_S = 3600
MAX_RUNNING = 2
MAX_DAYS = 60
HISTORY = 1800  # seconds of graph kept for someone who opens the page mid-run

# The only environment a worker gets. Broker keys and the database address are deliberately absent.
SAFE_ENV = ("PATH", "PYTHONPATH", "HOME", "LANG", "LC_ALL", "TZ", "SYSTEMROOT", "VIRTUAL_ENV")

Publish = Callable[[str, dict], None]


def give_way(pid: int) -> None:
    """Let the engine go before this process: for the processor, and when the server runs out of memory."""
    with contextlib.suppress(OSError, AttributeError):  # only Linux has all of this
        Path(f"/proc/{pid}/oom_score_adj").write_text("800")
        os.setpriority(os.PRIO_PROCESS, pid, max(5, os.getpriority(os.PRIO_PROCESS, pid)))


async def _nothing() -> None:
    pass


class RunError(ValueError):
    """A sentence for the user explaining why a test cannot start."""


class Run:
    def __init__(self, run_id: str, cfg: dict[str, Any], proc: asyncio.subprocess.Process):
        self.id, self.cfg, self.proc = run_id, cfg, proc
        self.view: dict | None = None
        self.px: dict[str, deque] = {}
        self.log: deque[dict] = deque(maxlen=400)
        self.trades: list[dict] = []  # all of them, for the performance numbers; the log soon drops the first ones
        self.progress: dict | None = None
        self.day: dict | None = None
        self.paused_at: float | None = None
        self.finished = asyncio.Event()

    def snapshot(self) -> dict[str, Any]:
        """Everything the page needs when it opens in the middle of a run."""
        return {"id": self.id, "kind": self.cfg["kind"], "tick": self.view, "day": self.day, "progress": self.progress,
                "px": {s: list(d) for s, d in self.px.items()}, "log": list(self.log), "trades": list(self.trades)}


class RunManager:
    def __init__(self, repo: Repo, store: BarStore, publish: Publish):
        self.repo, self.store, self.publish = repo, store, publish
        self.active: dict[str, Run] = {}
        self.live_source = "tastytrade"  # where the prices of today come from
        self.trained: Callable[[], dict[str, Any] | None] = lambda: None  # the newest training behind the risk modes
        self.make_room: Callable[[], Awaitable[None]] = _nothing  # stops learning, which would fight with a test for memory
        self._starting = 0  # places taken by tests that are being prepared
        self._tasks: set[asyncio.Task] = set()

    def plan(self, req: dict[str, Any], *, live_day: date | None = None) -> dict[str, Any]:
        """Turn the form into a complete worker config, or raise RunError."""
        kind = req.get("kind")
        if kind not in ("replay", "follow", "compare"):
            raise RunError("Choose replay, follow or compare.")
        symbols = [s for s in SYMBOLS if s in set(req.get("symbols") or SYMBOLS)]
        if not symbols:
            raise RunError("Choose at least one stock.")
        money = float(req.get("start_money") or 10_000)
        if not 500 <= money <= 1_000_000:
            raise RunError("Starting money must be between $500 and $1,000,000.")
        stress = 2.0 if req.get("double_costs") else 1.0
        saved_version, saved = self.repo.settings()
        try:
            setup = self._setup(req, saved)
            variants = [{"label": str(v.get("label") or f"Setup {'AB'[i]}")[:40], **self._setup(v, None)}
                        for i, v in enumerate((req.get("variants") or [])[:2])]
        except KeyError:
            raise RunError("These settings are incomplete.") from None
        except SettingsError as e:
            raise RunError(str(e)) from None
        if kind == "follow":
            if live_day is None:
                raise RunError("Prices of today are not arriving. This works while Mock runs, on a trading day.")
            days, source = [live_day], self.live_source
        else:
            have = self.store.days()
            a, b = date.fromisoformat(req["from"]), date.fromisoformat(req.get("to") or req["from"])
            days = [d for d in have if a <= d <= b]
            if not days:
                raise RunError("There are no stored prices for those days.")
            if len(days) > MAX_DAYS:
                raise RunError(f"Choose at most {MAX_DAYS} trading days. Longer tests run from the command line.")
            if have.index(days[-1]) < MIN_DAYS:
                raise RunError(f"The first {MIN_DAYS} stored days only teach the engine what is normal. Choose a later day.")
            source = self.store.source(days[0])
        if kind == "compare" and len(variants) != 2:
            raise RunError("Comparing needs two sets of checkboxes.")
        _, instructions = self.repo.instructions()
        return {
            "kind": kind, "days": [d.isoformat() for d in days], "speed": max(0.0, min(60.0, float(req.get("speed", 1)))),
            "symbols": symbols, "start_money": money, "stress": stress, **setup, "variants": variants,
            "instructions": instructions,
            "fees": self.repo.fees(), "events": [e.to_dict() for e in self.repo.events(days[0], days[-1])],
            "data_root": str(self.store.root), "source": source, "saved_settings_version": saved_version,
            "settings_id": settings_hash(setup["settings"]),
            "seen_in_tuning": any(x["learned_to"] and days[0].isoformat() <= x["learned_to"] for x in variants or [setup]),
        }

    def _setup(self, x: dict[str, Any], saved: dict | None) -> dict[str, Any]:
        """Settings with the model that trades them: those of a risk mode, or the given ones with the model in use."""
        if mode := x.get("risk_mode"):
            if (r := self.trained()) is None:
                raise RunError("The model has not finished its first training. Low risk and High risk can be tested after that.")
            doc = r["doc"]
            return {"settings": validate(doc["modes"][mode]["settings"], "test"), "risk_mode": mode, "training": r["version"], "learned_to": doc["learn"]["to"],
                    "weights": {"table": doc["modes"][mode].get("table") or doc["table"], "version": r["version"], "kind": "fitted"}}
        if (given := x.get("settings") or saved) is None:
            raise RunError("Each side of a comparison needs its settings.")
        w, info = self.repo.active_weights()
        return {"settings": validate(given, "test"), "risk_mode": None, "training": None,
                "learned_to": info["trained_to"].isoformat() if info["trained_to"] else None, "weights": {"table": w.table, "version": w.version, "kind": w.kind}}

    async def start(self, req: dict[str, Any], *, live_day: date | None = None, profiles: dict | None = None) -> str:
        # The place is taken before the first wait, so requests that arrive together cannot all pass
        if len(self.active) + self._starting >= MAX_RUNNING:
            raise RunError("Two tests are already running. Stop one first.")
        self._starting += 1
        try:
            await self.make_room()
            return await self._start(req, live_day, profiles)
        finally:
            self._starting -= 1

    async def _start(self, req: dict[str, Any], live_day: date | None, profiles: dict | None) -> str:
        cfg = await asyncio.to_thread(self.plan, req, live_day=live_day)
        if profiles:
            cfg["profiles"] = {s: p.to_dict() for s, p in profiles.items()}
        run_id = uuid.uuid4().hex[:12]
        log_path = report.path(self.store.root, run_id)
        await asyncio.to_thread(log_path.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(log_path.touch)
        cfg["log_path"] = str(log_path)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "yaniv.testlab.worker", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            env={k: os.environ[k] for k in SAFE_ENV if k in os.environ}, limit=64 * 1024 * 1024,
        )
        give_way(proc.pid)
        run = Run(run_id, cfg, proc)
        label = str(req.get("label") or "")[:80] or _label(cfg)
        try:
            await asyncio.to_thread(self._save_new, run, label)
        except BaseException:
            proc.kill()
            raise
        self.active[run_id] = run
        await self._write(run, cfg)
        task = asyncio.create_task(self._relay(run))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return run_id

    def _save_new(self, run: Run, label: str) -> None:
        cfg = run.cfg
        self.repo.create_run(id=run.id, kind=cfg["kind"], status="running", label=label, source=cfg["source"],
                             config={k: v for k, v in cfg.items() if k not in ("instructions", "events", "data_root", "log_path", "profiles", "weights")}
                             | {"variants": [{k: x for k, x in v.items() if k != "weights"} for v in cfg["variants"]]}
                             | {"weights_version": cfg["weights"]["version"], "weights_kind": cfg["weights"]["kind"]})

    async def _write(self, run: Run, msg: dict) -> None:
        try:
            assert run.proc.stdin is not None
            run.proc.stdin.write(json.dumps(msg, separators=(",", ":")).encode() + b"\n")
            await run.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass

    async def command(self, run_id: str, msg: dict) -> bool:
        run = self.active.get(run_id)
        if run is None:
            return False
        await self._write(run, msg)
        return True

    async def _relay(self, run: Run) -> None:
        channel = f"test:{run.id}"
        final: dict | None = None
        try:
            assert run.proc.stdout is not None
            async for line in run.proc.stdout:
                m = json.loads(line)
                match m["t"]:
                    case "tick":
                        run.view = {k: v for k, v in m.items() if k != "px"}
                        run.paused_at = (run.paused_at or time.monotonic()) if m.get("paused") else None
                        for s, xs in m["px"].items():
                            run.px.setdefault(s, deque(maxlen=HISTORY)).extend((m["t0"] + i, p) for i, p in enumerate(xs))
                    case "start_day":
                        run.day = m
                        run.px.clear()
                    case "progress":
                        run.progress = m
                    case "done":
                        final = m
                        continue
                    case _:
                        run.log.append(m)
                        if m["t"] == "trade":
                            run.trades.append(m["r"])
                self.publish(channel, m)
            await run.proc.wait()
        except Exception:
            log.exception("test %s: relay failed", run.id)
        finally:
            status, result = (final["status"], final["result"]) if final else ("failed", {"error": "The test stopped unexpectedly. If it happens again, test fewer days at a time."})
            try:
                await asyncio.to_thread(self.repo.finish_run, run.id, status, result)
                await asyncio.to_thread(self._remember_drills, run, result)
            finally:
                self.active.pop(run.id, None)
                run.finished.set()
                self.publish(channel, {"t": "done", "status": status, "id": run.id})

    def _remember_drills(self, run: Run, result: dict) -> None:
        """Keep the last outcome of each drill for the phase 3 gate."""
        done = [d for d in result.get("drills", []) if d["ran"]]
        if done:
            saved = self.repo.get("drills", {})
            for d in done:
                saved[d["key"]] = {"passed": d["passed"], "text": d["text"], "run": run.id}
            self.repo.set("drills", saved)

    def busy(self) -> bool:
        """A test that somebody paused and forgot does not keep the server awake for ever."""
        return self._starting > 0 or any(r.paused_at is None or time.monotonic() - r.paused_at < FORGOTTEN_S for r in self.active.values())

    def frame(self, ts: int, secs: dict[str, Sec], warm: bool = False, only: str | None = None) -> None:
        """Pass one live second to every follow run, or to one of them."""
        runs = [r for r in self.active.values() if r.cfg["kind"] == "follow" and only in (None, r.id)]
        if runs:
            data = json.dumps({"cmd": "frame", "ts": ts, "warm": warm, "secs": {s: v.to_list() for s, v in secs.items()}},
                              separators=(",", ":")).encode() + b"\n"
            for r in runs:
                if r.proc.stdin and not r.proc.stdin.is_closing():
                    r.proc.stdin.write(data)

    async def stop_all(self) -> None:
        for run in list(self.active.values()):
            await self._write(run, {"cmd": "stop"})
        for run in list(self.active.values()):
            try:
                await asyncio.wait_for(run.finished.wait(), 10)
            except TimeoutError:
                run.proc.kill()


def _label(cfg: dict) -> str:
    a, b = cfg["days"][0], cfg["days"][-1]
    span = a if a == b else f"{a} to {b}"
    return {"replay": f"Replay {span}", "follow": f"Following live prices, {a}", "compare": f"Compare on {span}"}[cfg["kind"]]
