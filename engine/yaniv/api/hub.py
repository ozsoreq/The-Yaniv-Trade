"""Sends live messages to every open page. A slow page is dropped, never waited for."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect


class Client:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=600)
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
            self.clients.discard(c)  # it reconnects and gets a fresh snapshot
            while not c.queue.empty():
                c.queue.get_nowait()
            c.queue.put_nowait(None)

    async def serve(self, ws: WebSocket, valid, snapshot) -> None:
        """The first message must carry the session token; then the page chooses its channels."""
        await ws.accept()
        try:
            first = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
            if not valid(first.get("token")):
                await ws.close(4401)
                return
        except (TimeoutError, ValueError, WebSocketDisconnect, AttributeError):
            return
        c = Client()
        self.clients.add(c)

        async def pump() -> None:
            while (text := await c.queue.get()) is not None:
                await ws.send_text(text)
            await ws.close(1013)

        sender = asyncio.create_task(pump())
        try:
            async for raw in ws.iter_text():
                m = json.loads(raw)
                for ch in m.get("sub", []):
                    c.channels.add(ch)
                    if (snap := snapshot(ch)) is not None:
                        self._put(c, json.dumps({"ch": ch, **snap}, separators=(",", ":"), default=str))
                c.channels -= set(m.get("unsub", []))
        except (WebSocketDisconnect, RuntimeError, ValueError):
            pass
        finally:
            sender.cancel()
            self.clients.discard(c)
