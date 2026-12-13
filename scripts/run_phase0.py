import argparse
import asyncio
import os
from pathlib import Path

from pydantic import ValidationError
from pydantic_core import PydanticSerializationError

from accessproof.browser import FIXTURE_IDS
from accessproof.investigation import exploration_summary
from accessproof.planner import OllamaPlanner
from accessproof.runner import run_fixture, sample_claim, write_evidence
from accessproof.schemas import Claim, ReviewerConfirmation


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one approved synthetic Phase 0.6 workflow.")
    parser.add_argument("fixture", choices=FIXTURE_IDS)
    parser.add_argument("--model", default=os.environ.get("ACCESSPROOF_LOCAL_MODEL"))
    parser.add_argument("--claim-json", type=Path, help="Structured claim with a synthetic ACR excerpt")
    parser.add_argument("--reviewer", required=True)
    parser.add_argument("--confirm-interpretation", required=True, action="store_true")
    parser.add_argument("--action-limit", type=int, default=10)
    parser.add_argument("--time-limit", type=float, default=60)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.model:
        parser.error("Select an explicitly imported on-device Ollama model with --model")
    try:
        claim = (Claim.parse_json(args.claim_json.read_bytes()) if args.claim_json
                 else sample_claim(args.fixture))
        claim = claim.model_copy(update={"reviewer_confirmation": ReviewerConfirmation(
            reviewer=args.reviewer, interpretation_confirmed=args.confirm_interpretation,
        )})
        evidence = asyncio.run(run_fixture(args.fixture, claim, OllamaPlanner(args.model),
                                           action_limit=args.action_limit, time_limit_s=args.time_limit))
    except (OSError, ValidationError, ValueError) as error:
        parser.exit(2, f"INCONCLUSIVE: invalid run input ({type(error).__name__}). No evidence written.\n")
    path = args.output or Path("artifacts/phase06/runs") / f"run-{args.fixture}-{evidence.run_id}.json"
    try:
        write_evidence(evidence, path)
    except (OSError, ValueError, PydanticSerializationError) as error:
        parser.exit(2, f"Evidence persistence failed ({type(error).__name__}) at {path}.\n")
    print(f"{args.fixture} {evidence.verdict} ({evidence.termination})")
    if evidence.potential_blocker:
        trace = evidence.original
        final = trace.final
        coverage = exploration_summary(evidence)
        actions = ", ".join(f"{step.action.kind} {step.action.value}" for step in trace.steps)
        if coverage["limited"]:
            print("Limited keyboard exploration")
        print(f"{evidence.potential_blocker}: {coverage['action_count']} keyboard actions. "
              f"Tested {evidence.claim.success_assertion}, final state {final.assertion_text!r}.")
        print(f"Sequence: {actions}. Distinct keys: {', '.join(coverage['distinct_keys']) or 'none'}.")
        print("Focus sequence: " + " → ".join(
            observation.focus.label or observation.focus.tag
            for observation in (trace.initial, *(step.observation for step in trace.steps))))
        print(f"Final focus: {final.focus.label or final.focus.tag}. "
              f"Visible control: {final.reference_control_label or final.reference_control_id} "
              f"(tab index {final.reference_control_tab_index}).")
        print("Replay reproduced the incomplete sequence. The isolated pointer reference succeeded.")
        print("Exploration covered the recorded actions. Untested keyboard paths remain unknown.")
    print(f"{evidence.duration_s:.3f}s, {len(evidence.model_replies)} model replies, evidence {path}")


if __name__ == "__main__":
    main()
