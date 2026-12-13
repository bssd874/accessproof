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
from threading import Lock
from uuid import uuid4

from pydantic import Field
from playwright.async_api import Error as BrowserError

from .browser import browser_runtime, load_fixture
from .investigation import InvestigationRequest, exploration_summary, investigate, load_evidence
from .planner import OLLAMA_PORT, ModelFailure, OllamaPlanner
from .replay import equivalent
from .report import render_report
from .review import BlockerReview, assess_review, evidence_digest
from .runner import sample_claim, write_evidence
from .schemas import Evidence, Record, now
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


def create_workspace(port: int = 8765, *, output: Path | None = None,
                     model: str | None = None) -> ThreadingHTTPServer:
    if model:
        model = OllamaPlanner(model).model
    output = output or ROOT / "artifacts" / "workspace" / "runs"
    token = secrets.token_urlsafe(32)
    proof_key = secrets.token_bytes(32)
    busy = Lock()

    def sign_evidence(evidence: Evidence) -> str:
        return hmac.digest(proof_key, evidence_digest(evidence).encode("ascii"), "sha256").hex()

    def is_live(evidence: Evidence, proof: str | None) -> bool:
        return proof is not None and hmac.compare_digest(sign_evidence(evidence), proof)

    def packet(evidence: Evidence, recorded: bool) -> dict:
        result = {"evidence": evidence.model_dump(mode="json"), "coverage": exploration_summary(evidence),
                  "replay_alignment": aligned_replay(evidence), "recorded": recorded}
        if not recorded:
            result["live_proof"] = sign_evidence(evidence)
        return result

    class Handler(BaseHTTPRequestHandler):
        server_version = "ACCESSPROOF"

        @property
        def authority(self) -> str:
            return f"127.0.0.1:{self.server.server_port}"

        def log_message(self, format, *args):
            pass

        def reply(self, status: int, body: bytes, content_type: str, filename: str | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                             "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, data: dict, status: int = 200) -> None:
            self.reply(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json")

        def do_GET(self) -> None:
            if self.headers.get("Host") != self.authority:
                self.send_json({"error": "Use the displayed loopback URL."}, 403)
                return
            if self.path in FILE_ROUTES:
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
                self.send_json({"token": token, "workflows": demos})
            elif self.path == "/api/readiness":
                self.send_json({"model": model, "model_ready": model_ready(model),
                                "browser": asyncio.run(browser_version())})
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
            presented = self.headers.get("X-Workspace-Token", "").encode("utf-8")
            if (self.headers.get("Host") != self.authority
                    or self.headers.get("Origin") != f"http://{self.authority}"
                    or not secrets.compare_digest(presented, token.encode("ascii"))):
                self.send_json({"error": "Submit from this local workspace page."}, 403)
                return
            length = self.headers.get("Content-Length", "")
            if (self.headers.get_content_type() != "application/json" or not length.isdecimal()
                    or len(length) > 8 or not 0 < int(length) <= MAX_REQUEST_BYTES):
                self.send_json({"error": "The submitted JSON is missing or exceeds the size limit."}, 400)
                return
            self.connection.settimeout(8)
            try:
                body = self.rfile.read(int(length))
                self.connection.settimeout(None)
                self.dispatch(body)
            except (ValueError, OSError):
                self.send_json({"error": "Input was rejected or the evidence could not be read or saved."}, 400)

        def dispatch(self, body: bytes) -> None:
            if self.path == "/api/run":
                request = InvestigationRequest.parse_json(body)
                if request.environment not in DEMO_WORKFLOWS:
                    raise ValueError("Only demo workflows are executable here")
                claim = request.scoped_claim()
                if not busy.acquire(blocking=False):
                    self.send_json({"error": "A local investigation is already running."}, 409)
                    return
                try:
                    fixture = load_fixture(request.environment)
                    available = supported_scope(claim, fixture.identity) and model_ready(model)
                    planner = OllamaPlanner(model) if available else OfflinePlanner()
                    evidence = asyncio.run(investigate(request, planner))
                    write_evidence(evidence, output / f"run-{request.environment}-{evidence.run_id}.json")
                    self.send_json(packet(evidence, False))
                finally:
                    busy.release()
            elif self.path == "/api/import":
                self.send_json(packet(load_evidence(EvidenceInput.parse_json(body).content), True))
            elif self.path == "/api/annotate":
                request = AnnotationInput.parse_json(body)
                evidence = load_evidence(request.evidence.model_dump_json())
                if not is_live(evidence, request.live_proof):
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
                if request.annotation is not None:
                    review = assess_review(evidence, request.annotation, load_fixture(evidence.fixture.fixture_id))
                    if not review.binding_valid:
                        raise ValueError("Annotation did not bind")
                recorded = request.recorded or not is_live(evidence, request.live_proof)
                html = render_report(evidence, review, recorded=recorded)
                self.reply(200, html.encode("utf-8"), "text/html", f"accessproof-{evidence.run_id}.html")
            else:
                self.send_json({"error": "Unknown route."}, 404)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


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
