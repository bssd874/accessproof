import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

ALLOWED_KEYS = ("Tab", "Shift+Tab", "Enter", "Space", "Escape",
                "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "Home", "End")
FIXTURE_TEXT = "synthetic note"
VERSION = "1.0"
SAVED = "Preferences saved."
PENDING = "Preferences pending."


def now() -> datetime:
    return datetime.now(UTC)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("JSON object fields must be unique")
    return fields


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @classmethod
    def parse_json(cls, content: bytes | str) -> Self:
        return cls.model_validate(json.loads(content, object_pairs_hook=_unique_fields))


class ReviewerConfirmation(Record):
    reviewer: str = Field(min_length=1, max_length=120)
    interpretation_confirmed: bool = Field(strict=True)


class Claim(Record):
    claim_id: str = Field(min_length=1, max_length=120)
    source_excerpt: str = Field(min_length=1, max_length=2000)
    criterion_id: str = Field(min_length=1, max_length=24)
    product_version: str = Field(min_length=1, max_length=80)
    scope: str = Field(min_length=1, max_length=120)
    exceptions: tuple[str, ...] = Field(max_length=8)
    task_description: str = Field(min_length=1, max_length=500)
    success_assertion: str = Field(min_length=1, max_length=120)
    reviewer_confirmation: ReviewerConfirmation | None = None


class Decision(Record):
    kind: Literal["press", "type", "stop"]
    value: str = Field(max_length=40)

    @model_validator(mode="after")
    def validate_value(self) -> "Decision":
        if self.kind == "press" and self.value in ALLOWED_KEYS:
            return self
        if self.kind == "type" and self.value == FIXTURE_TEXT:
            return self
        if self.kind == "stop" and self.value == "":
            return self
        raise ValueError("Action value is outside the fixture allowlist")


class ModelReply(Record):
    model_config = ConfigDict(revalidate_instances="always")

    content: str = Field(max_length=4096)
    model: str
    latency_s: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    model_manifest_digest: str | None = None


class Focus(Record):
    tag: str
    element_id: str
    label: str
    expanded: bool | None = None


class Observation(Record):
    timestamp: datetime = Field(default_factory=now)
    fixture_marker: str
    focus: Focus
    visible_text: str
    aria_snapshot: str | None
    assertion_text: str
    completed: bool
    reference_control_id: str = ""
    reference_control_label: str = ""
    reference_control_visible: bool
    reference_control_tab_index: int | None


class ActionAttempt(Record):
    timestamp: datetime
    action: Decision


class Step(ActionAttempt):
    observation: Observation


class FixtureIdentity(Record):
    fixture_id: str
    version: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class DocumentReceipt(Record):
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size_bytes: int = Field(gt=0)


class Trace(Record):
    fixture: FixtureIdentity
    resource: DocumentReceipt
    initial: Observation | None = None
    steps: tuple[Step, ...] = ()
    unverified_action: ActionAttempt | None = None

    @property
    def final(self) -> Observation | None:
        return self.steps[-1].observation if self.steps else self.initial


class PointerReference(Record):
    resource: DocumentReceipt
    initial: Observation | None = None
    activation_attempted: bool = False
    final: Observation | None = None


class Termination(StrEnum):
    COMPLETED = "COMPLETED"
    UNSUPPORTED_CLAIM = "UNSUPPORTED_CLAIM"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    MISSING_PRECONDITIONS = "MISSING_PRECONDITIONS"
    PLANNER_STOPPED = "PLANNER_STOPPED"
    INVALID_DECISION = "INVALID_DECISION"
    MODEL_FAILURE = "MODEL_FAILURE"
    ACTION_BUDGET = "ACTION_BUDGET"
    TIMEOUT = "TIMEOUT"
    BROWSER_FAILURE = "BROWSER_FAILURE"
    OBSERVATION_FAILURE = "OBSERVATION_FAILURE"
    REPEATED_STATE_ACTION = "REPEATED_STATE_ACTION"
    RESOURCE_MISMATCH = "RESOURCE_MISMATCH"
    REPLAY_MISMATCH = "REPLAY_MISMATCH"


class Verdict(StrEnum):
    NO_ISSUE_OBSERVED = "NO_ISSUE_OBSERVED"
    INCONCLUSIVE = "INCONCLUSIVE"


class Evidence(Record):
    schema_version: Literal["0.5", "0.6"]
    run_id: UUID
    timestamp: datetime = Field(default_factory=now)
    claim: Claim
    fixture: FixtureIdentity | None
    planner: str
    action_limit: int
    time_limit_s: float
    duration_s: float
    browser_version: str | None = None
    termination: Termination
    verdict: Verdict
    reason: str
    failure_detail: str | None = None
    original: Trace | None = None
    replay: Trace | None = None
    pointer_reference: PointerReference | None = None
    potential_blocker: Literal["POTENTIAL_BLOCKER_OBSERVED"] | None = None
    observations: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    model_replies: tuple[ModelReply, ...] = ()

    @model_validator(mode="after")
    def validate_run(self) -> "Evidence":
        from .verdict import assess_run, potential_blocker_observed

        if self.timestamp.tzinfo is None:
            raise ValueError("The run timestamp must include a timezone")
        computed, _ = assess_run(self.claim, self.fixture, self.termination, self.original, self.replay)
        if computed != self.verdict:
            raise ValueError("Stored machine verdict conflicts with the verified run and replay")
        if self.potential_blocker is not None and (
                self.schema_version != "0.6" or self.verdict != Verdict.INCONCLUSIVE
                or not potential_blocker_observed(self.claim, self.fixture, self.termination,
                                                  self.original, self.replay, self.pointer_reference)):
            raise ValueError("The recorded traces do not support the potential-blocker flag")
        return self
