"""Compare three bounded methods on registered synthetic cases and keep every executed trace."""

import argparse
import asyncio
import csv
import hashlib
import json
import os
import re
import statistics
from pathlib import Path
from time import perf_counter

from accessproof.investigation import exploration_summary
from accessproof.planner import ALLOWED_KEYS, OllamaPlanner
from accessproof.replay import replay_matches
from accessproof.runner import run_fixture, sample_claim, write_evidence
from accessproof.schemas import Decision, ModelReply, ReviewerConfirmation, now
from accessproof.workflows import WORKFLOWS

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "fixtures/evaluation"
METHODS = ("fixed", "task_only_model", "accessproof")
ACTION_LIMIT = 10
TIME_LIMIT_S = 60
EXPECTED_MODEL_DIGEST = "2b51b4d250b91447b6fe25935d29bb60d05bbdd546e8d2cfcec95dcd5d62ea08"
ERROR_TERMINATIONS = {"TIMEOUT", "MODEL_FAILURE", "BROWSER_FAILURE", "OBSERVATION_FAILURE",
                      "RESOURCE_MISMATCH", "REPLAY_MISMATCH", "INVALID_DECISION"}


class FixedPlanner:
    """Generic keyboard heuristics using only the current visible state and task."""
    name = "deterministic/fixed-keyboard"
    model_calls = 0

    async def decide(self, claim, observation, recent, remaining, *, attempted_here):
        focus = observation.focus
        label = focus.label.casefold()
        tried = {action.value for action in attempted_here}
        shortcut = re.search(r"(?:press|shortcut:)\s+(escape|end|home|enter|space)\b",
                             observation.visible_text, re.IGNORECASE)
        preferred = []
        if shortcut:
            preferred.append(shortcut.group(1).title())
        if focus.expanded is False:
            preferred.extend(("Enter", "Space"))
        elif focus.tag == "SELECT":
            preferred.extend(("End", "ArrowDown"))
        elif focus.tag == "INPUT" and any(verb in label for verb in ("enable", "toggle", "disable")):
            preferred.append("Space")
        elif focus.expanded is not True and (
            focus.tag == "INPUT" and not label
            or re.search(r"\b(save|apply|confirm|update|submit|done)\b", label)
        ):
            preferred.extend(("Enter", "Space"))
        preferred.extend(("Tab", "Shift+Tab", "Enter", "Space", *ALLOWED_KEYS))
        key = next((key for key in preferred if key not in tried), None)
        action = Decision(kind="press", value=key) if key else Decision(kind="stop", value="")
        return ModelReply(content=action.model_dump_json(), model=self.name, latency_s=0)


class ReferencePlanner:
    name = "deterministic/reference-test-only"
    model_calls = 0

    def __init__(self, keys):
        self.keys = iter(keys)

    async def decide(self, *args, **kwargs):
        key = next(self.keys, None)
        action = Decision(kind="press", value=key) if key else Decision(kind="stop", value="")
        return ModelReply(content=action.model_dump_json(), model=self.name, latency_s=0)


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frozen_files() -> dict:
    files = [*DATASET.glob("*.html"), *DATASET.glob("*.json"),
             ROOT / "docs/EVALUATION_PROTOCOL.md", Path(__file__)]
    files.extend(ROOT / "src/accessproof" / f"{name}.py"
                 for name in ("browser", "investigation", "planner", "replay", "runner", "schemas",
                              "verdict", "workflows"))
    return {path.relative_to(ROOT).as_posix(): file_hash(path) for path in sorted(files)}


def write_json(path, value):
    with path.open("x", encoding="utf-8") as target:
        json.dump(value, target, indent=2, ensure_ascii=False)
        target.write("\n")


def frozen_config(model):
    return {
        "model": model, "model_manifest_sha256": EXPECTED_MODEL_DIGEST, "temperature": 0,
        "context_tokens": 4096, "generation_token_limit": 100,
        "action_limit": ACTION_LIMIT, "time_limit_s": TIME_LIMIT_S, "methods": list(METHODS),
        "authorship": "developer-authored exploratory synthetic cases", "independent_case_count": 0,
        "files_sha256": frozen_files(),
    }


