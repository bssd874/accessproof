import asyncio
import os
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from uuid import uuid4

from playwright.async_api import Error as BrowserError
from playwright.async_api import TimeoutError as BrowserTimeout
from pydantic import BaseModel, ValidationError

from .browser import (
    BrowserSession, ObservationFailure, activate_pointer_reference, browser_runtime, browser_session,
    load_fixture, serve_fixture,
)
from .planner import ModelFailure, Planner
from .replay import TraceCapture, equivalent, replay_matches, replay_trace
from .schemas import Claim, Decision, Evidence, ModelReply, PointerReference, Termination
from .verdict import (
    ORDERLY_INCOMPLETE, assess_run, confirmed_scope, potential_blocker_observed, preconditions_met,
    supported_scope,
)
from .workflows import WORKFLOWS


def sample_claim(fixture_id: str) -> Claim:
    workflow = WORKFLOWS.get(fixture_id)
    if workflow is None:
        raise ValueError("Choose a registered synthetic workflow")
    supported = workflow.objective is not None
    return Claim(
        claim_id=f"synthetic-{fixture_id}-keyboard",
        source_excerpt="Synthetic ACR excerpt: Users can save preferences with a keyboard."
        if supported else "Synthetic ACR excerpt: The setup process supports keyboard access.",
        criterion_id="2.1.1",
        product_version=workflow.version,
        scope=fixture_id,
        exceptions=(),
        task_description=workflow.task,
        success_assertion=workflow.objective.code if supported else "UNSPECIFIED",
    )


async def run_fixture(
    fixture_id: str, claim: Claim, planner: Planner, *,
    action_limit: int = 10, time_limit_s: float = 60,
) -> Evidence:
    if not 1 <= action_limit <= 20 or not 0 < time_limit_s <= 120:
        raise ValueError("Use 1–20 actions and a timeout greater than 0 and at most 120s")
    run_id, start = uuid4(), perf_counter()
    identity = browser_version = failure_detail = reference = original = replay = None
    original_capture = replay_capture = None
    replies: list[ModelReply] = []
    observations: list[str] = []
    termination = Termination.ACTION_BUDGET

    try:
        fixture = load_fixture(fixture_id)
        identity = fixture.identity
        if not supported_scope(claim, identity):
            termination = Termination.UNSUPPORTED_CLAIM
        elif not confirmed_scope(claim, identity):
            termination = Termination.REVIEW_REQUIRED
        else:
            original_capture = TraceCapture(identity)
            async with asyncio.timeout(time_limit_s):
                with serve_fixture(fixture) as url:
                    async with browser_runtime() as browser:
                        browser_version = browser.version
                        async with browser_session(browser, url, pointer_selector=fixture.pointer_selector,
                                                   objective=fixture.objective) as session:
                            original_capture.resource = session.resource
                            if session.resource.sha256 != identity.sha256:
                                termination = Termination.RESOURCE_MISMATCH
                            else:
                                original_capture.initial = await session.observe()
                                if not preconditions_met(original_capture.initial, fixture.objective):
                                    termination = Termination.MISSING_PRECONDITIONS
                                else:
                                    termination = await explore(session, claim, planner, original_capture,
                                                                replies, action_limit)

                        original = original_capture.trace()
                        if (original and original.steps and
                                (termination == Termination.COMPLETED or termination in ORDERLY_INCOMPLETE)):
                            replay_capture = TraceCapture(identity)
                            await replay_trace(browser, fixture, url, original, replay_capture)
                            replay = replay_capture.trace()
                            if replay and replay.resource != original.resource:
                                termination = Termination.RESOURCE_MISMATCH
                            elif not replay or not replay_matches(original, replay):
                                termination = Termination.REPLAY_MISMATCH
                            else:
                                observations.append("Recorded keyboard sequence reproduced in a clean context.")

                        if fixture.pointer_selector and original and termination in ORDERLY_INCOMPLETE:
                            async with browser_session(browser, url, pointer_selector=fixture.pointer_selector,
                                                       objective=fixture.objective) as session:
                                reference = PointerReference(resource=session.resource)
                                if session.resource != original.resource:
                                    termination = Termination.RESOURCE_MISMATCH
                                else:
                                    initial = await session.observe()
                                    reference = reference.model_copy(update={"initial": initial})
                                    if original.initial is None or not equivalent(original.initial, initial):
                                        observations.append("The pointer reference started in a different observable state.")
                                    else:
                                        reference = reference.model_copy(update={"activation_attempted": True})
                                        await activate_pointer_reference(session)
                                        final = await session.observe()
                                        reference = reference.model_copy(update={"final": final})
                                        if final.completed:
                                            observations.append("Isolated pointer activation completed the scoped assertion.")
    except (TimeoutError, BrowserTimeout):
        termination = Termination.TIMEOUT
    except ObservationFailure as error:
        termination, failure_detail = Termination.OBSERVATION_FAILURE, str(error)
    except ModelFailure as error:
        termination, failure_detail = Termination.MODEL_FAILURE, str(error)
    except (BrowserError, OSError, ValidationError, ValueError) as error:
        termination, failure_detail = Termination.BROWSER_FAILURE, type(error).__name__

    if original_capture:
        original = original_capture.trace()
    if replay_capture:
        replay = replay_capture.trace()
    if original and original.final and original.final.reference_control_visible and (
            original.final.reference_control_tab_index is not None
            and original.final.reference_control_tab_index < 0):
        observations.append("The configured reference control was visible with a negative tab index.")
    if termination == Termination.REPEATED_STATE_ACTION:
        observations.append("The planner proposed a previously repeated action from the same observable state.")
    verdict, reason = assess_run(claim, identity, termination, original, replay)
    blocker = potential_blocker_observed(claim, identity, termination, original, replay, reference)
    return Evidence(
        schema_version="0.6", run_id=run_id, claim=claim, fixture=identity, planner=planner.name,
        action_limit=action_limit, time_limit_s=time_limit_s, duration_s=round(perf_counter() - start, 3),
        browser_version=browser_version, termination=termination, verdict=verdict, reason=reason,
        failure_detail=failure_detail, original=original, replay=replay, pointer_reference=reference,
        potential_blocker="POTENTIAL_BLOCKER_OBSERVED" if blocker else None,
        observations=tuple(observations), model_replies=tuple(replies),
        limitations=("Keyboard exploration was bounded. Untried paths remain unknown.",
                     "The body digest identifies one received HTML response."),
    )


