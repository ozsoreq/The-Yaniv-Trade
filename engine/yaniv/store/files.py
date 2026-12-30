"""One-second bars and raw events as compressed Parquet files, optionally mirrored to Cloudflare R2.

    bars_1s/2026-12-01/NVDA.parquet      kept for good
    raw/2026-12-01/NVDA-trades.parquet   kept for 30 days
    summaries/2026-12-01.npz             per-minute day summaries, rebuilt when missing
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from ..clock import session
from ..market.profiles import FIELDS, MAX_DAYS, Profile, build_profile, summarize_day
from ..model import SEC_FIELDS, Sec
from ..universe import ALL_SYMBOLS, NEEDED

log = logging.getLogger(__name__)

RAW_DAYS = 30
_TYPES = {"v": pa.int64(), "n": pa.int32(), "bv": pa.int64(), "sv": pa.int64(), "bsz": pa.int32(),
          "asz": pa.int32(), "age": pa.int32()}
SCHEMA = pa.schema([("ts", pa.int64()), *((f, _TYPES.get(f, pa.float64())) for f in SEC_FIELDS)])


class R2:
    """Optional copy in Cloudflare R2, through its S3-compatible API."""

    def __init__(self, endpoint: str, bucket: str, key: str, secret: str):
        import boto3

        self.bucket = bucket
        self.s3 = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=key, aws_secret_access_key=secret,
                               region_name="auto")

    def put(self, path: Path, key: str) -> None:
        self.s3.upload_file(str(path), self.bucket, key)

    def get(self, key: str, path: Path) -> bool:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.s3.download_file(self.bucket, key, str(path))
            return True
        except self.s3.exceptions.ClientError:
            return False

    def keys(self, prefix: str) -> list[str]:
        out: list[str] = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
            out += [o["Key"] for o in page.get("Contents", [])]
        return out

    def delete(self, keys: list[str]) -> None:
        for i in range(0, len(keys), 1000):
            self.s3.delete_objects(Bucket=self.bucket, Delete={"Objects": [{"Key": k} for k in keys[i:i + 1000]]})


class BarStore:
    def __init__(self, root: Path | str, remote: R2 | None = None):
        self.root = Path(root)
        self.remote = remote
        self.bars = self.root / "bars_1s"

    # -- bars ------------------------------------------------------------------------------------

    def path(self, day: date, symbol: str) -> Path:
        return self.bars / day.isoformat() / f"{symbol}.parquet"

    def write(self, day: date, symbol: str, rows: list[tuple[int, Sec]], source: str) -> Path:
        """`source` says where the prices came from: alpaca, tastytrade or synthetic."""
        cols = {"ts": [ts for ts, _ in rows], **{f: [getattr(s, f) for _, s in rows] for f in SEC_FIELDS}}
        for f in _TYPES:
            cols[f] = [int(x) for x in cols[f]]
        table = pa.table(cols, schema=SCHEMA.with_metadata({"source": source}))
        path = self.path(day, symbol)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        pq.write_table(table, tmp, compression="zstd", compression_level=9)
        tmp.replace(path)
        self._summary_path(day).unlink(missing_ok=True)
        if self.remote:
            self.remote.put(path, f"bars_1s/{day}/{symbol}.parquet")
        return path

    def days(self, whole: bool = False) -> list[date]:
        """Days with bars of the first ten stocks and the index funds, oldest first. Later stocks may still be missing."""
        if not self.bars.exists():
            return []
        out = []
        need = {f"{s}.parquet" for s in (ALL_SYMBOLS if whole else NEEDED)}
        for d in sorted(self.bars.iterdir()):
            if d.is_dir() and need <= {f.name for f in d.iterdir()}:
                out.append(date.fromisoformat(d.name))
        return out

    def has(self, day: date, symbol: str) -> bool:
        return self.path(day, symbol).exists()

    def _there(self, day: date, symbol: str) -> bool:
        """False for a later stock that has no bars of this day yet."""
        return symbol in NEEDED or self.has(day, symbol)

    def source(self, day: date) -> str:
        meta = pq.read_schema(self.path(day, "SPY")).metadata or {}
        return meta.get(b"source", b"unknown").decode()

    def columns(self, day: date, symbol: str) -> dict[str, np.ndarray]:
        t = pq.read_table(self.path(day, symbol)) if self._there(day, symbol) else SCHEMA.empty_table()
        return {n: t.column(n).to_numpy() for n in t.column_names}

    def load(self, day: date, symbols: tuple[str, ...] = ALL_SYMBOLS) -> dict[str, dict[int, Sec]]:
        """{symbol: {ts: Sec}} for a whole day."""
        out = {}
        for sym in symbols:
            if not self._there(day, sym):
                out[sym] = {}
                continue
            t = pq.read_table(self.path(day, sym))
            ts = t.column("ts").to_pylist()
            cols = [t.column(f).to_pylist() for f in SEC_FIELDS]
            out[sym] = {k: Sec(*row) for k, *row in zip(ts, *cols, strict=True)}
        return out

    def size_gb(self, days: list[date] | None = None) -> float:
        paths = [self.bars / d.isoformat() for d in days] if days else [self.root]
        return sum(f.stat().st_size for p in paths if p.exists() for f in p.rglob("*.parquet")) / 1e9

    # -- profiles ----------------------------------------------------------------------------------

    def _summary_path(self, day: date) -> Path:
        return self.root / "summaries" / f"{day}.npz"

    def summary(self, day: date) -> dict[str, np.ndarray]:
        path = self._summary_path(day)
        if path.exists():
            with np.load(path) as z:
                got = {k: z[k] for k in z.files}
            # A stock that joined after the summary was made is empty in it
            if set(ALL_SYMBOLS) <= set(got) and got[ALL_SYMBOLS[0]].shape[1] == len(FIELDS) and not any(
                    s not in NEEDED and np.isnan(got[s]).all() and self.has(day, s) for s in ALL_SYMBOLS):
                return got
        s = session(day)
        out = {}
        for sym in ALL_SYMBOLS:
            cols = self.columns(day, sym)
            cols["t"] = cols["ts"] - s.open_ts
            out[sym] = summarize_day(cols)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Several processes may prepare the same day at once, and none may read a half-written file
        tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp.npz")
        np.savez_compressed(tmp, **out)
        tmp.replace(path)
        return out

    def profiles_before(self, day: date, days: list[date] | None = None) -> dict[str, Profile]:
        """Profiles as they would have been known on the morning of `day`."""
        earlier = [d for d in (days or self.days()) if d < day][-MAX_DAYS:]
        sums = [self.summary(d) for d in earlier]
        return {sym: build_profile([s[sym] for s in sums]) for sym in ALL_SYMBOLS}

    # -- raw data ------------------------------------------------------------------------------------

    def write_raw(self, day: date, symbol: str, kind: str, columns: dict[str, list]) -> None:
        path = self.root / "raw" / day.isoformat() / f"{symbol}-{kind}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.table(columns), path, compression="zstd")
        if self.remote:
            self.remote.put(path, f"raw/{day}/{path.name}")

    def prune_raw(self, today: date) -> int:
        """Delete raw data older than 30 days. Bars are never deleted."""
        cut, removed = today - timedelta(days=RAW_DAYS), 0
        raw = self.root / "raw"
        if raw.exists():
            for d in raw.iterdir():
                if date.fromisoformat(d.name) < cut:
                    shutil.rmtree(d)
                    removed += 1
        if self.remote:
            old = [k for k in self.remote.keys("raw/") if date.fromisoformat(k.split("/")[1]) < cut]
            if old:
                self.remote.delete(old)
        return removed

    def archive_decisions(self, day: date, rows: list[dict]) -> None:
        path = self.root / "decisions" / f"{day}.jsonl.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        import gzip

        with gzip.open(path, "at", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, separators=(",", ":")) + "\n")
        if self.remote:
            self.remote.put(path, f"decisions/{path.name}")

    def restore(self, since: date | None = None) -> int:
        """Fetch bars that exist in R2 but not on this machine."""
        if not self.remote:
            return 0
        n = 0
        for key in self.remote.keys("bars_1s/"):
            _, d, name = key.split("/")
            path = self.bars / d / name
            if (since is None or date.fromisoformat(d) >= since) and not path.exists():
                n += self.remote.get(key, path)
        return n

