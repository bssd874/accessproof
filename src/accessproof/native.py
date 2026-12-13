"""ASGI adapter for the existing Studio contract and its serverless state."""

import asyncio
import hmac
import json
import logging
import os
import re
import shutil
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Thread
from time import perf_counter
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from psycopg import ProgrammingError
from psycopg.conninfo import conninfo_to_dict
from starlette.requests import ClientDisconnect

from .browser import load_fixture
from .chromium_package import packaged_browser_version
from .cloud import CloudSettings, memory_snapshot
from .gemini import DEFAULT_MODEL, GeminiPlanner, QUOTA_EXHAUSTED
from .investigation import InvestigationRequest, exploration_summary, investigate, load_evidence
from .postgres import LeaseBusy, PostgresStore, RateLimited, StoreUnavailable
from .report import render_report
from .review import BlockerReview, ReviewAssessment, assess_review, evidence_digest
from .runner import sample_claim
from .schemas import Evidence, Termination, now
from .workspace import ASSETS, FILE_ROUTES, MAX_REQUEST_BYTES, AnnotationInput, EvidenceInput, ReportInput, aligned_replay
from .workflows import DEMO_WORKFLOWS

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = {f"/api/example/{key}": key for key in DEMO_WORKFLOWS}
POST_ROUTES = {"/api/run", "/api/import", "/api/annotate", "/api/report"}
MAX_REPORT_BYTES = 4_000_000
LOGGER = logging.getLogger(__name__)
SECURITY_HEADERS = {
    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
}


class RequestRejected(Exception):
    def __init__(self, status: int, message: str) -> None:
        self.status = status
        self.message = message


def settings_from_environment() -> CloudSettings:
    target = os.getenv("VERCEL_ENV")
    hosted = os.getenv("VERCEL") == "1" or target is not None
    origin = os.getenv("ACCESSPROOF_PUBLIC_ORIGIN", "")
    if hosted:
        if target == "preview" and not origin:
            host = os.getenv("VERCEL_URL", "")
            if re.fullmatch(r"[a-z0-9-]+\.vercel\.app", host):
                origin = f"https://{host}"
        elif target != "preview" and not (target == "production" and origin and
                                           os.getenv("ACCESSPROOF_PUBLIC_RELEASE_APPROVED") == "true"):
            raise ValueError("Select the protected deployment target")
    dsn = os.getenv("DATABASE_URL", "")
    if not dsn:
        raise ValueError("Set the runtime database connection")
    if hosted and conninfo_to_dict(dsn).get("sslmode") != "verify-full":
        raise ValueError("Hosted connections require PostgreSQL TLS hostname verification")
    secret = os.getenv("ACCESSPROOF_SESSION_SECRET", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", secret):
        raise ValueError("Set a stable cryptographic session secret")
    daily_limit = int(os.getenv("ACCESSPROOF_DAILY_MODEL_CALLS", "40"))
    api_key = os.getenv("GEMINI_API_KEY") if os.getenv("ACCESSPROOF_FREE_TIER_CONFIRMED") == "true" else None
    return CloudSettings(origin=origin, password=os.getenv("ACCESSPROOF_REVIEWER_PASSWORD", ""),
                         model=os.getenv("GEMINI_MODEL", DEFAULT_MODEL), api_key=api_key,
                         usage=PostgresStore(dsn, daily_limit),
                         signing_key=hmac.digest(secret.encode("ascii"), b"accessproof/vercel-v24", "sha256"))


def respond(data: dict, status: int = 200, *, headers: dict | None = None) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={**SECURITY_HEADERS, **(headers or {})})


def error_response(status: int, message: str) -> JSONResponse:
    headers = {}
    if status == 401:
        headers["WWW-Authenticate"] = 'Basic realm="ACCESSPROOF reviewer", charset="UTF-8"'
    elif status in {429, 503}:
        headers["Retry-After"] = "60" if status == 429 else "5"
    return respond({"error": message}, status, headers=headers)


def header_values(request: Request, name: bytes) -> list[bytes]:
    return [value for key, value in request.scope["headers"] if key.lower() == name]


@contextmanager
def measure_scratch():
    samples = {}
    try:
        initial = shutil.disk_usage("/tmp")
    except OSError:
        yield samples
        return
    stop = Event()
    samples.update(scratch_capacity_bytes=initial.total, sampled_scratch_growth_bytes=0)

    def monitor() -> None:
        while not stop.is_set():
            samples["sampled_scratch_growth_bytes"] = max(samples["sampled_scratch_growth_bytes"],
                                                           initial.free - shutil.disk_usage("/tmp").free)
            stop.wait(0.05)

    sampler = Thread(target=monitor, daemon=True)
    sampler.start()
    try:
        yield samples
    finally:
        stop.set()
        sampler.join()
        samples["scratch_free_after_bytes"] = shutil.disk_usage("/tmp").free


