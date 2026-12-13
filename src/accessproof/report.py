from html import escape

from .investigation import exploration_summary
from .review import ReviewAssessment, evidence_digest
from .schemas import Evidence, Trace


def render_report(evidence: Evidence, review: ReviewAssessment | None = None, *,
                  recorded: bool = False, cloud_live: bool = False) -> str:
    detail = exploration_summary(evidence)

    def safe(value: object) -> str:
        return escape(str(value if value is not None else "Unavailable"))

    def fields(values: dict) -> str:
        return "<dl>" + "".join(f"<dt>{safe(key)}</dt><dd>{safe(value)}</dd>"
                                for key, value in values.items()) + "</dl>"

    def trace_table(title: str, trace: Trace | None) -> str:
        heading = f"<h2>{title}</h2>"
        if trace is None or trace.initial is None:
            return heading + "<p>No trace available.</p>"
        rows = [("Initial", "—", trace.initial)]
        rows += [(index, f"{step.action.kind} {step.action.value}", step.observation)
                 for index, step in enumerate(trace.steps, 1)]
        table = "<table><thead><tr><th>Step</th><th>Action</th><th>Focus</th><th>Assertion</th></tr></thead><tbody>"
        for index, action, observation in rows:
            focus = " · ".join(part for part in (
                observation.focus.label or observation.focus.tag, observation.focus.element_id,
                "expanded" if observation.focus.expanded is True else
                "collapsed" if observation.focus.expanded is False else "",
            ) if part)
            table += ("<tr>" + "".join(f"<td>{safe(cell)}</td>" for cell in (
                index, action, focus, observation.assertion_text)) + "</tr>")
        pending = (f"<p>Unverified action: {safe(trace.unverified_action.action.value)}</p>"
                   if trace.unverified_action else "")
        return heading + table + "</tbody></table>" + pending

    first = evidence.original
    final = first.final if first else None
    pointer = evidence.pointer_reference
    content = (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'><title>ACCESSPROOF evidence</title>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<style>:root{color-scheme:light}body{font:1rem/1.55 system-ui,sans-serif;max-width:56rem;"
        "margin:2.5rem auto;padding:0 1.25rem;color:#1d2b31;background:#fbfaf5}"
        "header{border-bottom:2px solid #1c625c;padding-bottom:1rem}"
        "h1,h2{font-family:Georgia,serif;line-height:1.18}h1{font-size:2.1rem;margin:.55rem 0}"
        "h2{margin:1.65rem 0 .65rem}header p{margin:.35rem 0}.origin{font-weight:700;color:#31504e}"
        ".recorded{padding:.45rem .65rem;background:#f5ead0;color:#553a10}"
        "table{border-collapse:collapse;width:100%;overflow-wrap:anywhere}"
        "td,th{padding:.45rem;text-align:left;border-bottom:1px solid #969f9e}th{background:#e8eeea}"
        "dl{display:grid;grid-template-columns:minmax(9rem,13rem) minmax(0,1fr);gap:.35rem 1rem}"
        "dt{font-weight:650}dd{margin:0;overflow-wrap:anywhere}"
        "@media(max-width:34rem){dl{display:block}dd{margin-bottom:.5rem}}"
        "@media print{body{background:#fff;color:#171717;margin:0 auto;padding:0}"
        "h2{break-after:avoid}tr{break-inside:avoid}}</style></head><body>"
        "<main><header><p class='origin'>ACCESSPROOF · WCAG 2.1.1 Keyboard</p>"
        "<h1>Investigation evidence</h1><p>Synthetic, registered local environment.</p>"
        + ("<p class='origin recorded'>RECORDED EVIDENCE — NOT LIVE EXECUTION</p>" if recorded
           else "<p class='origin'>Origin · current Gemini gateway run</p>" if cloud_live
           else "<p class='origin'>Origin · current local workspace run</p>")
        + "</header>"
        + f"<h2>{safe(evidence.verdict)}</h2><p>{safe(evidence.reason)}</p>"
        + fields({"Run": evidence.run_id, "Captured (UTC)": evidence.timestamp,
                  "Evidence SHA-256": evidence_digest(evidence),
                  "Model adapter": evidence.planner, "Chromium": evidence.browser_version,
                  "Model manifest SHA-256": next((reply.model_manifest_digest for reply in evidence.model_replies
                                                 if reply.model_manifest_digest), None),
                  "Duration (seconds)": evidence.duration_s,
                  "Action budget": evidence.action_limit, "Time budget (seconds)": evidence.time_limit_s,
                  "Termination": evidence.termination, "Failure detail": evidence.failure_detail,
                  "Resource SHA-256": first.resource.sha256 if first else None,
                  "Expected SHA-256": evidence.fixture.sha256 if evidence.fixture else None})
        + "<h2>Confirmed scope</h2>"
        + fields({"Criterion": evidence.claim.criterion_id, "Environment": evidence.claim.scope,
                  "Version": evidence.claim.product_version, "Claim": evidence.claim.source_excerpt,
                  "Task": evidence.claim.task_description, "Objective assertion": detail["assertion_id"]})
    )
    if evidence.potential_blocker:
        content += "<h2>Potential blocker observation</h2>"
        if detail["limited"]:
            content += "<p><strong>Limited keyboard exploration</strong></p>"
        content += fields({"Observed control": final.reference_control_label or final.reference_control_id,
                           "Control tab index": final.reference_control_tab_index})
        content += "<p><strong>Other keyboard paths remain unknown.</strong></p>"
    content += fields({"Executed keyboard actions": detail["action_count"],
                       "Distinct keys": ", ".join(detail["distinct_keys"]) or "None",
                       "Final keyboard assertion": detail["assertion_state"], "Replay": detail["replay"]})
    content += trace_table("Original interaction", first) + trace_table("Replay interaction", evidence.replay)
    content += "<h2>Isolated pointer reference</h2>"
    if pointer:
        content += "<p>The configured pointer reference used a separate browser context.</p>"
        content += fields({"Pointer outcome": detail["pointer"],
                           "Activation attempted": "Yes" if pointer.activation_attempted else "No",
                           "Control": (pointer.initial.reference_control_label or pointer.initial.reference_control_id)
                           if pointer.initial else None,
                           "Pointer assertion": pointer.final.assertion_text if pointer.final else None,
                           "Pointer resource SHA-256": pointer.resource.sha256})
    else:
        content += f"<p>{safe(detail['pointer'])}</p>"
    content += "<h2>Limitations</h2><ul>" + "".join(
        f"<li>{safe(note)}</li>" for note in (*evidence.observations, *evidence.limitations,
                                                detail["limitation"])) + "</ul>"
    if review and review.binding_valid:
        annotation = review.annotation
        content += "<h2>Reviewer annotation</h2><p>REVIEWER_STATEMENTS_UNVERIFIED</p>"
        content += fields({"Reviewer name supplied": annotation.reviewer_name, "Origin": annotation.reviewer_origin,
                           "Observations": annotation.reviewer_observations,
                           "Follow-up": annotation.follow_up_recommendations,
                           "Opinion": annotation.reviewer_opinion, "Reviewer limitations": annotation.limitations,
                           "Bound evidence SHA-256": annotation.evidence_digest})
    return content + "</main></body></html>"
