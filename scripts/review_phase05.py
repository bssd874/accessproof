import argparse
import json
from pathlib import Path
from uuid import uuid4

from pydantic_core import PydanticSerializationError

from accessproof.browser import load_fixture
from accessproof.investigation import load_evidence
from accessproof.review import BlockerReview, assess_review, evidence_digest
from accessproof.runner import write_evidence
from accessproof.schemas import Evidence


def _read_run(path: Path) -> Evidence:
    return load_evidence(path.read_bytes())


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare or bind an unverified reviewer annotation.")
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--review-json", type=Path, help="Record completed by the human reviewer")
    parser.add_argument("--output", type=Path, help="New assessment file for --review-json")
    args = parser.parse_args()
    try:
        evidence = _read_run(args.evidence)
        if not evidence.fixture:
            parser.exit(2, "Annotation rejected: the run has no fixture identity.\n")
        if args.review_json is None:
            if args.output:
                parser.error("--output applies only with --review-json")
            print(json.dumps({
                "review_id": str(uuid4()), "run_id": str(evidence.run_id),
                "claim_id": evidence.claim.claim_id, "claim_scope": evidence.claim.scope,
                "resource_identity": evidence.fixture.model_dump(mode="json"),
                "evidence_digest": evidence_digest(evidence),
                "reviewer_name": "", "reviewer_origin": None, "review_timestamp": None,
                "reviewer_observations": "", "reviewer_opinion": None, "follow_up_recommendations": None,
                "evidence_references": [], "alternative_paths_considered": [], "limitations": "",
            }, indent=2))
            return

        review = BlockerReview.parse_json(args.review_json.read_bytes())
        current_fixture = load_fixture(evidence.fixture.fixture_id)
        result = assess_review(evidence, review, current_fixture)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Annotation input unavailable or invalid ({type(error).__name__}).\n")
    if not result.binding_valid:
        parser.exit(2, f"Annotation rejected. {result.binding_reason}\n")
    path = args.output or args.evidence.with_name(f"assessment-{review.review_id}.json")
    try:
        write_evidence(result, path)
    except (OSError, ValueError, PydanticSerializationError) as error:
        parser.exit(2, f"Review persistence failed ({type(error).__name__}) at {path}.\n")
    print(f"Machine verdict: {result.machine_verdict}\n{result.binding_reason}\nAssessment written to {path}")


if __name__ == "__main__":
    main()