async def explore(session: BrowserSession, claim: Claim, planner: Planner, capture: TraceCapture,
                  replies: list[ModelReply], action_limit: int) -> Termination:
    observation = capture.initial
    assert observation is not None
    attempts: Counter[tuple[str, Decision]] = Counter()
    for remaining in range(action_limit, 0, -1):
        state = observation.model_dump_json(exclude={"timestamp"})
        attempted_here = tuple(action for previous_state, action in attempts if previous_state == state)
        try:
            proposal = await planner.decide(
                claim, observation, tuple(capture.steps[-6:]), remaining, attempted_here=attempted_here)
        except (ModelFailure, TimeoutError):
            raise
        except Exception as error:
            raise ModelFailure(f"The planner raised {type(error).__name__} while requesting the next action.") from error
        try:
            reply = ModelReply.model_validate(proposal)
            replies.append(reply)
            action = Decision.parse_json(reply.content)
        except (ValidationError, ValueError, TypeError):
            return Termination.INVALID_DECISION
        if action.kind == "stop":
            return Termination.PLANNER_STOPPED
        state_action = (state, action)
        if attempts[state_action] >= 2:
            return Termination.REPEATED_STATE_ACTION
        attempts[state_action] += 1
        observation = await capture.apply(session, action)
        if observation.completed:
            return Termination.COMPLETED
    return Termination.ACTION_BUDGET


def write_evidence(evidence: BaseModel, path: Path) -> None:
    """Persist a complete, new artifact without replacing previous evidence."""
    validated = type(evidence).model_validate(evidence.model_dump())
    data = (validated.model_dump_json(indent=2) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(data)
            output.close()
            os.link(temporary, path)
        finally:
            output.close()
            temporary.unlink(missing_ok=True)
