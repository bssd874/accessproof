import asyncio
import base64
import json
import secrets
import socket
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from io import BytesIO
from threading import Event, Thread

import pytest

from accessproof import workspace
from accessproof.cloud import CloudSettings, UsageStore
from accessproof.gemini import DEFAULT_MODEL, HOST, GeminiPlanner
from accessproof.planner import ModelFailure
from accessproof.runner import sample_claim
from accessproof.schemas import Decision, Focus, Observation, ReviewerConfirmation


def sample_observation():
    return Observation(fixture_marker="synthetic", focus=Focus(tag="BODY", element_id="", label=""),
                       visible_text="Save preferences", aria_snapshot=None, assertion_text="Pending",
                       completed=False, reference_control_visible=False, reference_control_tab_index=None)


class ProviderResponse(BytesIO):
    def __init__(self, status, payload):
        super().__init__(json.dumps(payload).encode())
        self.status = status


@pytest.mark.parametrize(("status", "text", "expected"), [
    (200, '{"kind":"press","value":"Tab"}', "Tab"),
    (200, "not JSON", "{}"),
    (200, '{"kind":"press","value":"F12"}', "{}"),
    (400, "", "rejected"),
    (401, "", "credentials"),
    (429, "", "quota exhausted"),
    (503, "", "temporarily unavailable"),
    (None, "", "timed out"),
])
def test_gemini_request_and_error_handling(monkeypatch, status, text, expected):
    from accessproof import gemini

    credential = secrets.token_urlsafe(32)
    reviewer = "A reviewer name that must remain local"
    charges = []

    class Connection:
        def __init__(self, host, timeout):
            assert host == HOST and timeout == gemini.REQUEST_TIMEOUT

        def request(self, method, path, body, headers):
            assert method == "POST" and path == f"/v1beta/models/{DEFAULT_MODEL}:generateContent"
            assert headers["x-goog-api-key"] == credential
            assert credential.encode() not in body and reviewer.encode() not in body
            payload = json.loads(body)
            assert payload["generationConfig"]["responseMimeType"] == "application/json"
            assert "Tab" in payload["generationConfig"]["responseJsonSchema"]["properties"]["value"]["enum"]
            if status is None:
                raise TimeoutError()

        def getresponse(self):
            return ProviderResponse(status, {"candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": text}]}}
            ], "modelVersion": DEFAULT_MODEL})

        def close(self):
            pass

    monkeypatch.setattr(gemini, "HTTPSConnection", Connection)
    planner = GeminiPlanner(DEFAULT_MODEL, credential, lambda: not charges.append(1))
    claim = sample_claim("B").model_copy(update={
        "reviewer_confirmation": ReviewerConfirmation(reviewer=reviewer, interpretation_confirmed=True)
    })
    coroutine = planner.decide(claim, sample_observation(), (), 10, attempted_here=())
    if status == 200:
        result = asyncio.run(coroutine)
        if expected == "{}":
            assert result.content == "{}"
        else:
            assert Decision.parse_json(result.content).value == expected
    else:
        with pytest.raises(ModelFailure, match=expected):
            asyncio.run(coroutine)
    assert charges == [1] and planner.model_calls == 1


def test_gemini_missing_key_and_budget_fail_without_transport():
    observation = sample_observation()
    claim = sample_claim("A")
    missing = GeminiPlanner(DEFAULT_MODEL, None, lambda: pytest.fail("Missing key consumed quota"))
    with pytest.raises(ModelFailure, match="configuration"):
        asyncio.run(missing.decide(claim, observation, (), 10, attempted_here=()))
    limited = GeminiPlanner(DEFAULT_MODEL, secrets.token_urlsafe(30), lambda: False)
    with pytest.raises(ModelFailure, match="quota exhausted"):
        asyncio.run(limited.decide(claim, observation, (), 10, attempted_here=()))
    assert missing.model_calls == limited.model_calls == 0
    with pytest.raises(ValueError, match="free-tier"):
        GeminiPlanner("arbitrary-model", None, lambda: True)


def test_sqlite_budget_is_atomic_and_survives_store_reopen(tmp_path):
    path = tmp_path / "ledger.sqlite"
    store = UsageStore(path, 4)
    with ThreadPoolExecutor(max_workers=8) as workers:
        results = list(workers.map(lambda _: store.reserve_model_call(), range(12)))
    assert sum(results) == 4
    assert not UsageStore(path, 4).reserve_model_call()
    assert all(store.reserve_run("first") for _ in range(4))
    assert not store.reserve_run("first")
    assert all(store.reserve_run("second") for _ in range(4))
    assert not store.reserve_run("third")


class Client:
    def __init__(self, settings):
        self.settings = settings
        self.headers = {"Authorization": "Basic " + base64.b64encode(
            f"reviewer:{settings.password}".encode()).decode()}

    def request(self, method, path, payload=None, *, headers=None, authorized=True):
        base = self.headers if authorized else {}
        body = json.dumps(payload).encode() if payload is not None else None
        if body is not None:
            base = {**base, "Content-Type": "application/json"}
        with closing(HTTPConnection(self.settings.authority, timeout=15)) as conn:
            conn.request(method, path, body, {**base, **(headers or {})})
            response = conn.getresponse()
            content = response.read().decode("utf-8")
            return response.status, dict(response.getheaders()), content

    def configure(self):
        status, headers, content = self.request("GET", "/api/config")
        assert status == 200
        cookie = headers["Set-Cookie"]
        assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
        self.headers.update({"Cookie": cookie.split(";")[0], "Origin": self.settings.origin,
                             "X-Workspace-Token": json.loads(content)["token"]})


