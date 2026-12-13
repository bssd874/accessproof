"""Protected single-worker cloud entry point and atomic usage controls."""
import asyncio
import base64
import hmac
import os
import re
import secrets
import signal
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from threading import Thread
from time import time
from urllib.parse import urlsplit

from .gemini import DEFAULT_MODEL, FREE_MODELS

SESSION_COOKIE = "__Host-accessproof"
LOCAL_SESSION_COOKIE = "accessproof-dev"
SESSION_LIFETIME = 1800


class UsageStore:
    def __init__(self, path: Path, daily_limit: int) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.daily_limit = daily_limit
        with closing(sqlite3.connect(path, timeout=2)) as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS usage "
                               "(kind TEXT, bucket TEXT, client TEXT, count INTEGER, "
                               "PRIMARY KEY(kind, bucket, client))")
            connection.commit()

    def charge(self, kind: str, bucket: str, limits: tuple[tuple[str, int], ...]) -> bool:
        try:
            with closing(sqlite3.connect(self.path, timeout=2)) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("DELETE FROM usage WHERE kind = ? AND bucket < ?", (kind, bucket))
                for client, limit in limits:
                    row = connection.execute(
                        "SELECT count FROM usage WHERE kind = ? AND bucket = ? AND client = ?",
                        (kind, bucket, client),
                    ).fetchone()
                    if row and row[0] >= limit:
                        connection.rollback()
                        return False
                connection.executemany(
                    "INSERT INTO usage VALUES (?, ?, ?, 1) "
                    "ON CONFLICT(kind, bucket, client) DO UPDATE SET count = count + 1",
                    [(kind, bucket, client) for client, _ in limits],
                )
                return True
        except sqlite3.Error:
            raise OSError("Usage accounting is unavailable.") from None

    def reserve_model_call(self) -> bool:
        return self.charge("model", datetime.now(UTC).date().isoformat(), (("global", self.daily_limit),))

    def reserve_run(self, session: str) -> bool:
        hour = datetime.now(UTC).strftime("%Y-%m-%dT%H")
        return self.charge("run", hour, (("global", 8), (session, 4)))

    def reserve_post(self, session: str) -> bool:
        hour = datetime.now(UTC).strftime("%Y-%m-%dT%H")
        return self.charge("post", hour, (("global", 120), (session, 30)))


@dataclass(frozen=True)
class CloudSettings:
    origin: str
    password: str = field(repr=False)
    model: str
    api_key: str | None = field(repr=False)
    usage: UsageStore
    local_development: bool = False
    signing_key: bytes = field(default_factory=lambda: secrets.token_bytes(32), repr=False)

    def __post_init__(self) -> None:
        parsed = urlsplit(self.origin)
        if (not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query
                or parsed.fragment or self.origin != f"{parsed.scheme}://{parsed.netloc}"
                or self.origin != self.origin.lower() or not re.fullmatch(r"[a-z0-9.:-]+", parsed.netloc)):
            raise ValueError("Set the exact public origin without a path or trailing slash.")
        if self.local_development:
            if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port:
                raise ValueError("Gemini development must use an explicit HTTP loopback port.")
        elif parsed.scheme != "https" or parsed.hostname in {"127.0.0.1", "localhost"} or parsed.port:
            raise ValueError("Cloud mode requires an HTTPS public origin.")
        if not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", self.password):
            raise ValueError("Set a strong reviewer password using at least 24 URL-safe characters.")
        if self.model not in FREE_MODELS:
            raise ValueError("Select an explicitly verified Gemini free-tier model.")

    @property
    def authority(self) -> str:
        return urlsplit(self.origin).netloc

    @property
    def cookie_name(self) -> str:
        return LOCAL_SESSION_COOKIE if self.local_development else SESSION_COOKIE

    def authenticated(self, header: str) -> bool:
        expected = base64.b64encode(b"reviewer:" + self.password.encode()).decode("ascii")
        scheme, _, presented = header.partition(" ")
        return scheme.lower() == "basic" and hmac.compare_digest(expected.encode(), presented.encode())

    def sign(self, purpose: str, value: str) -> str:
        return hmac.digest(self.signing_key, f"{purpose}:{value}".encode(), "sha256").hex()

    def new_session(self) -> str:
        value = f"{int(time()) + SESSION_LIFETIME}.{secrets.token_hex(16)}"
        return f"{value}.{self.sign('session', value)}"

    def validate_session(self, cookie_header: str) -> str | None:
        try:
            cookie = SimpleCookie(cookie_header).get(self.cookie_name)
        except CookieError:
            return None
        if not cookie or not re.fullmatch(r"\d{10}\.[a-f0-9]{32}\.[a-f0-9]{64}", cookie.value):
            return None
        expires, nonce, signature = cookie.value.split(".")
        if int(expires) <= time() or not hmac.compare_digest(self.sign("session", f"{expires}.{nonce}"),
                                                             signature):
            return None
        return cookie.value

    def cookie_header(self, session: str) -> str:
        secure = "" if self.local_development else "; Secure"
        return (f"{self.cookie_name}={session}; Path=/; Max-Age={SESSION_LIFETIME}; "
                f"HttpOnly; SameSite=Strict{secure}")


