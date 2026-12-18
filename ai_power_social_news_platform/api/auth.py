"""Single-editor login for the API: one password, a signed session cookie.

The API needs a login as soon as it listens on anything other than this computer.
On 127.0.0.1 without a configured password it stays open, as before.

    python -m ai_power_social_news_platform.api.auth set-password      # local .env
    python -m ai_power_social_news_platform.api.auth hash-password     # prints a hash for a server's .env

Only the standard library is used: scrypt for the password, HMAC-SHA256 for the cookie.
"""

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import re
import secrets
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

COOKIE = "newsdesk_session"
SESSION_SECONDS = 14 * 24 * 3600
# scrypt cost: ~16 MB and a few tens of ms per check, which also slows guessing.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
MIN_PASSWORD = 12
# The stored form avoids "$" so it can sit in a docker compose .env without escaping.
HASH_FORMAT = re.compile(r"scrypt:(\d+):(\d+):(\d+):([A-Za-z0-9_-]+):([A-Za-z0-9_-]+)")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Use at least {MIN_PASSWORD} characters.")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt:{SCRYPT_N}:{SCRYPT_R}:{SCRYPT_P}:{_b64(salt)}:{_b64(digest)}"


def check_password(password: str, stored: str) -> bool:
    match = HASH_FORMAT.fullmatch(stored.strip())
    if not match:
        raise ValueError("NEWSDESK_PASSWORD_HASH is not a hash made by this tool.")
    n, r, p = (int(match.group(i)) for i in (1, 2, 3))
    expected = _unb64(match.group(5))
    digest = hashlib.scrypt(password.encode(), salt=_unb64(match.group(4)), n=n, r=r, p=p,
                            dklen=len(expected), maxmem=128 * 1024 * 1024)
    return hmac.compare_digest(digest, expected)


def sign_session(secret: str, *, now: float | None = None, seconds: int = SESSION_SECONDS) -> str:
    body = _b64(json.dumps({"exp": int((time.time() if now is None else now) + seconds)}, separators=(",", ":")).encode())
    mac = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(mac)}"


def session_valid(token: str | None, secret: str, *, now: float | None = None) -> bool:
    if not token or token.count(".") != 1:
        return False
    body, mac = token.split(".")
    expected = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    try:
        if not hmac.compare_digest(_unb64(mac), expected):
            return False
        return json.loads(_unb64(body))["exp"] > (time.time() if now is None else now)
    except (ValueError, KeyError, TypeError):
        return False


@dataclass
class Throttle:
    """Slows password guessing: failures per client address and for everyone together."""

    per_client: int = 10
    overall: int = 50
    window: float = 15 * 60
    _failures: dict[str, deque] = field(default_factory=dict)
    _all: deque = field(default_factory=deque)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _trim(self, q: deque, now: float) -> deque:
        while q and q[0] <= now - self.window:
            q.popleft()
        return q

    def blocked(self, client: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            mine = self._trim(self._failures.get(client, deque()), now)
            return len(mine) >= self.per_client or len(self._trim(self._all, now)) >= self.overall

    def fail(self, client: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            self._failures.setdefault(client, deque()).append(now)
            self._all.append(now)

    def succeed(self, client: str) -> None:
        with self._lock:
            self._failures.pop(client, None)


@dataclass(frozen=True)
class AuthConfig:
    password_hash: str = field(repr=False)
    session_secret: str = field(repr=False)

    def __post_init__(self) -> None:
        if not HASH_FORMAT.fullmatch(self.password_hash.strip()):
            raise ValueError("NEWSDESK_PASSWORD_HASH is not a hash made by this tool. "
                             "Make one with: python -m ai_power_social_news_platform.api.auth hash-password")
        if len(self.session_secret) < 32:
            raise ValueError("NEWSDESK_SESSION_SECRET must be at least 32 characters.")


def auth_from_settings(password_hash: str, session_secret: str) -> AuthConfig | None:
    """Both set: login on. Neither set: login off. One set: a mistake worth stopping for."""
    if not password_hash and not session_secret:
        return None
    if not password_hash or not session_secret:
        raise ValueError("Set both NEWSDESK_PASSWORD_HASH and NEWSDESK_SESSION_SECRET, or neither.")
    return AuthConfig(password_hash, session_secret)


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def require_auth_off_loopback(host: str, auth: AuthConfig | None) -> None:
    if auth is None and host not in LOOPBACK:
        raise ValueError(f"Refusing to listen on {host} without a login. Set NEWSDESK_PASSWORD_HASH and "
                         "NEWSDESK_SESSION_SECRET (python -m ai_power_social_news_platform.api.auth hash-password).")


# ---- command line -----------------------------------------------------------------------------

def _ask_password() -> str:
    first = getpass.getpass(f"New editor password (at least {MIN_PASSWORD} characters): ")
    if getpass.getpass("Type it again: ") != first:
        raise ValueError("The two passwords differ.")
    return first


def _write_env(path: Path, values: dict[str, str]) -> None:
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    keep = [line for line in lines if not re.match(r"\s*(" + "|".join(values) + r")\s*=", line)]
    if keep and keep[-1].strip():
        keep.append("")
    keep.append("# Editor login, written by python -m ai_power_social_news_platform.api.auth set-password")
    keep += [f"{key}={value}" for key, value in values.items()]
    path.write_text("\n".join(keep) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Editor password for the Social News Desk API")
    sub = parser.add_subparsers(dest="command", required=True)
    setp = sub.add_parser("set-password", help="Write a password hash and a new session secret into a .env file")
    setp.add_argument("--env-file", type=Path, default=root / ".env")
    sub.add_parser("hash-password", help="Print NEWSDESK_PASSWORD_HASH and a NEWSDESK_SESSION_SECRET to paste")
    args = parser.parse_args(argv)
    try:
        hashed = hash_password(_ask_password())
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    values = {"NEWSDESK_PASSWORD_HASH": hashed, "NEWSDESK_SESSION_SECRET": secrets.token_urlsafe(48)}
    if args.command == "set-password":
        _write_env(args.env_file, values)
        print(f"Login written to {args.env_file}. Restart the API. Every existing session is signed out.")
    else:
        print("Add these two lines to the server's .env (keep them private):\n")
        for key, value in values.items():
            print(f"{key}={value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
