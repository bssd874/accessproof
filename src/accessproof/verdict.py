from .replay import equivalent, replay_matches
from .schemas import (
    Claim, FixtureIdentity, Observation, PointerReference, Termination, Trace, Verdict,
)
from .workflows import WORKFLOWS, Objective

ORDERLY_INCOMPLETE = frozenset({
    Termination.PLANNER_STOPPED, Termination.REPEATED_STATE_ACTION, Termination.ACTION_BUDGET,
})


def supported_scope(claim: Claim, fixture: FixtureIdentity) -> bool:
    workflow = WORKFLOWS.get(fixture.fixture_id)
    return bool(workflow and workflow.objective
                and claim.criterion_id == "2.1.1" and claim.scope == fixture.fixture_id
                and claim.product_version == fixture.version == workflow.version and not claim.exceptions
                and claim.success_assertion == workflow.objective.code)


def confirmed_scope(claim: Claim, fixture: FixtureIdentity) -> bool:
    confirmation = claim.reviewer_confirmation
    return bool(supported_scope(claim, fixture) and confirmation
                and confirmation.interpretation_confirmed and confirmation.reviewer.strip())


def preconditions_met(initial: Observation | None, objective: Objective) -> bool:
    return bool(initial and initial.assertion_text == objective.pending and not initial.completed
                and initial.focus.tag == "BODY")


def verified_pair(claim: Claim, fixture: FixtureIdentity | None, original: Trace | None,
                  replay: Trace | None) -> bool:
    return bool(fixture and confirmed_scope(claim, fixture) and original and replay
                and original.fixture == fixture and original.steps
                and all(step.action.kind in {"press", "type"} for step in original.steps)
                and preconditions_met(original.initial, WORKFLOWS[fixture.fixture_id].objective)
                and replay_matches(original, replay))


def assess_run(claim: Claim, fixture: FixtureIdentity | None, termination: Termination,
               original: Trace | None, replay: Trace | None) -> tuple[Verdict, str]:
    if termination == Termination.COMPLETED:
        if (original and original.final and original.final.completed
                and verified_pair(claim, fixture, original, replay)
                and original.final.assertion_text == WORKFLOWS[fixture.fixture_id].objective.success):
            return Verdict.NO_ISSUE_OBSERVED, "The scoped assertion succeeded on keyboard input and replay."
        return Verdict.INCONCLUSIVE, "Equivalent, verified keyboard completion is unavailable."
    return Verdict.INCONCLUSIVE, termination.value


def potential_blocker_observed(
    claim: Claim, fixture: FixtureIdentity | None, termination: Termination,
    original: Trace | None, replay: Trace | None, pointer: PointerReference | None,
) -> bool:
    if (termination not in ORDERLY_INCOMPLETE or not original or not original.initial
            or not original.final or not verified_pair(claim, fixture, original, replay)):
        return False
    final = original.final
    objective = WORKFLOWS[fixture.fixture_id].objective
    return bool(
        all(not step.observation.completed and step.observation.assertion_text == objective.pending
            for step in original.steps)
        and final.reference_control_visible and (final.reference_control_id or final.reference_control_label)
        and final.reference_control_tab_index is not None and final.reference_control_tab_index < 0
        and pointer and pointer.resource == original.resource and pointer.activation_attempted
        and pointer.initial and equivalent(pointer.initial, original.initial)
        and pointer.final and pointer.final.completed and pointer.final.assertion_text == objective.success
    )
