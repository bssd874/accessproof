"""Capture actual Gemini gateway acceptance via HTTPS or explicit local loopback."""
import argparse
import base64
import json
import os
import sys
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from accessproof.cloud import read_local_env
from accessproof.investigation import load_evidence
from accessproof.runner import sample_claim, write_evidence


def request(origin, method, path, headers, body=None):
    kind = HTTPSConnection if origin.scheme == "https" else HTTPConnection
    connection = kind(origin.netloc, timeout=80)
    try:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        if data is not None:
            headers = {**headers, "Content-Type": "application/json"}
        connection.request(method, path, data, headers)
        response = connection.getresponse()
        raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise SystemExit("Gateway response exceeded the verification size limit.")
        return response.status, response.headers, raw
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin")
    parser.add_argument("--output", type=Path, default=Path("artifacts/gemini-acceptance"))
    args = parser.parse_args()
    origin = urlsplit(args.origin)
    if (origin.username or origin.password or origin.query or origin.fragment or origin.path not in {"", "/"}
            or not origin.hostname or not (
                origin.scheme == "https" or origin.scheme == "http" and origin.hostname == "127.0.0.1"
            )):
        raise SystemExit("Use an HTTPS origin or the explicit HTTP loopback development origin.")
    read_local_env()
    password = os.environ.get("ACCESSPROOF_REVIEWER_PASSWORD")
    if not password:
        raise SystemExit("Set the reviewer password in your protected local environment.")
    if request(origin, "GET", "/api/config", {})[0] != 401:
        raise SystemExit("The gateway did not enforce reviewer access.")
    if request(origin, "GET", "/healthz", {})[0] != 200:
        raise SystemExit("The gateway Chromium health check is unavailable.")
    headers = {"Authorization": "Basic " + base64.b64encode(f"reviewer:{password}".encode()).decode()}
    status, _, data = request(origin, "GET", "/api/readiness", headers)
    if status != 200:
        raise SystemExit(f"Runtime readiness HTTP {status}.")
    readiness = json.loads(data)
    if readiness.get("provider") != "gemini" or not readiness.get("model_ready") or not readiness.get("browser"):
        raise SystemExit("Gemini configuration or Chromium is missing.")
    status, response_headers, data = request(origin, "GET", "/api/config", headers)
    if status != 200 or not response_headers.get("Set-Cookie"):
        raise SystemExit("Reviewer session could not be established.")
    headers.update({"Cookie": response_headers["Set-Cookie"].split(";", 1)[0],
                    "Origin": f"{origin.scheme}://{origin.netloc}",
                    "X-Workspace-Token": json.loads(data)["token"]})
    results = []
    provider_paused = False
    args.output.mkdir(parents=True, exist_ok=True)
    for case in "ABCD":
        result = {"fixture": case, "accepted": False, "provider_calls": 0}
        results.append(result)
        if provider_paused and case != "D":
            result["status"] = "skipped_after_provider_or_gateway_limit"
            print(f"{case}: skipped after an earlier quota or credential failure.", flush=True)
            continue
        claim = sample_claim(case)
        fields = {"environment": case, "excerpt": claim.source_excerpt, "task": claim.task_description,
                  "criterion": claim.criterion_id, "version": claim.product_version,
                  "assertion": claim.success_assertion, "reviewer": "Synthetic cloud verification", "confirmed": True}
        try:
            status, _, data = request(origin, "POST", "/api/run", headers, fields)
            result["http_status"] = status
            packet = json.loads(data)
        except (OSError, HTTPException, ValueError):
            result.update(status="gateway_response_unavailable", provider_calls=None)
            print(f"{case}: gateway response unavailable. Some attempted calls may already have been charged.", flush=True)
            continue
        if not isinstance(packet, dict) or not packet.get("evidence"):
            print(f"{case}: HTTP {status}; no evidence produced.", flush=True)
            result["status"] = "no_evidence"
            if status not in {401, 403, 429} and (not isinstance(packet, dict) or packet.get("error") not in {
                "Gemini or Chromium is unavailable. See runtime status.", "An investigation is already running.",
            }):
                result["provider_calls"] = None
            provider_paused |= status in {401, 403, 429, 503}
            continue
        if packet["recorded"] or packet.get("execution") != "cloud":
            result["status"] = "invalid_execution_origin"
            print(f"{case}: rejected a result without live gateway provenance.", flush=True)
            continue
        evidence = load_evidence(json.dumps(packet["evidence"]))
        path = args.output / f"gemini-{case}-{evidence.run_id}.json"
        write_evidence(evidence, path)
        calls = packet.get("provider_calls")
        models = sorted({reply.model for reply in evidence.model_replies})
        result.update(provider_calls=calls, accepted_replies=len(evidence.model_replies), models=models,
                      run_id=str(evidence.run_id), verdict=evidence.verdict, termination=evidence.termination,
                      runtime_s=evidence.duration_s, replay=packet["coverage"]["replay"],
                      pointer=packet["coverage"]["pointer"], evidence=path.name, failure=evidence.failure_detail)
        provider_paused |= status in {401, 403, 429} or (
            status == 503 and evidence.failure_detail is not None and "rejected" in evidence.failure_detail.lower()
        )
        try:
            report_status, _, report = request(origin, "POST", "/api/report", headers, {
                "evidence": packet["evidence"], "live_proof": packet["live_proof"],
            })
            is_live_report = (report_status == 200 and b"current Gemini gateway run" in report
                              and str(evidence.run_id).encode() in report)
            if is_live_report:
                html_path = path.with_suffix(".html")
                with html_path.open("xb") as export:
                    export.write(report)
                result["html_report"] = html_path.name
        except (HTTPException, OSError):
            is_live_report = False
        if case == "D":
            passed = (evidence.termination == "UNSUPPORTED_CLAIM" and not evidence.model_replies
                      and not evidence.original and calls == 0)
        else:
            passed = (status == 200 and bool(evidence.model_replies) and evidence.browser_version is not None
                      and type(calls) is int and calls >= len(evidence.model_replies))
        result["accepted"] = bool(passed and is_live_report)
        print(f"{case}: HTTP {status}; {evidence.verdict}; {evidence.termination}; "
              f"{calls} attempted provider calls; replay {result['replay']}; {result['runtime_s']:.3f} s; "
              f"HTML {'verified' if is_live_report else 'unverified'}.",
              flush=True)
    path = args.output / f"acceptance-{uuid4()}.json"
    counts = [result["provider_calls"] for result in results]
    summary = {"model_configured": readiness.get("model"), "chromium": readiness["browser"],
               "provider_calls": sum(counts) if all(type(count) is int for count in counts) else None,
               "results": results}
    path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Acceptance summary: {path}; provider calls: {summary['provider_calls']}.", flush=True)
    return int(not all(result["accepted"] for result in results))


if __name__ == "__main__":
    sys.exit(main())