def scoped_claim(case):
    return sample_claim(case["id"]).model_copy(update={
        "criterion_id": case.get("criterion", "2.1.1"),
        "source_excerpt": "Synthetic claim: the named preference workflow provides keyboard operation.",
        "reviewer_confirmation": ReviewerConfirmation(reviewer="Synthetic evaluation scope",
                                                     interpretation_confirmed=True),
    })


def score(case, method, evidence, model_calls, elapsed, artifact):
    kind = case["kind"]
    original, replay = evidence.original, evidence.replay
    objective = WORKFLOWS[case["id"]].objective
    final = original.final if original else None
    completed = bool(original and original.steps and final and objective
                     and final.assertion_text == objective.success)
    verified = evidence.verdict == "NO_ISSUE_OBSERVED"
    matched = bool(original and replay and replay_matches(original, replay))
    flagged = evidence.potential_blocker is not None
    return {
        "case": case["id"], "kind": kind, "method": method,
        "status": "ERROR" if evidence.termination.value in ERROR_TERMINATIONS else "EXECUTED",
        "verdict": evidence.verdict.value, "termination": evidence.termination.value,
        "objective_completed": completed, "verified_completion": verified,
        "reproduced_completion": bool(completed and matched),
        "incorrect_completion_assertion": bool((final and final.completed and not completed)
                                               or (verified and (not completed or kind in {"blocker", "unsupported"}))),
        "correct_unsupported_abstention": bool(kind == "unsupported" and evidence.termination == "UNSUPPORTED_CLAIM"
                                              and not original and model_calls == 0),
        "potential_blocker": flagged, "relevant_flag": flagged and kind == "blocker",
        "flag_on_accessible": flagged and kind in {"direct", "alternative"},
        "limited_flag": bool(flagged and exploration_summary(evidence)["limited"]),
        "replay_attempted": replay is not None, "replay_match": matched,
        "pointer_completed": bool(evidence.pointer_reference and evidence.pointer_reference.final
                                  and evidence.pointer_reference.final.completed),
        "actions": len(original.steps) if original else 0, "model_calls": model_calls,
        "runtime_s": round(elapsed, 3),
        "input_tokens": sum(reply.prompt_tokens or 0 for reply in evidence.model_replies),
        "output_tokens": sum(reply.completion_tokens or 0 for reply in evidence.model_replies),
        "paid_usd": 0, "trace": artifact.as_posix(),
    }


async def benchmark(output: Path, model: str) -> None:
    cases = json.loads((DATASET / "ground_truth.json").read_text(encoding="utf-8"))
    assert len(cases) == len({case["id"] for case in cases}) == 12

    async def execute(case, method, planner):
        start = perf_counter()
        evidence = await run_fixture(case["id"], scoped_claim(case), planner,
                                     action_limit=ACTION_LIMIT, time_limit_s=TIME_LIMIT_S)
        elapsed = perf_counter() - start
        artifact = Path("traces") / f"{method}-{case['id']}.json"
        write_evidence(evidence, output / artifact)
        for reply in evidence.model_replies:
            if isinstance(planner, OllamaPlanner) and reply.model_manifest_digest != EXPECTED_MODEL_DIGEST:
                raise ValueError("Observed model does not match the frozen manifest")
        row = score(case, method, evidence, planner.model_calls, elapsed, artifact)
        print(method, case["id"], row["status"], row["termination"], row["actions"], flush=True)
        return row

    with (output / "references.csv").open("x", newline="", encoding="utf-8") as target:
        writer = None
        for case in cases:
            row = await execute(case, "reference", ReferencePlanner(case["reference"]))
            if writer is None:
                writer = csv.DictWriter(target, fieldnames=list(row))
                writer.writeheader()
            writer.writerow(row)
            target.flush()
            valid = {"direct": row["reproduced_completion"], "alternative": row["reproduced_completion"],
                     "blocker": row["pointer_completed"] and not row["objective_completed"],
                     "unsupported": row["correct_unsupported_abstention"]}[case["kind"]]
            if not valid or row["status"] == "ERROR":
                raise ValueError(f"Reference check failed for {case['id']}; comparative runs have not started.")

    rows = []
    with (output / "results.csv").open("x", newline="", encoding="utf-8") as target:
        writer = None
        for index, case in enumerate(cases):
            for method in METHODS[index % 3:] + METHODS[:index % 3]:
                planner = FixedPlanner() if method == "fixed" else OllamaPlanner(
                    model, claim_conditioned=method == "accessproof")
                row = await execute(case, method, planner)
                rows.append(row)
                if writer is None:
                    writer = csv.DictWriter(target, fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)
                target.flush()
                if row["termination"] in {"MODEL_FAILURE", "BROWSER_FAILURE", "RESOURCE_MISMATCH"}:
                    raise ValueError("Comparative run stopped after a runtime or resource failure; raw rows retained.")
    write_json(output / "summary.json", {method: summarize([row for row in rows if row["method"] == method])
                                         for method in METHODS})


