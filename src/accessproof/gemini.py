"""Google Gemini REST adapter for the registered synthetic workflows."""
import asyncio
import json
import re
from collections.abc import Callable
from http.client import HTTPSConnection, HTTPException
from time import perf_counter

from pydantic import ValidationError

from .planner import ModelFailure, SYSTEM_PROMPT
from .runner import sample_claim
from .schemas import ALLOWED_KEYS, FIXTURE_TEXT, Claim, Decision, ModelReply, Observation, Step

DEFAULT_MODEL = "gemini-3.5-flash-lite"
FREE_MODELS = frozenset({DEFAULT_MODEL, "gemini-3.1-flash-lite"})
HOST = "generativelanguage.googleapis.com"
REQUEST_TIMEOUT = 8
MAX_CALLS = 10
MAX_RESPONSE = 262_144

QUOTA_EXHAUSTED = "Gemini quota exhausted. Try again after the quota resets."
INFERENCE_UNAVAILABLE = "Gemini inference is temporarily unavailable."
MISSING_CONFIGURATION = "Gemini is unavailable until the free-tier configuration is confirmed."

ACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["press", "type", "stop"]},
        "value": {"type": "string", "enum": [*ALLOWED_KEYS, FIXTURE_TEXT, ""]},
    },
    "required": ["kind", "value"],
    "additionalProperties": False,
}


class GeminiPlanner:
    def __init__(self, model: str, api_key: str | None, charge: Callable[[], bool]) -> None:
        if model not in FREE_MODELS:
            raise ValueError("Select an explicitly verified Gemini free-tier model.")
        self.model = model
        self._api_key = api_key
        self._charge = charge
        self.model_calls = 0

    @property
    def name(self) -> str:
        return f"gemini/{self.model}"

    async def decide(self, claim: Claim, observation: Observation, recent: tuple[Step, ...],
                     remaining: int, *, attempted_here: tuple[Decision, ...]) -> ModelReply:
        if not self._api_key:
            raise ModelFailure(MISSING_CONFIGURATION)
        if self.model_calls >= MAX_CALLS:
            raise ModelFailure(QUOTA_EXHAUSTED)
        # Build the claim from the registry so user-supplied fields never reach Google.
        registered = sample_claim(claim.scope)
        state = {
            "claim": registered.source_excerpt,
            "task": registered.task_description,
            "success_assertion": registered.success_assertion,
            "observation": {
                "focus": observation.focus.model_dump(),
                "visible_text": observation.visible_text[:3000],
                "objective": observation.assertion_text,
                "completed": observation.completed,
            },
            "history": [{"action": step.action.model_dump(), "focus": step.observation.focus.model_dump(),
                         "objective": step.observation.assertion_text} for step in recent],
            "attempted_here": [action.model_dump() for action in attempted_here],
            "remaining_actions": remaining,
        }
        try:
            if not await asyncio.to_thread(self._charge):
                raise ModelFailure(QUOTA_EXHAUSTED)
        except OSError:
            raise ModelFailure(INFERENCE_UNAVAILABLE) from None
        self.model_calls += 1
        started = perf_counter()
        response = await asyncio.to_thread(self._request, state)
        try:
            candidate, = response["candidates"]
            if candidate.get("finishReason") != "STOP":
                raise ValueError("Incomplete candidate")
            parts = candidate["content"]["parts"]
            content = "".join(part["text"] for part in parts if not part.get("thought", False))
            reported = response.get("modelVersion", self.model)
            if not isinstance(reported, str) or not re.fullmatch(re.escape(self.model) + r"(?:-[a-z0-9.-]+)?",
                                                                 reported):
                raise ModelFailure(INFERENCE_UNAVAILABLE)
            # Keep malformed provider content out of evidence. The runner independently
            # rejects the resulting empty object under the same Decision schema.
            if len(content) > 1024 or self._api_key in content:
                raise ValueError("Invalid action size or content")
            action = Decision.parse_json(content).model_dump_json()
        except (KeyError, TypeError, ValueError, ValidationError, AttributeError):
            action, reported = "{}", self.model
        usage = response.get("usageMetadata", {})
        if not isinstance(usage, dict):
            usage = {}
        return ModelReply(content=action, model=reported, latency_s=round(perf_counter() - started, 3),
                          prompt_tokens=_token_count(usage.get("promptTokenCount")),
                          completion_tokens=_token_count(usage.get("candidatesTokenCount")))

    def _request(self, state: dict) -> dict:
        payload = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(state, ensure_ascii=False)}]}],
            "generationConfig": {"candidateCount": 1, "maxOutputTokens": 256,
                                 "thinkingConfig": {"thinkingLevel": "minimal"},
                                 "responseMimeType": "application/json", "responseJsonSchema": ACTION_SCHEMA},
        }
        connection = HTTPSConnection(HOST, timeout=REQUEST_TIMEOUT)
        try:
            connection.request("POST", f"/v1beta/models/{self.model}:generateContent",
                               json.dumps(payload).encode("utf-8"),
                               {"Content-Type": "application/json", "x-goog-api-key": self._api_key or ""})
            response = connection.getresponse()
            if response.status == 429:
                raise ModelFailure(QUOTA_EXHAUSTED)
            if response.status in {401, 403}:
                raise ModelFailure("Gemini rejected the server credentials or model access.")
            if response.status == 400:
                raise ModelFailure("Gemini rejected the request or server credentials.")
            if response.status != 200:
                raise ModelFailure(INFERENCE_UNAVAILABLE)
            deadline = perf_counter() + REQUEST_TIMEOUT
            body = bytearray()
            while len(body) <= MAX_RESPONSE and perf_counter() < deadline:
                chunk = response.read1(min(8192, MAX_RESPONSE + 1 - len(body)))
                if not chunk:
                    data = json.loads(body)
                    if not isinstance(data, dict):
                        break
                    return data
                body.extend(chunk)
            raise ModelFailure(INFERENCE_UNAVAILABLE)
        except TimeoutError:
            raise ModelFailure("Gemini request timed out.") from None
        except (OSError, HTTPException, ValueError):
            raise ModelFailure(INFERENCE_UNAVAILABLE) from None
        finally:
            connection.close()


def _token_count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None
