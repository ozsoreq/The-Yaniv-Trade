"""Phone alerts through a private Telegram bot. Without a bot, alerts only appear in the app."""

from __future__ import annotations

import asyncio
import logging

import httpx

log = logging.getLogger(__name__)


class Alerts:
    def __init__(self, token: str = "", chat: str = "", transport: httpx.AsyncBaseTransport | None = None):
        self.token, self.chat = token, chat
        self.transport = transport
        self.enabled = True
        self._tasks: set[asyncio.Task] = set()

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat)

    def send(self, text: str) -> None:
        """Fire and forget. A failed alert must never slow down trading."""
        if self.enabled and self.configured:
            task = asyncio.get_running_loop().create_task(self.deliver(text))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def deliver(self, text: str) -> bool:
        for wait in (1, 5, 0):
            try:
                async with httpx.AsyncClient(timeout=10, transport=self.transport) as c:
                    r = await c.post(f"https://api.telegram.org/bot{self.token}/sendMessage", json={"chat_id": self.chat, "text": text})
                    if r.status_code == 200:
                        return True
                    log.warning("alert not delivered: HTTP %s", r.status_code)
            except httpx.HTTPError as e:
                log.warning("alert not delivered: %s", type(e).__name__)  # never log the URL, it holds the token
            await asyncio.sleep(wait)
        return False
