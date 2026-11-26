"""Signed tokens for the web panel: magic links and session cookies.

A token is ``base64(json claims) . base64(HMAC-SHA256)``; claims carry the
Discord user, the guild the panel is opened for, a kind ("login" for the
link, "session" for the cookie) and an expiry. Nothing is stored server-side:
the secret alone validates a token, so rotating it logs everyone out.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path

logger = logging.getLogger(__name__)

LOGIN = "login"
SESSION = "session"
LOGIN_TTL = 15 * 60  # the link in Discord
SESSION_TTL = 12 * 3600  # the browser cookie

SECRET_FILE = Path("db/web_secret")


def load_secret() -> bytes:
    """WEB_SECRET from the environment, else a random secret persisted in
    db/web_secret (created on first use, readable by the bot user only)."""
    if env := os.getenv("WEB_SECRET"):
        return env.encode()
    if SECRET_FILE.exists():
        return SECRET_FILE.read_bytes().strip()
    SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    secret = secrets.token_urlsafe(32).encode()
    SECRET_FILE.write_bytes(secret)
    SECRET_FILE.chmod(0o600)
    logger.info("Generated a new web panel secret in %s", SECRET_FILE)
    return secret


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(secret: bytes, kind: str, user_id: int, guild_id: int, ttl: int) -> str:
    claims = {"k": kind, "u": user_id, "g": guild_id, "exp": int(time.time()) + ttl}
    body = _b64(json.dumps(claims, separators=(",", ":")).encode())
    mac = _b64(hmac.new(secret, body.encode(), hashlib.sha256).digest())
    return f"{body}.{mac}"


def verify(secret: bytes, token: str | None, kind: str) -> tuple[int, int] | None:
    """(user_id, guild_id) if the token is authentic, unexpired and of `kind`."""
    if not token or token.count(".") != 1:
        return None
    body, mac = token.split(".")
    expected = _b64(hmac.new(secret, body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(mac, expected):
        return None
    try:
        claims = json.loads(_unb64(body))
    except ValueError:
        return None
    if claims.get("k") != kind or claims.get("exp", 0) < time.time():
        return None
    return int(claims["u"]), int(claims["g"])
