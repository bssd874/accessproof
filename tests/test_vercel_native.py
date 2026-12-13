"""Real local PostgreSQL and browser tests with controlled Gemini transport."""

import asyncio
import importlib.util
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier, Event
from uuid import uuid4

import httpx
import pytest
from psycopg.conninfo import conninfo_to_dict

from accessproof.cloud import CloudSettings
from accessproof.gemini import DEFAULT_MODEL, QUOTA_EXHAUSTED, GeminiPlanner
from accessproof.native import MAX_REQUEST_BYTES, create_app, settings_from_environment
from accessproof.planner import ModelFailure
from accessproof.postgres import LeaseBusy, LeaseLost, PostgresStore, RateLimited, StoreUnavailable, migrate
from accessproof.runner import sample_claim

ORIGIN = "https://accessproof.test"
PASSWORD = "synthetic-test-password-ACCESSPROOF"
AUTH = ("reviewer", PASSWORD)


@pytest.fixture
def store():
    dsn = os.getenv("ACCESSPROOF_TEST_DATABASE_URL")
    if dsn is None:
        pytest.skip("This test needs the disposable local PostgreSQL database")
    params = conninfo_to_dict(dsn)
    if params.get("host") not in {"127.0.0.1", "localhost", "accessproof-v24-pg-local"} or (
            params.get("hostaddr") or params.get("dbname") != "accessproof_test"):
        pytest.fail("Integration tests require a disposable local accessproof_test database")
    database = PostgresStore(dsn)
    migrate(database)
    with database.transaction() as connection:
        connection.execute("TRUNCATE accessproof.sessions, accessproof.quotas CASCADE")
    return database


def new_session(store):
    session_id = uuid4().hex + uuid4().hex
    store.create_session(session_id, datetime.now(UTC) + timedelta(minutes=20))
    return session_id


def owners(store):
    return CloudSettings(ORIGIN, PASSWORD, DEFAULT_MODEL, "synthetic-provider-key", store,
                         signing_key=b"synthetic-integration-signing-key")


def reviewer(app, *, cookies=None):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN, auth=AUTH, cookies=cookies)


async def start_session(client):
    result = await client.get("/api/config")
    assert result.status_code == 200
    return {"Origin": ORIGIN, "X-Workspace-Token": result.json()["token"]}


def claim_data(case):
    claim = sample_claim(case)
    return {"environment": case, "excerpt": claim.source_excerpt, "criterion": claim.criterion_id,
            "task": claim.task_description, "version": claim.product_version, "assertion": claim.success_assertion,
            "reviewer": "Synthetic integration test", "confirmed": True}


def decision(key):
    return {"kind": "press", "value": key} if key else {"kind": "stop", "value": ""}


def model_reply(key):
    return {"modelVersion": DEFAULT_MODEL, "candidates": [{"finishReason": "STOP",
            "content": {"parts": [{"text": json.dumps(decision(key))}]}}]}


def race(count, work):
    start = Barrier(count)

    def simultaneous(index):
        start.wait(timeout=12)
        return work(index)

    with ThreadPoolExecutor(max_workers=count) as executor:
        return list(executor.map(simultaneous, range(count)))


def test_migration_is_idempotent_and_daily_and_per_run_caps_are_atomic(store):
    assert migrate(PostgresStore(store.dsn)) == ()
    first, second = new_session(store), new_session(store)
    for owner in [first] * 4:
        lease = store.acquire_run(owner)
        try:
            assert sum(race(16, lambda _: PostgresStore(store.dsn).reserve_model_call(lease))) == 10
        finally:
            store.release_run(lease)
    fresh = PostgresStore(store.dsn)
    lease = fresh.acquire_run(second)
    assert not any(race(8, lambda _: fresh.reserve_model_call(lease)))
    fresh.release_run(lease)
    with store.transaction() as connection:
        assert connection.execute("SELECT attempts FROM accessproof.quotas WHERE kind='model'").fetchone() == (40,)


