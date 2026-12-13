"""Loopback-only reviewer workspace with a fixed route table and no extra web dependencies."""

import argparse
import asyncio
import hmac
import json
import os
import secrets
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Lock
from uuid import uuid4

from pydantic import Field
from playwright.async_api import Error as BrowserError

from .browser import browser_runtime, load_fixture
from .cloud import CloudSettings, memory_snapshot
from .gemini import GeminiPlanner, QUOTA_EXHAUSTED
from .investigation import InvestigationRequest, exploration_summary, investigate, load_evidence
from .planner import OLLAMA_PORT, ModelFailure, OllamaPlanner
from .replay import equivalent
from .report import render_report
from .review import BlockerReview, assess_review, evidence_digest
from .runner import sample_claim, write_evidence
from .schemas import Evidence, Record, Termination, now
from .verdict import supported_scope
from .workflows import DEMO_WORKFLOWS

ROOT = Path(__file__).resolve().parents[2]
ASSETS = Path(__file__).with_name("ui")
MAX_REQUEST_BYTES = 1_500_000
FILE_ROUTES = {"/": ("index.html", "text/html"), "/workspace.css": ("workspace.css", "text/css"),
               "/workspace.js": ("workspace.js", "text/javascript")}


class OfflinePlanner:
    name = "unavailable"

    async def decide(self, *args, **kwargs):
        raise ModelFailure("The configured local model is unavailable.")


class EvidenceInput(Record):
    content: str


class AnnotationInput(Record):
    evidence: Evidence
    live_proof: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    reviewer: str = Field(min_length=1, max_length=120)
    observations: str = Field(min_length=1, max_length=2000)
    recommendations: str | None = Field(default=None, max_length=2000)
    limitations: str = Field(min_length=1, max_length=2000)


class ReportInput(Record):
    evidence: Evidence
    live_proof: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    annotation: BlockerReview | None = None
    recorded: bool = False


def aligned_replay(evidence: Evidence) -> list[str]:
    """Compare the captured prefix using the engine's observation equality."""
    original, replay = evidence.original, evidence.replay
    if not original or not original.initial:
        return []
    count = 1 + len(original.steps)
    if not replay:
        return ["Unavailable"] * count
    if (original.fixture != replay.fixture or original.resource != replay.resource
            or original.resource.sha256 != original.fixture.sha256):
        return ["Mismatch"] * count
    if not replay.initial:
        return ["Incomplete"] * count
    if not equivalent(original.initial, replay.initial):
        return ["Mismatch"] * count
    alignment = ["Matched"]
    for index, step in enumerate(original.steps):
        if index >= len(replay.steps):
            alignment.append("Incomplete")
        elif (alignment[-1] == "Mismatch" or step.action != replay.steps[index].action
              or not equivalent(step.observation, replay.steps[index].observation)):
            alignment.append("Mismatch")
        else:
            alignment.append("Matched")
    return alignment


def model_ready(model: str | None) -> bool:
    if model is None:
        return False
    connection = HTTPConnection("127.0.0.1", OLLAMA_PORT, timeout=2)
    try:
        connection.request("GET", "/api/tags")
        response = connection.getresponse()
        data = json.loads(response.read(1_048_576))
        return response.status == 200 and any(row["name"] == model and row.get("digest")
                                             for row in data["models"])
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
        return False
    finally:
        connection.close()


async def browser_version() -> str | None:
    try:
        async with browser_runtime() as browser:
            return browser.version
    except (BrowserError, OSError, TimeoutError):
        return None


class CloudHTTPServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, *args):
        self.slots = BoundedSemaphore(8)
        super().__init__(*args)

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(8)
        return request, address

    def process_request(self, request, address):
        if self.slots.acquire(blocking=False):
            try:
                super().process_request(request, address)
            except Exception:
                self.slots.release()
                raise
            return
        try:
            request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nRetry-After: 5\r\n"
                            b"Content-Length: 0\r\nConnection: close\r\n\r\n")
        except OSError:
            pass
        finally:
            self.shutdown_request(request)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


