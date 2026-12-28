"""Sends live messages to every open page. A slow page is dropped, never waited for."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

MAX_CHANNELS = 8


class Client:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[str | int] = asyncio.Queue(maxsize=600)
        self.channels: set[str] = set()


class Hub:
    def __init__(self) -> None:
        self.clients: set[Client] = set()

    def __len__(self) -> int:
        return len(self.clients)

    def publish(self, channel: str, message: dict[str, Any]) -> None:
        text: str | None = None
        for c in list(self.clients):
            if channel in c.channels:
                text = text or json.dumps({"ch": channel, **message}, separators=(",", ":"), default=str)
                self._put(c, text)

    def _put(self, c: Client, text: str) -> None:
        try:
            c.queue.put_nowait(text)
        except asyncio.QueueFull:
            self._drop(c, 1013)  # it reconnects and gets a fresh snapshot

    def _drop(self, c: Client, code: int) -> None:
        self.clients.discard(c)
        while not c.queue.empty():
            c.queue.get_nowait()
        c.queue.put_nowait(code)

    def sign_out(self) -> None:
        """Close every page. Call it on the event loop."""
        for c in list(self.clients):
            self._drop(c, 4401)

    async def serve(self, ws: WebSocket, expires, snapshot) -> None:
        """The first message must carry the session token; then the page chooses its channels.

        `expires` gives the time a token ends, 0 for a wrong one.
        """
        await ws.accept()
        try:
            first = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
        except (TimeoutError, ValueError, WebSocketDisconnect, KeyError):
            first = None
        until = expires(first.get("token")) if isinstance(first, dict) else 0
        if not until:
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                await ws.close(4401)
            return
        c = Client()
        self.clients.add(c)

        async def pump() -> None:
            code = 4401
            with contextlib.suppress(TimeoutError):
                while True:
                    left = None if until == float("inf") else until - time.time()
                    m = await asyncio.wait_for(c.queue.get(), left)
                    if isinstance(m, int):
                        code = m
                        break
                    await ws.send_text(m)
            self.clients.discard(c)
            await ws.close(code)

        sender = asyncio.create_task(pump())
        try:
            async for raw in ws.iter_text():
                m = json.loads(raw)
                sub, unsub = (_channels(m, k) for k in ("sub", "unsub"))
                c.channels -= unsub
                for ch in sub - c.channels:
                    if len(c.channels) >= MAX_CHANNELS:
                        break
                    c.channels.add(ch)
                    if (snap := snapshot(ch)) is not None:
                        self._put(c, json.dumps({"ch": ch, **snap}, separators=(",", ":"), default=str))
        except (WebSocketDisconnect, RuntimeError, KeyError):
            pass
        except (ValueError, TypeError):
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                await ws.close(1008)
        finally:
            sender.cancel()
            self.clients.discard(c)


def _channels(m: Any, key: str) -> set[str]:
    """The channels a page asks for: the live screen and test runs, nothing else."""
    xs = m.get(key, []) if isinstance(m, dict) else None
    if not isinstance(xs, list):
        raise ValueError("not a list of channels")
    return {x for x in xs[:50] if isinstance(x, str) and (x == "live" or x.startswith("test:")) and len(x) < 40}