@contextmanager
def gateway(tmp_path, *, key=None):
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    settings = CloudSettings(f"http://127.0.0.1:{port}", secrets.token_urlsafe(28),
                             DEFAULT_MODEL, key, UsageStore(tmp_path / "ledger.sqlite", 8), True)
    with workspace.create_workspace(port, cloud=settings, cloud_browser="fixture-test startup",
                                    output=tmp_path / "runs") as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        try:
            yield settings
        finally:
            server.shutdown()
            thread.join()


def run_fields(scope="D"):
    claim = sample_claim(scope)
    return {"environment": scope, "excerpt": claim.source_excerpt, "criterion": claim.criterion_id,
            "task": claim.task_description, "version": claim.product_version, "assertion": claim.success_assertion,
            "reviewer": "Synthetic reviewer", "confirmed": True}


def test_cloud_gate_preflight_and_session_bound_exports(tmp_path, monkeypatch):
    from accessproof import gemini

    async def unexpected(*args, **kwargs):
        pytest.fail("Unsupported fixture must never call Gemini")
    monkeypatch.setattr(gemini.GeminiPlanner, "decide", unexpected)
    with gateway(tmp_path) as settings:
        first, second = Client(settings), Client(settings)
        assert first.request("GET", "/api/config", authorized=False)[0] == 401
        assert first.request("GET", "/healthz", authorized=False)[0] == 200
        assert first.request("GET", "/", headers={"Host": "foreign.invalid"})[0] == 403
        first.configure()
        second.configure()
        assert first.request("POST", "/api/run", run_fields(), headers={"Origin": "https://foreign.invalid"})[0] == 403
        assert first.request("POST", "/api/run", run_fields(),
                             headers={"X-Workspace-Token": second.headers["X-Workspace-Token"]})[0] == 403
        changed = {**run_fields("A"), "excerpt": "Private customer claim"}
        assert first.request("POST", "/api/run", changed)[0] == 400
        assert first.request("POST", "/api/run", run_fields("A"))[0] == 503
        status, _, content = first.request("POST", "/api/run", run_fields())
        packet = json.loads(content)
        assert status == 200 and packet["execution"] == "cloud" and packet["recorded"] is False
        assert packet["provider_calls"] == 0
        evidence = packet["evidence"]
        assert evidence["termination"] == "UNSUPPORTED_CLAIM"
        assert evidence["original"] is None and evidence["model_replies"] == []
        report = {"evidence": evidence, "live_proof": packet["live_proof"]}
        assert "current Gemini gateway run" in first.request("POST", "/api/report", report)[2]
        assert "RECORDED EVIDENCE" in second.request("POST", "/api/report", report)[2]
        assert second.request("POST", "/api/annotate", {**report, "reviewer": "Synthetic reviewer",
                                                       "observations": "Test only", "limitations": "Synthetic"})[0] == 400
        assert first.request("GET", "/api/example/B")[0] == 200


def test_cloud_investigation_concurrency(tmp_path, monkeypatch):
    entered, release = Event(), Event()
    real = workspace.investigate

    async def hold(*args):
        entered.set()
        assert await asyncio.to_thread(release.wait, 10)
        return await real(*args)

    monkeypatch.setattr(workspace, "investigate", hold)
    with gateway(tmp_path) as settings, ThreadPoolExecutor(max_workers=1) as pool:
        first, second = Client(settings), Client(settings)
        first.configure()
        second.configure()
        pending = pool.submit(first.request, "POST", "/api/run", run_fields())
        try:
            assert entered.wait(5)
            assert second.request("POST", "/api/run", run_fields())[0] == 503
        finally:
            release.set()
        assert pending.result()[0] == 200


def test_cloud_gemini_quota_keeps_evidence_and_returns_429(tmp_path, monkeypatch):
    from accessproof import gemini

    def exhausted(*args):
        raise ModelFailure(gemini.QUOTA_EXHAUSTED)

    monkeypatch.setattr(gemini.GeminiPlanner, "_request", exhausted)
    with gateway(tmp_path, key=secrets.token_urlsafe(30)) as settings:
        client = Client(settings)
        client.configure()
        status, headers, content = client.request("POST", "/api/run", run_fields("B"))
        packet = json.loads(content)
        assert status == 429 and "Retry-After" in headers
        assert packet["recorded"] is False and packet["evidence"]["verdict"] == "INCONCLUSIVE"
        assert packet["evidence"]["termination"] == "MODEL_FAILURE"
        assert packet["provider_calls"] == 1
        assert packet["evidence"]["original"]["initial"] is not None


def test_gemini_adapter_with_real_browser_replay_and_annotation(tmp_path, monkeypatch):
    from accessproof import gemini

    keys = iter(("Tab", "Enter"))

    def response(*args):
        return {"candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"text": json.dumps({"kind": "press", "value": next(keys)})}
        ]}}], "modelVersion": DEFAULT_MODEL}

    monkeypatch.setattr(gemini.GeminiPlanner, "_request", response)
    with gateway(tmp_path, key=secrets.token_urlsafe(30)) as settings:
        client = Client(settings)
        client.configure()
        status, _, content = client.request("POST", "/api/run", run_fields("A"))
        assert status == 200
        packet = json.loads(content)
        evidence = packet["evidence"]
        assert evidence["verdict"] == "NO_ISSUE_OBSERVED"
        assert packet["coverage"]["replay"] == "Matched" and len(evidence["model_replies"]) == 2
        report = {"evidence": evidence, "live_proof": packet["live_proof"]}
        status, _, content = client.request("POST", "/api/annotate", {**report, "reviewer": "Synthetic QA",
                                                  "observations": "Synthetic QA", "limitations": "Test only"})
        assert status == 200 and json.loads(content)["binding_valid"]
        assert evidence["verdict"] == "NO_ISSUE_OBSERVED"