def test_hourly_limits_roll_back_the_global_charge_and_preserve_counts(store):
    first, second = new_session(store), new_session(store)
    for _ in range(4):
        store.release_run(store.acquire_run(first))
    with pytest.raises(RateLimited):
        store.acquire_run(first)
    for _ in range(4):
        store.release_run(store.acquire_run(second))
    with pytest.raises(RateLimited):
        store.acquire_run(new_session(store))

    for _ in range(25):
        store.reserve_post(first)

    def reserve(_):
        try:
            PostgresStore(store.dsn).reserve_post(first)
            return True
        except RateLimited:
            return False

    assert sum(race(12, reserve)) == 5
    with store.transaction() as connection:
        counts = dict(connection.execute("SELECT kind, attempts FROM accessproof.quotas WHERE principal='global'"))
    assert counts == {"session": 3, "post": 30, "run": 8}


def test_only_one_lease_is_active_and_expiry_fences_a_stale_owner(store):
    ids = [new_session(store) for _ in range(8)]

    def acquire(index):
        try:
            return PostgresStore(store.dsn).acquire_run(ids[index])
        except LeaseBusy:
            return None

    first, = [lease for lease in race(len(ids), acquire) if lease]
    with store.transaction() as connection:
        connection.execute("UPDATE accessproof.investigation_lease SET expires_at = now() - interval '1 second'")
    replacement = store.acquire_run(ids[0])
    store.release_run(first)
    with pytest.raises(LeaseBusy):
        store.acquire_run(ids[1])
    with pytest.raises(LeaseLost):
        store.reserve_model_call(first)
    with pytest.raises(LeaseLost):
        store.save_run(first, uuid4(), "a" * 64, "{}")
    assert store.reserve_model_call(replacement)
    store.release_run(replacement)


def test_reviewer_credentials_host_origin_csrf_and_body_limits(store):
    async def exercise():
        app = create_app(owners(store))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as anonymous:
            assert (await anonymous.get("/healthz")).json() == {"status": "ok"}
            for path in ("/", "/workspace.js", "/api/config", "/api/example/A", f"/api/evidence/{uuid4()}"):
                assert (await anonymous.get(path)).status_code == 401
            for path in ("/api/run", "/api/import", "/api/annotate", "/api/report"):
                assert (await anonymous.post(path, json={})).status_code == 401

        async with reviewer(app) as client:
            assert (await client.get("/", headers={"Host": "wrong.test", "X-Forwarded-Host": "accessproof.test"})).status_code == 403
            assert (await client.get("/", headers=[("Host", "accessproof.test"), ("Host", "accessproof.test")])).status_code == 403
            assert (await client.get("/", headers={"X-Forwarded-Host": "ignored.test"})).status_code == 200
            assert (await client.get("/api/config", auth=("reviewer", "wrong"))).status_code == 401
            config = await client.get("/api/config")
            cookie = config.headers["set-cookie"]
            assert all(field in cookie for field in ("__Host-accessproof=", "Path=/", "Secure", "HttpOnly", "SameSite=Strict"))
            headers = {"Origin": ORIGIN, "X-Workspace-Token": config.json()["token"]}
            for modified in ({"Origin": "https://wrong.test"}, {"X-Workspace-Token": "wrong"}):
                assert (await client.post("/api/run", headers={**headers, **modified}, json=claim_data("D"))).status_code == 403
            assert (await client.post("/api/run", headers=[*headers.items(), ("Origin", ORIGIN)],
                                      json=claim_data("D"))).status_code == 403
            assert (await client.post("/api/run", headers={"X-Workspace-Token": headers["X-Workspace-Token"],
                                        "X-Forwarded-Origin": ORIGIN}, json=claim_data("D"))).status_code == 403
            assert (await client.post("/api/run", headers={**headers, "Content-Length": str(MAX_REQUEST_BYTES + 1)},
                                      json={})).status_code == 413
            assert (await client.post("/api/run", headers=headers, content=b"{}")).status_code == 400
            with store.transaction() as connection:
                connection.execute("UPDATE accessproof.sessions SET expires_at = now() - interval '1 second'")
            assert (await client.post("/api/run", headers=headers, json=claim_data("D"))).status_code == 403
            refreshed = await start_session(client)
            assert refreshed != headers

    asyncio.run(exercise())