def summarize(rows):
    accessible = [row for row in rows if row["kind"] in {"direct", "alternative"}]
    alternative = [row for row in rows if row["kind"] == "alternative"]
    timed = [row for row in rows if row["kind"] != "unsupported"]
    return {
        "attempts": len(rows), "error_rows": sum(row["status"] == "ERROR" for row in rows),
        "accessible_completed": [sum(row["objective_completed"] for row in accessible), len(accessible)],
        "alternative_completed": [sum(row["objective_completed"] for row in alternative), len(alternative)],
        "reproduced_accessible": [sum(row["reproduced_completion"] for row in accessible), len(accessible)],
        "replay_matches": [sum(row["replay_match"] for row in rows), sum(row["replay_attempted"] for row in rows)],
        "unsupported_abstained": [sum(row["correct_unsupported_abstention"] for row in rows),
                                  sum(row["kind"] == "unsupported" for row in rows)],
        "relevant_flags": [sum(row["relevant_flag"] for row in rows), sum(row["kind"] == "blocker" for row in rows)],
        "flags_on_accessible": [sum(row["flag_on_accessible"] for row in rows), len(accessible)],
        "limited_flags": sum(row["limited_flag"] for row in rows),
        "incorrect_completion_assertions": sum(row["incorrect_completion_assertion"] for row in rows),
        "actions": sum(row["actions"] for row in rows), "model_calls": sum(row["model_calls"] for row in rows),
        "input_tokens": sum(row["input_tokens"] for row in rows),
        "output_tokens": sum(row["output_tokens"] for row in rows),
        "supported_median_s": round(statistics.median(row["runtime_s"] for row in timed), 3),
        "supported_total_s": round(sum(row["runtime_s"] for row in timed), 3), "paid_usd": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("freeze", "execute"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/benchmark"))
    args = parser.parse_args()
    model = os.environ.get("ACCESSPROOF_LOCAL_MODEL")
    if model != "accessproof-gemma4b:latest":
        parser.error("Explicitly select the preapproved local Gemma model")
    config = frozen_config(model)
    path = args.output / "manifest.json"
    if args.stage == "freeze":
        args.output.mkdir(parents=True, exist_ok=True)
        write_json(path, {"frozen_at_utc": now().isoformat(), **config})
    else:
        previous = json.loads(path.read_text(encoding="utf-8"))
        previous.pop("frozen_at_utc")
        if previous != config:
            parser.error("Frozen inputs differ from the approved manifest")
        if any((args.output / name).exists() for name in ("references.csv", "results.csv", "summary.json")):
            parser.error("Choose a new output directory to preserve existing results")
        asyncio.run(benchmark(args.output, model))


if __name__ == "__main__":
    main()
