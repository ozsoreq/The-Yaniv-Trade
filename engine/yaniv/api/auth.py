"""One user, signed in with a passkey. The first passkey needs the setup code from the server's settings."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any
from urllib.parse import urlsplit

import webauthn
from fastapi import HTTPException, Request
from webauthn.helpers import base64url_to_bytes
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
MAX_FAILS = 10


class Auth:
    def __init__(self, cfg: Config, repo: Repo):
        self.cfg, self.repo = cfg, repo
        self.rp_id = urlsplit(cfg.ui_origin).hostname or "localhost"
        if cfg.no_login and self.rp_id not in ("localhost", "127.0.0.1"):
            raise RuntimeError("LOCAL_NO_LOGIN=1 is only allowed when UI_ORIGIN is on localhost.")
        if cfg.no_login and cfg.has_broker:
            raise RuntimeError("LOCAL_NO_LOGIN=1 cannot be combined with a real broker account.")
        if not cfg.no_login and len(cfg.session_secret) < 32:
            raise RuntimeError("Set SESSION_SECRET to at least 32 random characters (or LOCAL_NO_LOGIN=1 on your own computer).")
        self._key = cfg.session_secret.encode() or secrets.token_bytes(32)
        self._challenges: dict[bytes, float] = {}
        self._fails: list[float] = []

    # -- session tokens ------------------------------------------------------------------------------

    def issue(self) -> str:
        body = base64.urlsafe_b64encode(json.dumps({"exp": int(time.time()) + SESSION_S, "n": secrets.token_hex(8)}).encode()).decode()
        return f"{body}.{self._sign(body)}"

    def _sign(self, body: str) -> str:
        return hmac.new(self._key, body.encode(), hashlib.sha256).hexdigest()

    def valid(self, token: str | None) -> bool:
        if self.cfg.no_login:
            return True
        body, _, sig = (token or "").partition(".")
        if not sig or not hmac.compare_digest(sig, self._sign(body)):
            return False
        try:
            return json.loads(base64.urlsafe_b64decode(body))["exp"] > time.time()
        except (ValueError, KeyError):
            return False

    def require(self, request: Request) -> str:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if not self.valid(token if scheme.lower() == "bearer" else None):
            raise HTTPException(401, "Sign in first.")
        return "owner"

    # -- passkeys ----------------------------------------------------------------------------------------

    def status(self) -> dict[str, bool]:
        return {"login_needed": not self.cfg.no_login, "has_passkey": bool(self.repo.passkeys())}

    def _new_challenge(self) -> bytes:
        now = time.time()
        self._challenges = {c: t for c, t in self._challenges.items() if t > now}
        c = secrets.token_bytes(32)
        self._challenges[c] = now + CHALLENGE_S
        return c

    def _use_challenge(self, credential: dict[str, Any]) -> bytes:
        try:
            data = json.loads(base64url_to_bytes(credential["response"]["clientDataJSON"]))
            c = base64url_to_bytes(data["challenge"])
        except (KeyError, ValueError, TypeError):
            raise HTTPException(400, "The passkey answer could not be read.") from None
        if self._challenges.pop(c, 0) < time.time():
            raise HTTPException(400, "The sign-in took too long. Try again.")
        return c

    def _throttle(self) -> None:
        now = time.time()
        self._fails = [t for t in self._fails if t > now - 900]
        if len(self._fails) >= MAX_FAILS:
            raise HTTPException(429, "Too many failed attempts. Wait 15 minutes.")

    def may_register(self, code: str, token: str | None) -> None:
        """The setup code creates the first passkey. Later ones need an existing sign-in."""
        self._throttle()
        if self.repo.passkeys():
            if not self.valid(token):
                raise HTTPException(403, "Sign in with an existing passkey before adding another.")
        elif not self.cfg.setup_code or not hmac.compare_digest(code.encode(), self.cfg.setup_code.encode()):
            self._fails.append(time.time())
            raise HTTPException(403, "That setup code is not right.")

    def register_options(self) -> dict[str, Any]:
        o = webauthn.generate_registration_options(
            rp_id=self.rp_id, rp_name="Yaniv Trade", user_name="owner", user_id=b"owner", challenge=self._new_challenge(),
            authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.PREFERRED,
                                                                   user_verification=UserVerificationRequirement.REQUIRED),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=p["credential_id"]) for p in self.repo.passkeys()])
        return json.loads(webauthn.options_to_json(o))

    def register(self, credential: dict[str, Any], name: str) -> str:
        try:
            v = webauthn.verify_registration_response(
                credential=credential, expected_challenge=self._use_challenge(credential), expected_rp_id=self.rp_id,
                expected_origin=self.cfg.ui_origin, require_user_verification=True)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(400, "The passkey could not be verified.") from None
        self.repo.add_passkey(credential_id=v.credential_id, public_key=v.credential_public_key, sign_count=v.sign_count, name=name[:60])
        self.repo.audit("owner", "passkey added", {"name": name[:60]})
        return self.issue()

    def login_options(self) -> dict[str, Any]:
        o = webauthn.generate_authentication_options(
            rp_id=self.rp_id, challenge=self._new_challenge(), user_verification=UserVerificationRequirement.REQUIRED,
            allow_credentials=[PublicKeyCredentialDescriptor(id=p["credential_id"]) for p in self.repo.passkeys()])
        return json.loads(webauthn.options_to_json(o))

    def login(self, credential: dict[str, Any]) -> str:
        self._throttle()
        challenge = self._use_challenge(credential)
        try:
            cid = base64url_to_bytes(credential["id"])
            key = next(p for p in self.repo.passkeys() if p["credential_id"] == cid)
            v = webauthn.verify_authentication_response(
                credential=credential, expected_challenge=challenge, expected_rp_id=self.rp_id, expected_origin=self.cfg.ui_origin,
                credential_public_key=key["public_key"], credential_current_sign_count=key["sign_count"], require_user_verification=True)
        except Exception:
            self._fails.append(time.time())
            raise HTTPException(403, "That passkey was not accepted.") from None
        self.repo.touch_passkey(cid, v.new_sign_count)
        self.repo.audit("owner", "signed in")
        return self.issue()