async def read_json_body(request: Request) -> bytes:
    lengths = header_values(request, b"content-length")
    content_types = header_values(request, b"content-type")
    if (len(content_types) != 1 or content_types[0].split(b";", 1)[0].strip().lower() != b"application/json"
            or len(lengths) > 1 or header_values(request, b"transfer-encoding")
            or (lengths and not re.fullmatch(rb"[1-9][0-9]{0,7}", lengths[0]))):
        raise RequestRejected(400, "Expected a bounded JSON request.")
    expected = int(lengths[0]) if lengths else None
    if expected is not None and expected > MAX_REQUEST_BYTES:
        raise RequestRejected(413, "The request exceeds the size limit.")
    body = bytearray()
    try:
        async with asyncio.timeout(8):
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_REQUEST_BYTES:
                    raise RequestRejected(413, "The request exceeds the size limit.")
                body.extend(chunk)
    except TimeoutError:
        raise RequestRejected(408, "The request body timed out.") from None
    except ClientDisconnect:
        raise RequestRejected(400, "The request body was interrupted.") from None
    if not body or (expected is not None and len(body) != expected):
        raise RequestRejected(400, "Invalid request body length.")
    return bytes(body)


class Workspace:
    def __init__(self, cloud: CloudSettings) -> None:
        self.cloud = cloud
        self.store: PostgresStore = cloud.usage

    async def establish_session(self, request: Request) -> tuple[str, str]:
        cookies = header_values(request, b"cookie")
        cookie = self.cloud.validate_session(cookies[0].decode("latin-1")) if len(cookies) == 1 else None
        session_id = self.cloud.sign("session-storage", cookie) if cookie else ""
        if session_id and await asyncio.to_thread(self.store.session_valid, session_id):
            return session_id, ""
        if request.method != "GET" or request.url.path != "/api/config":
            raise RequestRejected(403, "Start or refresh your reviewer session from the workspace.")
        cookie = self.cloud.new_session()
        session_id = self.cloud.sign("session-storage", cookie)
        expires = datetime.fromtimestamp(int(cookie.split(".", 1)[0]), UTC)
        await asyncio.to_thread(self.store.create_session, session_id, expires)
        return session_id, self.cloud.cookie_header(cookie)

    def live_proof(self, session_id: str, digest: str) -> str:
        return self.cloud.sign("live-evidence", f"{session_id}:{digest}")

    def packet(self, evidence: Evidence, *, session_id: str = "", digest: str = "") -> dict:
        packet = {"evidence": evidence.model_dump(mode="json"), "coverage": exploration_summary(evidence),
                  "replay_alignment": aligned_replay(evidence), "recorded": not session_id}
        if session_id:
            packet.update(live_proof=self.live_proof(session_id, digest), execution="cloud")
        return packet

    async def authoritatively_load(self, candidate: Evidence, proof: str | None,
                                   session_id: str) -> tuple[Evidence, str]:
        digest = evidence_digest(candidate)
        if proof is None or not hmac.compare_digest(proof, self.live_proof(session_id, digest)):
            raise RequestRejected(403, "Live evidence belongs to its originating reviewer session.")
        record = await asyncio.to_thread(self.store.read_run, session_id, candidate.run_id)
        if record is None or not hmac.compare_digest(digest, record.digest):
            raise RequestRejected(404, "The evidence is unavailable in this reviewer session.")
        evidence = load_evidence(record.evidence)
        if not hmac.compare_digest(evidence_digest(evidence), digest):
            raise StoreUnavailable("Stored evidence integrity check failed.")
        return evidence, digest

    async def dispatch(self, request: Request) -> Response:
        if header_values(request, b"host") != [self.cloud.authority.encode("ascii")]:
            raise RequestRejected(403, "Use the configured workspace origin.")
        path = request.url.path
        if path == "/healthz" and request.method == "GET":
            return respond({"status": "ok"})
        authorization = header_values(request, b"authorization")
        if len(authorization) != 1 or not self.cloud.authenticated(authorization[0].decode("latin-1")):
            raise RequestRejected(401, "Reviewer access is required.")
        if request.method == "GET":
            return await self.get(request, path)
        if path not in POST_ROUTES:
            raise RequestRejected(404, "Unknown route.")
        if header_values(request, b"origin") != [self.cloud.origin.encode("ascii")]:
            raise RequestRejected(403, "Submit from this workspace page.")
        session_id, _ = await self.establish_session(request)
        tokens = header_values(request, b"x-workspace-token")
        if len(tokens) != 1 or not hmac.compare_digest(tokens[0], self.cloud.sign("csrf", session_id).encode("ascii")):
            raise RequestRejected(403, "Submit from this workspace page.")
        await asyncio.to_thread(self.store.reserve_post, session_id)
        return await self.post(path, await read_json_body(request), session_id)

    async def get(self, request: Request, path: str) -> Response:
        if path in FILE_ROUTES:
            file, content_type = FILE_ROUTES[path]
            return Response((ASSETS / file).read_bytes(), media_type=content_type, headers=SECURITY_HEADERS)
        if path == "/api/config":
            session_id, cookie = await self.establish_session(request)
            workflows = []
            for item in DEMO_WORKFLOWS.values():
                claim = sample_claim(item.fixture_id)
                workflows.append({"id": item.fixture_id, "title": item.title, "version": item.version,
                                  "excerpt": claim.source_excerpt, "task": item.task,
                                  "assertion": claim.success_assertion,
                                  "objective": item.objective.success if item.objective else None,
                                  "recorded_available": (ROOT / "examples/evidence" / f"{item.fixture_id}.json").is_file()})
            return respond({"token": self.cloud.sign("csrf", session_id), "provider": "gemini", "workflows": workflows},
                           headers={"Set-Cookie": cookie} if cookie else None)
        if path == "/api/readiness":
            await self.establish_session(request)
            browser = packaged_browser_version()
            return respond({"model": self.cloud.model, "model_ready": bool(self.cloud.api_key), "provider": "gemini",
                            "browser": f"{browser} packaged" if browser else None})
        if path in EXAMPLES:
            demo = EXAMPLES[path]
            evidence = load_evidence((ROOT / "examples/evidence" / f"{demo}.json").read_bytes())
            if evidence.claim.scope == demo:
                return respond(self.packet(evidence))
        if path.startswith("/api/evidence/"):
            return await self.download_evidence(request, path.removeprefix("/api/evidence/"))
        raise RequestRejected(404, "Unknown route.")

    async def download_evidence(self, request: Request, run: str) -> Response:
        session_id, _ = await self.establish_session(request)
        try:
            run_id = UUID(run)
        except ValueError:
            raise RequestRejected(404, "Evidence is unavailable in this reviewer session.") from None
        record = await asyncio.to_thread(self.store.read_run, session_id, run_id)
        if record is None:
            raise RequestRejected(404, "Evidence is unavailable in this reviewer session.")
        evidence = load_evidence(record.evidence)
        if not hmac.compare_digest(record.digest, evidence_digest(evidence)):
            raise StoreUnavailable("Stored evidence integrity check failed.")
        return Response(record.evidence, media_type="application/json",
                        headers={**SECURITY_HEADERS, "Content-Disposition": f'attachment; filename="accessproof-{run_id}.json"'})

    async def post(self, path: str, body: bytes, session_id: str) -> Response:
        if path == "/api/run":
            return await self.run(InvestigationRequest.parse_json(body), session_id)
        if path == "/api/import":
            evidence = load_evidence(EvidenceInput.parse_json(body).content)
            if evidence.claim.scope not in DEMO_WORKFLOWS:
                raise ValueError("Choose a registered demo workflow")
            return respond(self.packet(evidence))
        if path == "/api/annotate":
            return await self.annotate(AnnotationInput.parse_json(body), session_id)
        return await self.report(ReportInput.parse_json(body), session_id)

    async def run(self, request: InvestigationRequest, session_id: str) -> Response:
        if request.environment not in DEMO_WORKFLOWS or request.scoped_claim().model_dump(
                exclude={"reviewer_confirmation"}) != sample_claim(request.environment).model_dump(
                    exclude={"reviewer_confirmation"}):
            raise RequestRejected(400, "Use the registered synthetic claim and task.")
        if DEMO_WORKFLOWS[request.environment].objective and (not self.cloud.api_key or not packaged_browser_version()):
            raise RequestRejected(503, "Gemini or Chromium is unavailable.")
        lease = await asyncio.to_thread(self.store.acquire_run, session_id)
        started = perf_counter()
        planner = GeminiPlanner(self.cloud.model, self.cloud.api_key, lambda: self.store.reserve_model_call(lease))
        try:
            with measure_scratch() as scratch:
                evidence = await investigate(request, planner)
            digest = evidence_digest(evidence)
            await asyncio.to_thread(self.store.save_run, lease, evidence.run_id, digest, evidence.model_dump_json())
        finally:
            try:
                await asyncio.to_thread(self.store.release_run, lease)
            except StoreUnavailable:
                LOGGER.warning("Investigation lease release deferred to expiry")
        runtime = {"elapsed_seconds": round(perf_counter() - started, 3), "cgroup": memory_snapshot(), **scratch}
        LOGGER.info("accessproof_investigation %s", json.dumps({"run_id": str(evidence.run_id),
                   "provider_calls": planner.model_calls, **runtime}))
        packet = self.packet(evidence, session_id=session_id, digest=digest)
        packet["provider_calls"] = planner.model_calls
        packet["runtime_metrics"] = runtime
        if evidence.failure_detail == QUOTA_EXHAUSTED:
            return respond(packet, 429, headers={"Retry-After": "60"})
        if evidence.termination in {Termination.MODEL_FAILURE, Termination.BROWSER_FAILURE}:
            return respond(packet, 503, headers={"Retry-After": "5"})
        return respond(packet)

    async def annotate(self, annotated: AnnotationInput, session_id: str) -> Response:
        evidence, digest = await self.authoritatively_load(annotated.evidence, annotated.live_proof, session_id)
        fixture = load_fixture(evidence.claim.scope)
        annotation = BlockerReview(
            review_id=uuid4(), run_id=evidence.run_id, claim_id=evidence.claim.claim_id,
            claim_scope=evidence.claim.scope, resource_identity=fixture.identity, evidence_digest=digest,
            reviewer_name=annotated.reviewer, reviewer_origin="human_post_run", review_timestamp=now(),
            reviewer_observations=annotated.observations, follow_up_recommendations=annotated.recommendations,
            limitations=annotated.limitations,
        )
        review = assess_review(evidence, annotation, fixture)
        if not review.binding_valid:
            raise ValueError("Evidence annotation did not bind")
        if not await asyncio.to_thread(self.store.save_annotation, session_id, evidence.run_id, digest,
                                       annotation.review_id, review.model_dump_json()):
            raise RequestRejected(404, "Evidence is unavailable in this reviewer session.")
        return respond(review.model_dump(mode="json"))

    async def report(self, requested: ReportInput, session_id: str) -> Response:
        review = None
        if requested.recorded:
            if requested.live_proof or requested.annotation or requested.evidence.claim.scope not in DEMO_WORKFLOWS:
                raise RequestRejected(403, "Recorded exports use registered recorded evidence.")
            evidence = load_evidence(requested.evidence.model_dump_json())
        else:
            evidence, digest = await self.authoritatively_load(requested.evidence, requested.live_proof, session_id)
            if requested.annotation:
                stored = await asyncio.to_thread(self.store.read_annotation, session_id, evidence.run_id, digest,
                                                 requested.annotation.review_id)
                if stored is None:
                    raise RequestRejected(404, "The annotation is unavailable in this reviewer session.")
                persisted = ReviewAssessment.parse_json(stored)
                if persisted.annotation != requested.annotation:
                    raise RequestRejected(403, "The supplied annotation differs from the saved annotation.")
                review = assess_review(evidence, persisted.annotation, load_fixture(evidence.claim.scope))
                if not review.binding_valid:
                    raise ValueError("Evidence annotation did not bind")
        html = render_report(evidence, review, recorded=requested.recorded, cloud_live=not requested.recorded).encode()
        if len(html) > MAX_REPORT_BYTES:
            raise RequestRejected(413, "The HTML export exceeds the size limit.")
        return Response(html, media_type="text/html",
                        headers={**SECURITY_HEADERS, "Content-Disposition": f'attachment; filename="accessproof-{evidence.run_id}.html"'})


def create_app(cloud: CloudSettings | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    if cloud is None:
        try:
            cloud = settings_from_environment()
        except (ValueError, ProgrammingError):
            cloud = None
    workspace = Workspace(cloud) if cloud else None

    @app.api_route("/{path:path}", methods=["GET", "POST"])
    async def studio(request: Request) -> Response:
        if workspace is None:
            return error_response(503, "The workspace is unavailable.")
        try:
            return await workspace.dispatch(request)
        except RequestRejected as rejected:
            return error_response(rejected.status, rejected.message)
        except RateLimited:
            return error_response(429, "The workspace rate limit was reached.")
        except LeaseBusy:
            return error_response(503, "An investigation is already running.")
        except StoreUnavailable:
            return error_response(503, "Evidence or quota storage is unavailable.")
        except (ValueError, RecursionError):
            return error_response(400, "The submitted input or evidence is invalid.")

    return app
