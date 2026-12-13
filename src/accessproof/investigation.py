"""Structured intake and verified evidence presentation for registered workflows."""

from pydantic import Field

from .browser import load_fixture
from .planner import Planner
from .replay import replay_matches
from .runner import run_fixture
from .schemas import Claim, Evidence, Record, ReviewerConfirmation
from .workflows import WORKFLOWS


class InvestigationRequest(Record):
    environment: str
    excerpt: str = Field(min_length=1, max_length=2000)
    criterion: str
    task: str = Field(min_length=1, max_length=500)
    version: str
    assertion: str
    reviewer: str = Field(min_length=1, max_length=120)
    confirmed: bool = Field(strict=True)

    def scoped_claim(self) -> Claim:
        if self.environment not in WORKFLOWS:
            raise ValueError("Choose a registered synthetic environment.")
        if not self.confirmed or not all(value.strip() for value in (self.excerpt, self.task, self.reviewer)):
            raise ValueError("Review the structured scope and confirm it before running.")
        return Claim(claim_id=f"synthetic-{self.environment}-keyboard", source_excerpt=self.excerpt.strip(),
                     criterion_id=self.criterion, product_version=self.version,
                     scope=self.environment, exceptions=(), task_description=self.task.strip(),
                     success_assertion=self.assertion, reviewer_confirmation=ReviewerConfirmation(
                         reviewer=self.reviewer.strip(), interpretation_confirmed=True))


async def investigate(request: InvestigationRequest, planner: Planner) -> Evidence:
    return await run_fixture(request.environment, request.scoped_claim(), planner)


def load_evidence(content: bytes | str) -> Evidence:
    evidence = Evidence.parse_json(content)
    if evidence.fixture is None or load_fixture(evidence.fixture.fixture_id).identity != evidence.fixture:
        raise ValueError("Evidence does not match the current registered environment.")
    return evidence


def exploration_summary(evidence: Evidence) -> dict:
    original = evidence.original
    steps = original.steps if original else ()
    pointer = evidence.pointer_reference
    keys = list(dict.fromkeys(step.action.value for step in steps if step.action.kind == "press"))
    return {
        "action_count": len(steps),
        "distinct_keys": keys,
        "limited": len(steps) <= 1 or len(keys) <= 1,
        "assertion_id": evidence.claim.success_assertion,
        "assertion_state": original.final.assertion_text if original and original.final else None,
        "termination": evidence.termination.value,
        "replay": ("Matched" if original and evidence.replay and replay_matches(original, evidence.replay)
                   else "Did not match" if evidence.replay else "Unavailable"),
        "pointer": ("Completed" if pointer and pointer.final and pointer.final.completed
                    else "Incomplete" if pointer and pointer.activation_attempted else "Unavailable"),
        "limitation": "The recorded actions cover only the keyboard paths actually attempted. Other paths remain unknown.",
    }
