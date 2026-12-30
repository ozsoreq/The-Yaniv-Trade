"""One user, signed in with a passkey. The first passkey needs the setup code from the server's settings.

Nothing a stranger sends is kept in memory: challenges are signed instead of stored, and only used ones are
remembered. Checking a session needs neither the database nor a free thread, so the kill switch never waits for them.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import webauthn
from fastapi import HTTPException, Request
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from ..config import Config
from ..store.repo import Repo

SESSION_S = 12 * 3600
CHALLENGE_S = 300
MIN_RECOVERY = 16  # characters
MAX_FAILS = 10  # wrong setup codes in 15 minutes
NOTE_EVERY_S = 600  # failed sign-ins reach the change log at most this often, with a count
LOOK_S = 90 * 86400  # how long a key that can only look works
LOOK = "look-"  # such keys start with this
LOCAL = ("localhost", "127.0.0.1", "::1")


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode("utf-8", "replace"))


class Auth:
    def __init__(self, cfg: Config, repo: Repo):
        self.cfg, self.repo = cfg, repo
        origin = urlsplit(cfg.ui_origin)
        if origin.scheme not in ("http", "https") or not origin.hostname:
            raise RuntimeError("UI_ORIGIN must be the full address of the web app, for example https://trade.example.com")
        self.rp_id = origin.hostname
        if cfg.no_login and self.rp_id not in LOCAL:
            raise RuntimeError("LOCAL_NO_LOGIN=1 is only allowed when UI_ORIGIN is on localhost.")
        if cfg.no_login and cfg.has_broker:
            raise RuntimeError("LOCAL_NO_LOGIN=1 cannot be combined with a real broker account.")
        if not cfg.no_login and len(cfg.session_secret) < 32:
            raise RuntimeError("Set SESSION_SECRET to at least 32 random characters (or LOCAL_NO_LOGIN=1 on your own computer).")
        self._key = cfg.session_secret.encode() or secrets.token_bytes(32)
        self._version = repo.get("token_version", 1) if repo else 1  # sessions of an older version have ended
        self._look: dict[str, Any] | None = repo.get("look_key") if repo else None
        self._looked = 0.0
        self._used: dict[bytes, float] = {}
        self._fails: list[float] = []
        self._refused, self._noted = 0, 0.0
        self._lock = threading.Lock()

    # -- session tokens ------------------------------------------------------------------------------

    def issue(self) -> str:
        doc = {"exp": int(time.time()) + SESSION_S, "v": self._version, "n": secrets.token_hex(8)}
        body = base64.urlsafe_b64encode(json.dumps(doc).encode()).decode()
        return f"{body}.{self._sign(body)}"

    def _sign(self, body: str) -> str:
        return hmac.new(self._key, body.encode("utf-8", "replace"), hashlib.sha256).hexdigest()

    def expires(self, token: str | None) -> float:
        """When this session ends, or 0 if it is not a valid one."""
        if self.cfg.no_login:
            return float("inf")
        body, _, sig = (token if isinstance(token, str) else "").partition(".")
        if not sig or not _same(sig, self._sign(body)):
            return 0.0
        try:
            d = json.loads(base64.urlsafe_b64decode(body))
            return d["exp"] if d["v"] == self._version and d["exp"] > time.time() else 0.0
        except (ValueError, KeyError):
            return 0.0

    def valid(self, token: str | None) -> bool:
        return self.expires(token) > 0

    async def require(self, request: Request) -> str:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if token.startswith(LOOK):
            return self._may_look(token, request)
        if not self.valid(token if scheme.lower() == "bearer" else None):
            raise HTTPException(401, "Sign in first.")
        return "owner"

    # -- a key for a helper, who may look at everything and change nothing ------------------------------------------

    def _may_look(self, token: str, request: Request) -> str:
        if not self._look_works() or not _same(self._sign(token), self._look["key"]):
            raise HTTPException(401, "This key does not work any more.")
        if request.method != "GET" or request.url.path.startswith("/auth/"):
            raise HTTPException(403, "This key can only look.")
        self._looked = time.time()
        return "helper"

    def _look_works(self) -> bool:
        return bool(self._look) and self._look["v"] == self._version and self._look["ends"] > time.time()

    def look_key(self) -> dict[str, Any]:
        """Whether there is one. The key itself is only shown when it is made, and not even the engine can read it later."""
        on = self._look_works()
        return {"on": on, "ends": self._look["ends"] if on else None, "used": int(self._looked) or None if on else None}

    def make_look_key(self) -> str:
        """There is one at most: a new one replaces the one before."""
        key = LOOK + secrets.token_urlsafe(32)
        self._keep_look({"key": self._sign(key), "ends": int(time.time()) + LOOK_S, "v": self._version})
        self.repo.audit("owner", "read-only access turned on")
        return key

    def end_look_key(self) -> None:
        self._keep_look(None)
        self.repo.audit("owner", "read-only access turned off")

    def _keep_look(self, doc: dict[str, Any] | None) -> None:
        with self._lock:
            self.repo.set("look_key", doc)
            self._look, self._looked = doc, 0.0

    def end_all_sessions(self) -> None:
        """Every token issued so far stops working, and the key of a helper too. Saved first, so a restart cannot bring one back."""
        with self._lock:
            self.repo.set("token_version", self._version + 1)
            self._version += 1

    # -- challenges ----------------------------------------------------------------------------------------

    def _new_challenge(self, purpose: str) -> bytes:
        body = struct.pack(">d", time.time() + CHALLENGE_S) + secrets.token_bytes(16)
        return body + self._mac(purpose, body)

    def _mac(self, purpose: str, body: bytes) -> bytes:
        return hmac.new(self._key, f"challenge:{purpose}:".encode() + body, hashlib.sha256).digest()

    def _read_challenge(self, credential: dict[str, Any], purpose: str) -> bytes:
        try:
            c = base64url_to_bytes(json.loads(base64url_to_bytes(credential["response"]["clientDataJSON"]))["challenge"])
            body, mac = c[:24], c[24:]
            if not hmac.compare_digest(mac, self._mac(purpose, body)):
                raise ValueError
            until = struct.unpack(">d", body[:8])[0]
        except Exception:
            raise HTTPException(400, "The passkey answer could not be read.") from None
        if until < time.time():
            raise HTTPException(400, "That took too long. Try again.")
        return c

    def _use_up(self, c: bytes) -> None:
        """Each challenge works once. Called only after the passkey's signature was found right."""
        with self._lock:
            now = time.time()
            self._used = {k: t for k, t in self._used.items() if t > now}
            if c in self._used:
                raise HTTPException(400, "That answer was already used. Try again.")
            self._used[c] = now + CHALLENGE_S

    # -- passkeys ----------------------------------------------------------------------------------------

    def status(self) -> dict[str, bool]:
        return {"login_needed": not self.cfg.no_login, "has_passkey": bool(self.repo.passkeys()), "recovery": self._recovery_open()}

    def _recovery_open(self) -> bool:
        """Whoever can set the server's secrets owns the server, so a code set there may add a passkey. Each code works once."""
        code = self.cfg.recovery_code
        return len(code) >= MIN_RECOVERY and self.repo.get("recovery_used") != self._sign(f"recovery:{code}")

    def _refuse(self, what: str) -> None:
        with self._lock:
            self._refused += 1
            n, now = self._refused, time.time()
            if now - self._noted < NOTE_EVERY_S:
                return
            self._noted, self._refused = now, 0
        self.repo.audit("unknown", "sign-in refused", {"why": what, "times": n})

    def may_register(self, code: str, token: str | None) -> str:
        """The setup code creates the first passkey ("first"). Later ones need an existing sign-in ("another"),
        or, when every passkey is lost, the recovery code ("recovery")."""
        right, kind = self.cfg.setup_code, "first"
        if self.repo.passkeys():
            if not self.cfg.no_login and self.valid(token):
                return "another"
            if self.cfg.no_login or not code or not self._recovery_open():
                raise HTTPException(403, "Sign in with an existing passkey before adding another.")
            right, kind = self.cfg.recovery_code, "recovery"
        now = time.time()
        self._fails = [t for t in self._fails if t > now - 900]
        if len(self._fails) >= MAX_FAILS:
            raise HTTPException(429, "Too many wrong codes. Wait 15 minutes.")
        if not right or not _same(code, right):
            self._fails.append(now)
            self._refuse(f"wrong {'setup' if kind == 'first' else kind} code")
            raise HTTPException(403, f"That {'setup' if kind == 'first' else kind} code is not right.")
        return kind

    def register_options(self, kind: str) -> dict[str, Any]:
        o = webauthn.generate_registration_options(
            rp_id=self.rp_id, rp_name="Yaniv Trade", user_name="owner", user_id=b"owner", challenge=self._new_challenge(kind),
            authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.PREFERRED,
                                                                   user_verification=UserVerificationRequirement.REQUIRED),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=p["credential_id"]) for p in self.repo.passkeys()])
        return json.loads(webauthn.options_to_json(o))

    def register(self, credential: dict[str, Any], name: str, kind: str) -> str:
        """The challenge for another passkey is only given out after a fresh check, so it proves that check."""
        c = self._read_challenge(credential, kind)
        try:
            v = webauthn.verify_registration_response(
                credential=credential, expected_challenge=c, expected_rp_id=self.rp_id,
                expected_origin=self.cfg.ui_origin, require_user_verification=True)
        except Exception:
            raise HTTPException(400, "The passkey could not be verified.") from None
        self._use_up(c)
        if kind == "recovery":
            self.repo.set("recovery_used", self._sign(f"recovery:{self.cfg.recovery_code}"))
        self.repo.add_passkey(credential_id=v.credential_id, public_key=v.credential_public_key, sign_count=v.sign_count, name=name[:60])
        self.repo.audit("owner", "passkey added with the recovery code" if kind == "recovery" else "passkey added", {"name": name[:60]})
        return self.issue()

    def ask(self, purpose: str) -> dict[str, Any]:
        """Options for signing in ("login") or for a fresh check by someone who is signed in ("check")."""
        o = webauthn.generate_authentication_options(
            rp_id=self.rp_id, challenge=self._new_challenge(purpose), user_verification=UserVerificationRequirement.REQUIRED,
            allow_credentials=[PublicKeyCredentialDescriptor(id=p["credential_id"]) for p in self.repo.passkeys()])
        return json.loads(webauthn.options_to_json(o))

    def login_options(self) -> dict[str, Any]:
        return self.ask("login")

    def _verify(self, credential: dict[str, Any], purpose: str) -> None:
        c = self._read_challenge(credential, purpose)
        try:
            cid = base64url_to_bytes(credential["id"])
            key = next(p for p in self.repo.passkeys() if p["credential_id"] == cid)
            v = webauthn.verify_authentication_response(
                credential=credential, expected_challenge=c, expected_rp_id=self.rp_id, expected_origin=self.cfg.ui_origin,
                credential_public_key=key["public_key"], credential_current_sign_count=key["sign_count"], require_user_verification=True)
        except Exception:
            self._refuse("passkey not accepted")
            raise HTTPException(403, "That passkey was not accepted.") from None
        self._use_up(c)
        self.repo.touch_passkey(cid, v.new_sign_count)

    def login(self, credential: dict[str, Any]) -> str:
        # No limit on tries: a signature cannot be guessed, and a limit would let strangers lock the owner out
        self._verify(credential, "login")
        self.repo.audit("owner", "signed in")
        return self.issue()

    def fresh(self, credential: dict[str, Any] | None) -> None:
        """A session may be stolen, so the steps that matter most ask for the passkey again."""
        if self.cfg.no_login:
            return
        if not credential:
            raise HTTPException(403, "Confirm this with your passkey.")
        self._verify(credential, "check")

    def passkeys(self) -> list[dict[str, Any]]:
        return [{"id": bytes_to_base64url(p["credential_id"]), "name": p["name"], "created_at": p["created_at"]} for p in self.repo.passkeys()]

    def remove_passkey(self, passkey_id: str) -> None:
        with self._lock:
            keys = {bytes_to_base64url(p["credential_id"]): p for p in self.repo.passkeys()}
            if passkey_id not in keys:
                raise HTTPException(404, "That passkey does not exist.")
            if len(keys) == 1:
                raise HTTPException(409, "This is the only passkey. Add another one first, or you could not sign in again.")
            self.repo.delete_passkey(keys[passkey_id]["credential_id"])
        self.repo.audit("owner", "passkey removed", {"name": keys[passkey_id]["name"]})
