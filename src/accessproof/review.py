"""Bind reviewer-provided annotations to a local run."""

import hashlib
import json
import re
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, field_validator

from .browser import Fixture
from .schemas import Evidence, FixtureIdentity, Record, Verdict, now
from .verdict import assess_run


def evidence_digest(evidence: Evidence) -> str:
    data = evidence.model_dump(mode="json")
    if evidence.schema_version == "0.5":
        del data["potential_blocker"]  # Keep the historical canonical form.
    content = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class AlternativePath(Record):
    path: str = Field(min_length=1, max_length=240)
    basis: str = Field(min_length=1, max_length=2000)
    reference: str | None = Field(default=None, max_length=1200)

    @field_validator("reference")
    @classmethod
    def check_reference(cls, value: str | None) -> str | None:
        if value is None or re.fullmatch(r"step:[1-9][0-9]?", value):
            return value
        if value.startswith("source:") and value.removeprefix("source:").strip():
            return value
        raise ValueError("Provide a step index or a source excerpt")


class BlockerReview(Record):
    review_id: UUID
    run_id: UUID
    claim_id: str
    claim_scope: str
    resource_identity: FixtureIdentity
    evidence_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    reviewer_name: str = Field(min_length=1, max_length=120)
    reviewer_origin: Literal["human_post_run", "synthetic_test"]
    review_timestamp: AwareDatetime
    reviewer_observations: str = Field(min_length=1, max_length=2000)
    reviewer_opinion: str | None = Field(default=None, max_length=2000)
    follow_up_recommendations: str | None = Field(default=None, max_length=2000)
    evidence_references: tuple[int, ...] = Field(default=(), max_length=21)
    alternative_paths_considered: tuple[AlternativePath, ...] = Field(default=(), max_length=20)
    limitations: str = Field(min_length=1, max_length=2000)

    @field_validator("reviewer_name", "reviewer_observations", "limitations", mode="before")
    @classmethod
    def trim_required_text(cls, value):
        return value.strip() if isinstance(value, str) else value


class ReviewAssessment(Record):
    annotation: BlockerReview
    annotation_status: Literal["REVIEWER_STATEMENTS_UNVERIFIED"] = "REVIEWER_STATEMENTS_UNVERIFIED"
    binding_valid: bool
    binding_reason: str
    machine_verdict: Verdict


def binding_problem(evidence: Evidence, review: BlockerReview, fixture: Fixture) -> str | None:
    if (review.run_id != evidence.run_id or review.claim_id != evidence.claim.claim_id
            or review.claim_scope != evidence.claim.scope):
        return "Annotation belongs to a different run or claim."
    if (review.resource_identity != evidence.fixture or fixture.identity != evidence.fixture
            or hashlib.sha256(fixture.html).hexdigest() != fixture.identity.sha256):
        return "The annotated resource identity no longer matches the current fixture."
    if review.evidence_digest != evidence_digest(evidence):
        return "Annotation evidence digest differs from the captured run."
    if not evidence.timestamp < review.review_timestamp <= now():
        return "Annotation must be dated after evidence capture and no later than the current time."

    original = evidence.original
    steps = len(original.steps) if original else 0
    if any(not original or original.initial is None or not 0 <= index <= steps
           for index in review.evidence_references):
        return "Annotation links to an absent keyboard observation."
    for path in review.alternative_paths_considered:
        if path.reference is None:
            continue
        kind, _, anchor = path.reference.partition(":")
        if kind == "step" and not 1 <= int(anchor) <= steps:
            return "Annotation links to an absent keyboard step."
        if kind == "source" and anchor.encode("utf-8") not in fixture.html:
            return "Annotation links to a source excerpt absent from the fixture."
    return None


def assess_review(evidence: Evidence, review: BlockerReview, current_fixture: Fixture) -> ReviewAssessment:
    """Check binding and link existence while computing the machine verdict from the run alone."""
    evidence = Evidence.model_validate(evidence.model_dump())
    review = BlockerReview.model_validate(review.model_dump())
    problem = binding_problem(evidence, review, current_fixture)
    verdict, _ = assess_run(evidence.claim, evidence.fixture, evidence.termination,
                            evidence.original, evidence.replay)
    return ReviewAssessment(
        annotation=review, binding_valid=problem is None, machine_verdict=verdict,
        binding_reason=problem or "Annotation binds to the run. Its statements are unverified.",
    )