def create_workspace(port: int = 8765, *, output: Path | None = None,
                     model: str | None = None, cloud: CloudSettings | None = None,
                     cloud_browser: str | None = None) -> ThreadingHTTPServer:
    if model:
        model = OllamaPlanner(model).model
    output = output or ROOT / "artifacts" / "workspace" / "runs"
    token = secrets.token_urlsafe(32)
    proof_key = secrets.token_bytes(32)
    busy = Lock()

    def sign_evidence(evidence: Evidence, session: str = "") -> str:
        value = f"{session}:{evidence_digest(evidence)}".encode("ascii")
        return hmac.digest(proof_key, value, "sha256").hex()

    def is_live(evidence: Evidence, proof: str | None, session: str) -> bool:
        return proof is not None and hmac.compare_digest(sign_evidence(evidence, session), proof)

    def packet(evidence: Evidence, recorded: bool, session: str = "") -> dict:
        result = {"evidence": evidence.model_dump(mode="json"), "coverage": exploration_summary(evidence),
                  "replay_alignment": aligned_replay(evidence), "recorded": recorded}
        if not recorded:
            result["live_proof"] = sign_evidence(evidence, session)
            result["execution"] = "cloud" if cloud else "local"
        return result

    class Handler(BaseHTTPRequestHandler):
        server_version = "ACCESSPROOF"
        sys_version = ""
        session = ""
        set_session = False

        @property
        def authority(self) -> str:
            return cloud.authority if cloud else f"127.0.0.1:{self.server.server_port}"

        @property
        def origin(self) -> str:
            return cloud.origin if cloud else f"http://{self.authority}"

        def authorize(self) -> bool:
            if self.headers.get_all("Host") != [self.authority]:
                self.send_json({"error": "Use the configured workspace origin."}, 403)
                return False
            if cloud and self.path != "/healthz":
                if not cloud.authenticated(self.headers.get("Authorization", "")):
                    self.send_json({"error": "Reviewer access is required."}, 401)
                    return False
                self.session = cloud.validate_session(self.headers.get("Cookie", "")) or ""
            return True

        def log_message(self, format, *args):
            pass

        def discard_small_rejected_body(self) -> None:
            """Let a small rejected POST receive its error before closing the connection."""
            length = self.headers.get("Content-Length", "")
            if (self.command != "POST" or self.headers.get("Transfer-Encoding")
                    or self.headers.get_all("Content-Length") != [length]
                    or not length.isascii() or not length.isdecimal() or len(length) > 4
                    or not 1 <= int(length) <= 4096):
                return
            try:
                self.connection.settimeout(0.25)
                self.rfile.read1(int(length))
            except OSError:
                pass

        def reply(self, status: int, body: bytes, content_type: str, filename: str | None = None) -> None:
            if status in {401, 403}:
                self.discard_small_rejected_body()
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                             "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            if status == 401 and cloud:
                self.send_header("WWW-Authenticate", 'Basic realm="ACCESSPROOF reviewer", charset="UTF-8"')
            if status in {429, 503} and cloud:
                self.send_header("Retry-After", "5" if status == 503 else "60")
            if self.set_session and cloud:
                self.send_header("Set-Cookie", cloud.cookie_header(self.session))
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                pass

        def send_json(self, data: dict, status: int = 200) -> None:
            self.reply(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json")

        def do_GET(self) -> None:
            if not self.authorize():
                return
            if self.path == "/healthz" and cloud:
                self.send_json({"status": "ok" if cloud_browser else "chromium_unavailable"},
                               200 if cloud_browser else 503)
            elif self.path in FILE_ROUTES:
                file, content_type = FILE_ROUTES[self.path]
                self.reply(200, (ASSETS / file).read_bytes(), content_type)
            elif self.path == "/api/config":
                demos = []
                for item in DEMO_WORKFLOWS.values():
                    claim = sample_claim(item.fixture_id)
                    example = ROOT / "examples/evidence" / f"{item.fixture_id}.json"
                    demos.append({"id": item.fixture_id, "title": item.title, "version": item.version,
                                  "excerpt": claim.source_excerpt, "task": item.task,
                                  "assertion": claim.success_assertion,
                                  "objective": item.objective.success if item.objective else None,
                                  "recorded_available": example.is_file()})
                if cloud and not self.session:
                    self.session = cloud.new_session()
                    self.set_session = True
                self.send_json({"token": cloud.sign("csrf", self.session) if cloud else token,
                                "provider": "gemini" if cloud else "ollama", "workflows": demos})
            elif self.path == "/api/readiness":
                if cloud:
                    self.send_json({"model": cloud.model, "model_ready": bool(cloud.api_key),
                                    "provider": "gemini", "browser": cloud_browser})
                else:
                    self.send_json({"model": model, "model_ready": model_ready(model),
                                    "provider": "ollama", "browser": asyncio.run(browser_version())})
            elif self.path in {f"/api/example/{key}" for key in DEMO_WORKFLOWS}:
                demo = self.path.rsplit("/", 1)[1]
                try:
                    evidence = load_evidence((ROOT / "examples/evidence" / f"{demo}.json").read_bytes())
                    if evidence.claim.scope != demo:
                        raise ValueError("Example scope differs")
                    self.send_json(packet(evidence, True))
                except (OSError, ValueError):
                    self.send_json({"error": "The recorded example is unavailable or invalid."}, 404)
            else:
                self.send_json({"error": "Unknown route."}, 404)

        def do_POST(self) -> None:
            if not self.authorize():
                return
            expected = cloud.sign("csrf", self.session) if cloud and self.session else token
            presented = self.headers.get("X-Workspace-Token", "").encode("utf-8")
            if ((cloud and not self.session) or self.headers.get_all("Origin") != [self.origin]
                    or not secrets.compare_digest(presented, expected.encode("ascii"))):
                self.send_json({"error": "Submit from this workspace page."}, 403)
                return
            length = self.headers.get("Content-Length", "")
            if (self.headers.get_all("Content-Length") != [length] or self.headers.get("Transfer-Encoding")
                    or self.headers.get_content_type() != "application/json" or not length.isascii() or not length.isdecimal()
                    or len(length) > 8 or not 0 < int(length) <= MAX_REQUEST_BYTES):
                self.send_json({"error": "The submitted JSON is missing or exceeds the size limit."}, 400)
                return
            self.connection.settimeout(8)
            try:
                if cloud and not cloud.usage.reserve_post(self.session):
                    self.send_json({"error": "Workspace request rate limit reached. Try again later."}, 429)
                    return
                body = self.rfile.read(int(length))
                if not cloud:
                    self.connection.settimeout(None)
                self.dispatch(body)
            except ValueError:
                self.send_json({"error": "Input was rejected or the evidence could not be read or saved."}, 400)
            except OSError:
                self.send_json({"error": "The workspace could not read or store the request."}, 503 if cloud else 400)

        def dispatch(self, body: bytes) -> None:
            if self.path == "/api/run":
                request = InvestigationRequest.parse_json(body)
                if request.environment not in DEMO_WORKFLOWS:
                    raise ValueError("Only demo workflows are executable here")
                claim = request.scoped_claim()
                if cloud and claim.model_dump(exclude={"reviewer_confirmation"}) != sample_claim(
                        request.environment).model_dump(exclude={"reviewer_confirmation"}):
                    self.send_json({"error": "Cloud runs use the registered synthetic claim and task."}, 400)
                    return
                if not busy.acquire(blocking=False):
                    self.send_json({"error": "An investigation is already running."}, 503 if cloud else 409)
                    return
                try:
                    fixture = load_fixture(request.environment)
                    supported = supported_scope(claim, fixture.identity)
                    if cloud:
                        if supported and (not cloud_browser or not cloud.api_key):
                            self.send_json({"error": "Gemini or Chromium is unavailable. See runtime status."}, 503)
                            return
                        if not cloud.usage.reserve_run(self.session):
                            self.send_json({"error": "Investigation rate limit reached. Try again later."}, 429)
                            return
                        planner = GeminiPlanner(cloud.model, cloud.api_key, cloud.usage.reserve_model_call)
                    else:
                        available = supported and model_ready(model)
                        planner = OllamaPlanner(model) if available else OfflinePlanner()
                    evidence = asyncio.run(investigate(request, planner))
                    write_evidence(evidence, output / f"run-{request.environment}-{evidence.run_id}.json")
                    if cloud:
                        print(json.dumps({"run_id": str(evidence.run_id), "elapsed_s": evidence.duration_s,
                                          "model_calls": planner.model_calls, "cgroup": memory_snapshot()}), flush=True)
                    status = 200
                    if cloud and evidence.failure_detail == QUOTA_EXHAUSTED:
                        status = 429
                    elif cloud and evidence.termination in {Termination.MODEL_FAILURE, Termination.BROWSER_FAILURE}:
                        status = 503
                    result = packet(evidence, False, self.session)
                    if cloud:
                        result["provider_calls"] = planner.model_calls
                    self.send_json(result, status)
                finally:
                    busy.release()
            elif self.path == "/api/import":
                self.send_json(packet(load_evidence(EvidenceInput.parse_json(body).content), True))
            elif self.path == "/api/annotate":
                request = AnnotationInput.parse_json(body)
                evidence = load_evidence(request.evidence.model_dump_json())
                if not is_live(evidence, request.live_proof, self.session):
                    self.send_json({"error": "Workspace annotations require evidence from this live session."}, 400)
                    return
                fixture = load_fixture(evidence.fixture.fixture_id)
                annotation = BlockerReview(
                    review_id=uuid4(), run_id=evidence.run_id, claim_id=evidence.claim.claim_id,
                    claim_scope=evidence.claim.scope, resource_identity=fixture.identity,
                    evidence_digest=evidence_digest(evidence), reviewer_name=request.reviewer,
                    reviewer_origin="human_post_run", review_timestamp=now(),
                    reviewer_observations=request.observations,
                    follow_up_recommendations=request.recommendations, limitations=request.limitations,
                )
                result = assess_review(evidence, annotation, fixture)
                if not result.binding_valid:
                    raise ValueError("Annotation did not bind")
                write_evidence(result, output / f"annotation-{annotation.review_id}.json")
                self.send_json(result.model_dump(mode="json"))
            elif self.path == "/api/report":
                request = ReportInput.parse_json(body)
                evidence = load_evidence(request.evidence.model_dump_json())
                review = None
                recorded = request.recorded or not is_live(evidence, request.live_proof, self.session)
                if request.annotation is not None:
                    if cloud and recorded:
                        raise ValueError("A live annotation requires the originating reviewer session")
                    review = assess_review(evidence, request.annotation, load_fixture(evidence.fixture.fixture_id))
                    if not review.binding_valid:
                        raise ValueError("Annotation did not bind")
                html = render_report(evidence, review, recorded=recorded, cloud_live=bool(cloud and not recorded))
                self.reply(200, html.encode("utf-8"), "text/html", f"accessproof-{evidence.run_id}.html")
            else:
                self.send_json({"error": "Unknown route."}, 404)

    server_class = CloudHTTPServer if cloud else ThreadingHTTPServer
    address = "0.0.0.0" if cloud and not cloud.local_development else "127.0.0.1"
    return server_class((address, port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local ACCESSPROOF workspace.")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with create_workspace(args.port, model=os.environ.get("ACCESSPROOF_LOCAL_MODEL")) as server:
        print(f"ACCESSPROOF at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
