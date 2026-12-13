"""Trusted local workflow definitions. No browser selector comes from user or model input."""

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .schemas import PENDING, SAVED, VERSION

FIXTURE_ROOT = Path(__file__).resolve().parents[2] / "fixtures"
ASSERTION = "PREFERENCE_SAVED"


@dataclass(frozen=True)
class Objective:
    code: str
    selector: str
    pending: str
    success: str


PREFERENCES = Objective(ASSERTION, "#status", PENDING, SAVED)


@dataclass(frozen=True)
class Workflow:
    fixture_id: str
    title: str
    filename: Path
    task: str = "Save the preferences."
    objective: Objective | None = PREFERENCES
    pointer_selector: str | None = None
    version: str = VERSION


DEMO_WORKFLOWS = {
    "A": Workflow("A", "Standard save", FIXTURE_ROOT / "accessibility/A.html"),
    "B": Workflow("B", "Pointer reference", FIXTURE_ROOT / "accessibility/B.html",
                  pointer_selector="#pointer-save"),
    "C": Workflow("C", "Disclosure route", FIXTURE_ROOT / "accessibility/C.html"),
    "D": Workflow("D", "Unspecified setup", FIXTURE_ROOT / "accessibility/D.html",
                  task="Complete the unspecified setup.", objective=None),
}
WORKFLOWS = dict(DEMO_WORKFLOWS)

_evaluation = FIXTURE_ROOT / "evaluation"
_catalog = _evaluation / "catalog.json"
if _catalog.is_file():
    for entry in json.loads(_catalog.read_text(encoding="utf-8")):
        case_id = entry["id"]
        if not re.fullmatch(r"E[0-9]{2}", case_id) or case_id in WORKFLOWS:
            raise ValueError("Invalid bundled evaluation workflow ID")
        WORKFLOWS[case_id] = Workflow(
            case_id, entry["title"], _evaluation / f"{case_id}.html", task=entry["task"],
            objective=Objective(**entry["objective"]) if entry["objective"] else None,
            pointer_selector=entry.get("pointer_selector"),
        )
