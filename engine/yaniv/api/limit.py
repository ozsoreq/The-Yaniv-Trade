"""Refuses large requests before they are read into memory or checked for a sign-in."""

from __future__ import annotations

from starlette.responses import JSONResponse

MAX_BODY = 1_000_000  # the largest real request, a full set of checkboxes for a comparison, is about 50 KB


class BodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        length = next((v for k, v in scope["headers"] if k == b"content-length"), b"0")
        body, more = bytearray(), length.isdigit() and int(length) <= MAX_BODY
        too_large = not more
        while more:
            m = await receive()
            if m["type"] != "http.request":
                return  # the caller left
            body += m.get("body", b"")
            more, too_large = m.get("more_body", False), len(body) > MAX_BODY
            if too_large:
                break
        if too_large:
            await JSONResponse({"detail": "That request is too large."}, 413, headers={"connection": "close"})(scope, receive, send)
            return
        sent = False

        async def replay() -> dict:
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)