def test_wrong_vercel_target_and_missing_tls_fail_closed(monkeypatch):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.delenv("ACCESSPROOF_PUBLIC_RELEASE_APPROVED", raising=False)
    with pytest.raises(ValueError, match="deployment target"):
        settings_from_environment()
    monkeypatch.setenv("VERCEL_ENV", "preview")
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres@accessproof-v24-pg-local/accessproof_test")
    with pytest.raises(ValueError, match="TLS"):
        settings_from_environment()


def test_native_entrypoint_serves_the_studio_and_loads_runtime_configuration(store, monkeypatch):
    for key in ("VERCEL", "VERCEL_ENV", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    for key, value in {"DATABASE_URL": store.dsn, "ACCESSPROOF_PUBLIC_ORIGIN": ORIGIN,
                       "ACCESSPROOF_REVIEWER_PASSWORD": PASSWORD,
                       "ACCESSPROOF_SESSION_SECRET": "test_" * 9}.items():
        monkeypatch.setenv(key, value)
    code = Path(__file__).resolve().parents[1] / "app.py"
    spec = importlib.util.spec_from_file_location("accessproof_vercel_entrypoint", code)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    async def exercise():
        async with reviewer(module.app) as client:
            page = await client.get("/")
            assert page.status_code == 200 and "<title>ACCESSPROOF · Investigation Studio</title>" in page.text
            config = await client.get("/api/config")
            assert [item["id"] for item in config.json()["workflows"]] == list("ABCD")
            readiness = await client.get("/api/readiness")
            assert readiness.json()["model_ready"] is False

    asyncio.run(exercise())


def test_registered_runs_persist_and_exports_bind_to_the_reviewer(store, monkeypatch):
    actions = iter(["Tab", "Enter", "Tab", "Tab", "Tab", "", "Tab", "Enter", "Tab", "Enter"])
    provider_calls = []

    def controlled_request(planner, state):
        provider_calls.append(state["claim"])
        with store.transaction() as connection:
            charged, = connection.execute("SELECT attempts FROM accessproof.quotas WHERE kind='model'").fetchone()
        assert charged == len(provider_calls)
        return model_reply(next(actions))

    monkeypatch.setattr(GeminiPlanner, "_request", controlled_request)

    async def exercise():
        async with reviewer(create_app(owners(store))) as client:
            headers = await start_session(client)
            readiness = (await client.get("/api/readiness")).json()
            assert readiness["model_ready"] and readiness["browser"] == "158.0.8127.0 packaged"
            records = {}
            for case, verdict, calls in (("A", "NO_ISSUE_OBSERVED", 2), ("B", "INCONCLUSIVE", 4),
                                         ("C", "NO_ISSUE_OBSERVED", 4), ("D", "INCONCLUSIVE", 0)):
                run = await client.post("/api/run", headers=headers, json=claim_data(case))
                assert run.status_code == 200, run.json()
                packet = records[case] = run.json()
                assert not packet["recorded"] and packet["provider_calls"] == calls
                assert packet["evidence"]["verdict"] == verdict
                if case != "D":
                    assert packet["evidence"]["browser_version"] == "158.0.8127.0"
                    assert packet["coverage"]["replay"] == "Matched"
                print(json.dumps({"fixture": case, "gemini_transport": "controlled", "status": run.status_code,
                                  "verdict": packet["evidence"]["verdict"], "provider_calls": calls,
                                  "browser": packet["evidence"]["browser_version"],
                                  "coverage": packet["coverage"], "runtime": packet["runtime_metrics"]}))
            assert records["B"]["coverage"]["pointer"] == "Completed"
            assert records["D"]["evidence"]["original"] is None
            assert records["D"]["evidence"]["browser_version"] is None
            assert records["D"]["evidence"]["termination"] == "UNSUPPORTED_CLAIM"
            assert len(provider_calls) == 10
            run = records["B"]
            run_id = run["evidence"]["run_id"]
            cookies = client.cookies

        fresh_app = create_app(owners(PostgresStore(store.dsn)))
        fields = {"evidence": run["evidence"], "live_proof": run["live_proof"]}
        annotation = {**fields, "reviewer": "Synthetic reviewer", "observations": "Observed an incomplete sequence",
                      "limitations": "Only the captured keyboard paths were investigated."}
        async with reviewer(fresh_app, cookies=cookies) as owner, reviewer(fresh_app) as other:
            assert (await start_session(owner)) == headers
            other_headers = await start_session(other)
            assert (await other.get(f"/api/evidence/{run_id}")).status_code == 404
            assert (await other.post("/api/report", headers=other_headers, json=fields)).status_code == 403
            assert (await other.post("/api/annotate", headers=other_headers, json=annotation)).status_code == 403
            download = await owner.get(f"/api/evidence/{run_id}")
            assert download.status_code == 200 and "attachment" in download.headers["content-disposition"]
            assert download.json() == run["evidence"]
            mutated = {**fields, "evidence": {**run["evidence"], "reason": "changed"}}
            assert (await owner.post("/api/report", headers=headers, json=mutated)).status_code == 403
            saved = await owner.post("/api/annotate", headers=headers, json=annotation)
            assert saved.status_code == 200 and saved.json()["binding_valid"]
            persisted = saved.json()["annotation"]
            html = await owner.post("/api/report", headers=headers, json={**fields, "annotation": persisted})
            assert html.status_code == 200 and "current Gemini gateway run" in html.text
            assert "Observed an incomplete sequence" in html.text and "attachment" in html.headers["content-disposition"]
            forged = {**persisted, "reviewer_observations": "Modified after storage"}
            assert (await owner.post("/api/report", headers=headers, json={**fields, "annotation": forged})).status_code == 403
            recorded = await other.get("/api/example/A")
            report = await other.post("/api/report", headers=other_headers,
                                      json={"evidence": recorded.json()["evidence"], "recorded": True})
            assert report.status_code == 200 and recorded.json()["recorded"]

    asyncio.run(exercise())


def test_concurrent_http_run_and_provider_429_preserve_evidence(store, monkeypatch):
    entered = Event()
    release = Event()

    def controlled_rate_limit(planner, state):
        entered.set()
        assert release.wait(10)
        raise ModelFailure(QUOTA_EXHAUSTED)

    monkeypatch.setattr(GeminiPlanner, "_request", controlled_rate_limit)

    async def exercise():
        async with reviewer(create_app(owners(store))) as first, reviewer(create_app(owners(store))) as second:
            first_headers, second_headers = await start_session(first), await start_session(second)
            running = asyncio.create_task(first.post("/api/run", headers=first_headers, json=claim_data("A")))
            try:
                assert await asyncio.to_thread(entered.wait, 15)
                busy = await second.post("/api/run", headers=second_headers, json=claim_data("A"))
                assert busy.status_code == 503 and "already running" in busy.json()["error"]
            finally:
                release.set()
                response = await running
            packet = response.json()
            assert response.status_code == 429 and packet["provider_calls"] == 1
            assert packet["evidence"]["verdict"] == "INCONCLUSIVE"
            assert (await first.get(f"/api/evidence/{packet['evidence']['run_id']}")).status_code == 200

    asyncio.run(exercise())


def test_storage_reservation_failure_prevents_provider_request(store, monkeypatch):
    def unavailable(*args):
        raise StoreUnavailable("Controlled database outage")

    def unexpected_request(*args):
        pytest.fail("Provider request escaped a failed quota reservation")

    monkeypatch.setattr(PostgresStore, "reserve_model_call", unavailable)
    monkeypatch.setattr(GeminiPlanner, "_request", unexpected_request)

    async def exercise():
        async with reviewer(create_app(owners(store))) as client:
            headers = await start_session(client)
            result = await client.post("/api/run", headers=headers, json=claim_data("A"))
            assert result.status_code == 503
            assert result.json()["provider_calls"] == 0
            assert result.json()["evidence"]["verdict"] == "INCONCLUSIVE"

    asyncio.run(exercise())
