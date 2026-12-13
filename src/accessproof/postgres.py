"""Durable reservations and session-owned evidence for the Vercel workspace."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import psycopg

MAX_EVIDENCE_BYTES = 512 * 1024
MAX_ANNOTATION_BYTES = 32 * 1024
MAX_ANNOTATIONS = 8
LEASE_SECONDS = 120  # The deployed function has a 90-second ceiling.
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


class StoreUnavailable(OSError):
    pass


class RateLimited(Exception):
    pass


class LeaseBusy(Exception):
    pass


class LeaseLost(StoreUnavailable):
    pass


@dataclass(frozen=True)
class Lease:
    token: UUID
    session_id: str


@dataclass(frozen=True)
class StoredRun:
    digest: str
    evidence: str


@dataclass(frozen=True)
class PostgresStore:
    dsn: str = field(repr=False)
    daily_limit: int = 40

    def __post_init__(self) -> None:
        if not 1 <= self.daily_limit <= 40:
            raise ValueError("Daily Gemini budget must be between 1 and 40")

    @contextmanager
    def transaction(self) -> Iterator[psycopg.Connection]:
        try:
            with psycopg.connect(self.dsn, connect_timeout=4, prepare_threshold=None) as connection:
                connection.execute("SET LOCAL statement_timeout = '4s'")
                connection.execute("SET LOCAL lock_timeout = '2s'")
                yield connection
        except psycopg.Error:
            raise StoreUnavailable("The evidence and quota database is unavailable.") from None

    @staticmethod
    def _charge(connection: psycopg.Connection, kind: str, period: str,
                limits: tuple[tuple[str, int], ...]) -> None:
        for principal, limit in limits:
            result = connection.execute(
                "INSERT INTO accessproof.quotas AS quota (kind, bucket, principal, attempts) "
                "VALUES (%s, date_trunc(%s, now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC', %s, 1) "
                "ON CONFLICT (kind, bucket, principal) DO UPDATE SET attempts = quota.attempts + 1 "
                "WHERE quota.attempts < %s RETURNING attempts", (kind, period, principal, limit),
            ).fetchone()
            if result is None:
                raise RateLimited

    def create_session(self, session_id: str, expires_at: datetime) -> None:
        with self.transaction() as connection:
            self._charge(connection, "session", "hour", (("global", 120),))
            connection.execute("INSERT INTO accessproof.sessions VALUES (%s, %s)", (session_id, expires_at))
            connection.execute(
                "DELETE FROM accessproof.runs WHERE run_id IN (SELECT run_id FROM accessproof.runs "
                "WHERE expires_at <= now() ORDER BY expires_at LIMIT 50 FOR UPDATE SKIP LOCKED)",
            )
            connection.execute(
                "DELETE FROM accessproof.sessions WHERE session_id IN (SELECT session_id FROM accessproof.sessions "
                "WHERE expires_at <= now() - interval '73 hours' ORDER BY expires_at LIMIT 100 "
                "FOR UPDATE SKIP LOCKED)",
            )
            connection.execute(
                "DELETE FROM accessproof.quotas WHERE (kind, bucket, principal) IN ("
                "SELECT kind, bucket, principal FROM accessproof.quotas WHERE bucket < now() - interval '3 days' "
                "ORDER BY bucket LIMIT 300 FOR UPDATE SKIP LOCKED)",
            )

    def session_valid(self, session_id: str) -> bool:
        with self.transaction() as connection:
            return connection.execute(
                "SELECT 1 FROM accessproof.sessions WHERE session_id = %s AND expires_at > clock_timestamp()",
                (session_id,),
            ).fetchone() is not None

    def reserve_post(self, session_id: str) -> None:
        with self.transaction() as connection:
            self._charge(connection, "post", "hour", (("global", 120), (session_id, 30)))

    def acquire_run(self, session_id: str) -> Lease:
        lease = Lease(uuid4(), session_id)
        with self.transaction() as connection:
            row = connection.execute(
                "INSERT INTO accessproof.investigation_lease AS lease VALUES "
                "(true, %s, %s, clock_timestamp() + (%s * interval '1 second'), 0) "
                "ON CONFLICT (singleton) DO UPDATE SET token = excluded.token, session_id = excluded.session_id, "
                "expires_at = excluded.expires_at, model_attempts = 0 "
                "WHERE lease.expires_at <= clock_timestamp() RETURNING token",
                (lease.token, lease.session_id, LEASE_SECONDS),
            ).fetchone()
            if row is None:
                raise LeaseBusy
            self._charge(connection, "run", "hour", (("global", 8), (session_id, 4)))
        return lease

    def reserve_model_call(self, lease: Lease) -> bool:
        try:
            with self.transaction() as connection:
                row = connection.execute(
                    "SELECT model_attempts FROM accessproof.investigation_lease WHERE singleton AND token = %s "
                    "AND session_id = %s AND expires_at > clock_timestamp() FOR UPDATE",
                    (lease.token, lease.session_id),
                ).fetchone()
                if row is None:
                    raise LeaseLost("Investigation lease expired.")
                if row[0] >= 10:
                    return False
                self._charge(connection, "model", "day", (("global", self.daily_limit),))
                connection.execute("UPDATE accessproof.investigation_lease SET model_attempts = model_attempts + 1 "
                                   "WHERE singleton")
        except RateLimited:
            return False
        return True

    def release_run(self, lease: Lease) -> None:
        with self.transaction() as connection:
            connection.execute("DELETE FROM accessproof.investigation_lease WHERE singleton AND token = %s "
                               "AND session_id = %s", (lease.token, lease.session_id))

    def save_run(self, lease: Lease, run_id: UUID, digest: str, evidence: str) -> None:
        if len(evidence.encode()) > MAX_EVIDENCE_BYTES:
            raise StoreUnavailable("Evidence exceeds the retained size limit.")
        with self.transaction() as connection:
            active = connection.execute(
                "SELECT 1 FROM accessproof.investigation_lease WHERE singleton AND token = %s AND session_id = %s "
                "AND expires_at > clock_timestamp() FOR UPDATE", (lease.token, lease.session_id),
            ).fetchone()
            if active is None:
                raise LeaseLost("The investigation lease expired before evidence storage.")
            connection.execute("INSERT INTO accessproof.runs (run_id, session_id, digest, evidence) "
                               "VALUES (%s, %s, %s, %s)", (run_id, lease.session_id, digest, evidence))

    def read_run(self, session_id: str, run_id: UUID) -> StoredRun | None:
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT digest, evidence FROM accessproof.runs WHERE run_id = %s AND session_id = %s "
                "AND expires_at > clock_timestamp()", (run_id, session_id),
            ).fetchone()
        return StoredRun(*row) if row else None

    def save_annotation(self, session_id: str, run_id: UUID, digest: str, review_id: UUID, annotation: str) -> bool:
        if len(annotation.encode()) > MAX_ANNOTATION_BYTES:
            raise ValueError("The annotation exceeds the retained size limit")
        with self.transaction() as connection:
            owner = connection.execute(
                "SELECT 1 FROM accessproof.runs WHERE run_id = %s AND session_id = %s AND digest = %s "
                "AND expires_at > clock_timestamp() FOR UPDATE", (run_id, session_id, digest),
            ).fetchone()
            if owner is None:
                return False
            count = connection.execute("SELECT count(*) FROM accessproof.annotations WHERE run_id = %s",
                                       (run_id,)).fetchone()[0]
            if count >= MAX_ANNOTATIONS:
                raise RateLimited
            connection.execute("INSERT INTO accessproof.annotations VALUES (%s, %s, %s, %s, %s)",
                               (review_id, run_id, session_id, digest, annotation))
        return True

    def read_annotation(self, session_id: str, run_id: UUID, digest: str, review_id: UUID) -> str | None:
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT a.annotation FROM accessproof.annotations AS a JOIN accessproof.runs AS r USING (run_id) "
                "WHERE a.review_id = %s AND a.run_id = %s AND a.session_id = %s AND a.digest = %s "
                "AND r.expires_at > clock_timestamp()", (review_id, run_id, session_id, digest),
            ).fetchone()
        return row[0] if row else None


def migrate(store: PostgresStore) -> tuple[str, ...]:
    applied = []
    files = sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql"))
    if not files:
        raise ValueError("Migration files are missing")
    with store.transaction() as connection:
        connection.execute("SELECT pg_advisory_xact_lock(243813)")
        connection.execute("CREATE SCHEMA IF NOT EXISTS accessproof")
        connection.execute("CREATE TABLE IF NOT EXISTS accessproof.migrations (name text PRIMARY KEY, digest text NOT NULL)")
        existing = dict(connection.execute("SELECT name, digest FROM accessproof.migrations").fetchall())
        for path in files:
            content = path.read_bytes()
            digest = sha256(content).hexdigest()
            if path.name in existing:
                if existing[path.name] != digest:
                    raise ValueError("An applied migration differs from its recorded digest")
                continue
            connection.execute(content.decode("utf-8"))
            connection.execute("INSERT INTO accessproof.migrations VALUES (%s, %s)", (path.name, digest))
            applied.append(path.name)
    return tuple(applied)