def read_local_env() -> None:
    path = Path(".env")
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and re.fullmatch(r"(?:ACCESSPROOF_[A-Z_]+|GEMINI_[A-Z_]+)", name):
            value = value.strip()
            if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
                value = value[1:-1]
            os.environ.setdefault(name, value)


def memory_snapshot() -> dict[str, int]:
    counters = {"current_bytes": "memory.current", "peak_bytes": "memory.peak", "limit_bytes": "memory.max"}
    result = {}
    for name, filename in counters.items():
        try:
            value = Path("/sys/fs/cgroup", filename).read_text().strip()
            if value.isdecimal():
                result[name] = int(value)
        except OSError:
            pass
    return result


def main() -> None:
    from .workspace import browser_version, create_workspace

    read_local_env()
    if os.environ.get("ACCESSPROOF_MODEL_PROVIDER") != "gemini":
        raise SystemExit("Set ACCESSPROOF_MODEL_PROVIDER=gemini for the protected Gemini entry point.")
    local = os.environ.get("ACCESSPROOF_GEMINI_LOOPBACK") == "true"
    port = int(os.environ.get("PORT", "8767" if local else "10000"))
    origin = os.environ.get("ACCESSPROOF_PUBLIC_ORIGIN")
    if origin is None:
        origin = f"http://127.0.0.1:{port}" if local else os.environ.get("RENDER_EXTERNAL_URL", "")
    if not 1 <= port <= 65535:
        raise SystemExit("Set a valid PORT.")
    daily = int(os.environ.get("ACCESSPROOF_DAILY_MODEL_CALLS", "40"))
    if not 1 <= daily <= 100:
        raise SystemExit("Set ACCESSPROOF_DAILY_MODEL_CALLS between 1 and 100.")
    configured_key = os.environ.pop("GEMINI_API_KEY", "").strip()
    password = os.environ.pop("ACCESSPROOF_REVIEWER_PASSWORD", "")
    api_key = (configured_key or None) if os.environ.get("ACCESSPROOF_FREE_TIER_CONFIRMED") == "true" else None
    settings = CloudSettings(origin, password,
                             os.environ.get("GEMINI_MODEL", DEFAULT_MODEL), api_key,
                             UsageStore(Path(os.environ.get("ACCESSPROOF_USAGE_DB",
                                                           "artifacts/cloud-usage/usage.sqlite3")), daily),
                             local_development=local)
    chromium = asyncio.run(browser_version())
    print(f"ACCESSPROOF Gemini gateway starting. Chromium startup check: {chromium or 'unavailable'}.",
          flush=True)
    with create_workspace(port, cloud=settings, cloud_browser=chromium) as server:
        signal.signal(signal.SIGTERM, lambda *_: Thread(target=server.shutdown, daemon=True).start())
        try:
            server.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
