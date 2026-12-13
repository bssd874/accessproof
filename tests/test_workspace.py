import asyncio
import json
import os
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread

import pytest
from playwright.async_api import expect

from accessproof import runner, workspace
from accessproof.browser import browser_runtime
from accessproof.schemas import Evidence, ModelReply


@contextmanager
def workspace_url(output, model=None):
    with workspace.create_workspace(0, output=output, model=model) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


async def submit(page, fixture):
    if await page.locator("#edit-scope").is_visible():
        await page.get_by_role("button", name="Edit claim scope").click()
    await page.locator(f'input[name="environment"][value="{fixture}"]').check()
    await page.get_by_label("Scope confirmer").fill("Synthetic UI test")
    await page.get_by_label("I confirm this claim, task and environment.").check()
    async with page.expect_response(lambda response: response.url.endswith("/api/run"), timeout=75000) as pending:
        await page.get_by_role("button", name="Run keyboard investigation").click()
    response = await pending.value
    assert response.ok, await response.text()
    await expect(page.locator("#status")).to_have_text("Local investigation finished.", timeout=75000)
    return Evidence.model_validate((await response.json())["evidence"])


@pytest.mark.real_model
@pytest.mark.parametrize(("fixture", "verdict"), [
    ("A", "NO_ISSUE_OBSERVED"), ("B", "INCONCLUSIVE"),
    ("C", "NO_ISSUE_OBSERVED"), ("D", "INCONCLUSIVE"),
])
def test_live_workspace_from_scope_to_download(tmp_path, fixture, verdict):
    model = os.environ.get("ACCESSPROOF_LOCAL_MODEL")
    if not model:
        pytest.skip("No explicitly selected on-device model")
    evidence_dir = Path(os.environ.get("ACCESSPROOF_UI_EVIDENCE_DIR", str(tmp_path / "runs")))

    async def run(url):
        async with browser_runtime() as browser:
            page = await browser.new_page(accept_downloads=True, viewport={"width": 1440, "height": 960})
            await page.goto(url)
            await expect(page.locator("#model-state")).to_have_text("Local model responded", timeout=12000)
            await expect(page.locator("#browser-state")).to_contain_text("Chromium ")
            evidence = await submit(page, fixture)
            assert evidence.verdict.value == verdict
            assert bool(evidence.model_replies) == (fixture != "D")
            await expect(page.locator("#result-mode")).to_have_text("LIVE INVESTIGATION")
            await expect(page.locator("#verdict")).to_have_text(verdict)
            if fixture == "B":
                await expect(page.get_by_text("Potential blocker observation", exact=True)).to_be_visible()
                await expect(page.locator("#blocker-context")).to_contain_text("isolated pointer reference completed")
                if os.environ.get("ACCESSPROOF_UI_EVIDENCE_DIR"):
                    await page.screenshot(path=str(evidence_dir / f"workspace-B-{evidence.run_id}.png"),
                                          full_page=True)
            if fixture in {"A", "C"}:
                assert evidence.original.final.completed and evidence.replay.final.completed
            if fixture == "D":
                assert evidence.original is None and evidence.termination == "UNSUPPORTED_CLAIM"
            async with page.expect_download() as data_download:
                await page.get_by_role("button", name="Download JSON", exact=True).click()
            data_path = await (await data_download.value).path()
            assert Evidence.parse_json(data_path.read_bytes()) == evidence
            async with page.expect_download() as html_download:
                await page.get_by_role("button", name="Download HTML report").click()
            report = (await (await html_download.value).path()).read_text(encoding="utf-8")
            assert str(evidence.run_id) in report and verdict in report
            assert "Original interaction" in report and "Replay interaction" in report
            assert "RECORDED EVIDENCE" not in report

    with workspace_url(evidence_dir, model) as url:
        asyncio.run(run(url))


def test_unavailable_model_is_explicit_and_recorded_mode_is_separate(tmp_path):
    async def run(url):
        async with browser_runtime() as browser:
            page = await browser.new_page()
            await page.goto(url)
            await expect(page.locator("#model-state")).to_have_text("Local model unavailable")
            await page.locator("#example").select_option("A")
            await page.get_by_role("button", name="Open example").click()
            await expect(page.locator("#result-mode")).to_have_text("RECORDED EVIDENCE — NOT LIVE EXECUTION")
            await expect(page.locator("#annotation-section")).to_be_hidden()
            result = await submit(page, "A")
            assert result.verdict.value == "INCONCLUSIVE" and result.termination == "MODEL_FAILURE"
            assert not result.model_replies and result.potential_blocker is None
            await expect(page.locator("#result-mode")).to_have_text("LIVE INVESTIGATION")
            await expect(page.locator("#reason")).to_contain_text("local model is unavailable")

    with workspace_url(tmp_path / "runs") as url:
        asyncio.run(run(url))


class ScriptedSequence:
    name = "test-only scripted sequence"
    model = "test:latest"

    def __init__(self, *_):
        self.keys = iter(("Tab", "Enter"))

    async def decide(self, claim, observation, recent, remaining, *, attempted_here):
        key = next(self.keys)
        raw = {"kind": "stop", "value": ""} if claim.scope == "B" and key == "Enter" else {
            "kind": "press", "value": key,
        }
        return ModelReply(content=json.dumps(raw), model=self.name, latency_s=0)


def test_workspace_discloses_one_action_and_preserves_annotation_separation(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "model_ready", lambda _: True)
    monkeypatch.setattr(workspace, "OllamaPlanner", ScriptedSequence)

    async def run(url):
        async with browser_runtime() as browser:
            page = await browser.new_page(accept_downloads=True)
            await page.goto(url)
            evidence = await submit(page, "B")
            await expect(page.get_by_text("Limited keyboard exploration", exact=True)).to_be_visible()
            await expect(page.locator("#blocker-context")).to_contain_text("1 keyboard action tested")
            await page.get_by_text("Optional reviewer annotation", exact=True).click()
            await page.get_by_label("Reviewer name").fill("Synthetic QA reviewer input")
            await page.get_by_label("Observations").fill("<img src=x onerror=alert(1)> Synthetic test")
            await page.get_by_label("Reviewer limitations").fill("Synthetic browser regression only")
            await page.get_by_role("button", name="Save reviewer annotation").click()
            await expect(page.locator("#annotation-status")).to_contain_text("REVIEWER_STATEMENTS_UNVERIFIED")
            await expect(page.locator("#verdict")).to_have_text("INCONCLUSIVE")
            async with page.expect_download() as report:
                await page.get_by_role("button", name="Download HTML report").click()
            report_text = (await (await report.value).path()).read_text(encoding="utf-8")
            assert "&lt;img" in report_text and "<img " not in report_text
            assert "REVIEWER_STATEMENTS_UNVERIFIED" in report_text
            tampered = evidence.model_dump(mode="json")
            tampered.update(verdict="NO_ISSUE_OBSERVED", potential_blocker=None)
            await page.get_by_text("Import a run JSON", exact=True).click()
            await page.locator("#evidence-file").set_input_files({
                "name": "tampered.json", "mimeType": "application/json",
                "buffer": json.dumps(tampered).encode("utf-8"),
            })
            await page.get_by_role("button", name="Open file").click()
            await expect(page.locator("#status")).to_contain_text("rejected")
            await expect(page.locator("#result-body")).to_be_hidden()

    with workspace_url(tmp_path / "runs", "test") as url:
        asyncio.run(run(url))


def test_workspace_fails_closed_on_replay_divergence(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "model_ready", lambda _: True)
    monkeypatch.setattr(workspace, "OllamaPlanner", ScriptedSequence)
    replay = runner.replay_trace

    async def divergent(*args):
        await replay(*args)
        capture = args[-1]
        capture.initial = capture.initial.model_copy(update={"visible_text": "Synthetic replay difference"})

    monkeypatch.setattr(runner, "replay_trace", divergent)

    async def run(url):
        async with browser_runtime() as browser:
            page = await browser.new_page()
            await page.goto(url)
            result = await submit(page, "A")
            assert result.original.final.completed and result.termination == "REPLAY_MISMATCH"
            await expect(page.locator("#verdict")).to_have_text("INCONCLUSIVE")
            await expect(page.locator(".timeline-table .replay-matched")).to_have_count(0)
            await expect(page.locator(".timeline-table .replay-mismatch")).to_have_count(3)
            await expect(page.locator("#facts")).to_contain_text("Did not match")

    with workspace_url(tmp_path / "runs", "test") as url:
        asyncio.run(run(url))


def test_workspace_refuses_foreign_host_origin_and_missing_token(tmp_path):
    with workspace_url(tmp_path / "runs") as url:
        connection = HTTPConnection("127.0.0.1", int(url.rsplit(":", 1)[1]), timeout=3)
        try:
            connection.request("GET", "/api/config", headers={"Host": "foreign.invalid"})
            response = connection.getresponse()
            assert response.status == 403
            response.read()
            connection.request("GET", "/api/config")
            response = connection.getresponse()
            assert response.status == 200
            token = json.loads(response.read())["token"]
            for headers in (
                {"Origin": "http://foreign.invalid", "X-Workspace-Token": token},
                {"Origin": url},
            ):
                connection.request("POST", "/api/run", b"{}", {**headers, "Content-Type": "application/json"})
                response = connection.getresponse()
                assert response.status == 403
                response.read()
        finally:
            connection.close()
    assert not (tmp_path / "runs").exists()


def test_workspace_keyboard_skip_link_and_narrow_layout(tmp_path):
    async def run(url):
        async with browser_runtime() as browser:
            page = await browser.new_page(viewport={"width": 375, "height": 800})
            await page.goto(url)
            await page.keyboard.press("Tab")
            await expect(page.get_by_role("link", name="Skip to investigation")).to_be_focused()
            await page.keyboard.press("Enter")
            await expect(page.get_by_role("heading", name="Keyboard investigation")).to_be_focused()
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    with workspace_url(tmp_path / "runs") as url:
        asyncio.run(run(url))


def test_recorded_evidence_stays_recorded_and_read_only(tmp_path):
    async def run(url):
        async with browser_runtime() as browser:
            page = await browser.new_page(accept_downloads=True)
            await page.goto(url)
            await expect(page.get_by_role("button", name="Download JSON")).to_be_disabled()
            config = await (await page.request.get(url + "/api/config")).json()
            headers = {"Origin": url, "X-Workspace-Token": config["token"]}
            archived = await (await page.request.get(url + "/api/example/B")).json()
            assert archived["recorded"] and "live_proof" not in archived
            data = {"evidence": archived["evidence"], "recorded": False, "live_proof": "0" * 64}
            report = await page.request.post(url + "/api/report", data=data, headers=headers)
            assert report.ok and "RECORDED EVIDENCE — NOT LIVE EXECUTION" in await report.text()
            denied = await page.request.post(url + "/api/annotate", headers=headers, data={
                "evidence": data["evidence"], "reviewer": "Synthetic QA", "observations": "Test",
                "limitations": "Test only",
            })
            assert denied.status == 400
            assert "require evidence from this live session" in await denied.text()
            await page.get_by_text("Import a run JSON", exact=True).click()
            await page.locator("#evidence-file").set_input_files({
                "name": "recorded.json", "mimeType": "application/json",
                "buffer": json.dumps(archived["evidence"]).encode("utf-8"),
            })
            await page.get_by_role("button", name="Open file").click()
            await expect(page.locator("#recorded-banner")).to_be_visible()
            await expect(page.get_by_role("tab", name="Optional reviewer annotation")).to_have_count(0)
            async with page.expect_download() as download:
                await page.get_by_role("button", name="Download HTML report").press("Enter")
            report_text = (await (await download.value).path()).read_text(encoding="utf-8")
            assert "RECORDED EVIDENCE — NOT LIVE EXECUTION" in report_text

    with workspace_url(tmp_path / "runs") as url:
        asyncio.run(run(url))


def test_live_proof_is_bound_to_exact_captured_evidence(tmp_path):
    async def run(url):
        async with browser_runtime() as browser:
            page = await browser.new_page()
            await page.goto(url)
            async with page.expect_response(lambda response: response.url.endswith("/api/run")) as pending:
                evidence = await submit(page, "D")
            packet = await (await pending.value).json()
            assert not packet["recorded"] and packet["live_proof"]
            data = {"evidence": packet["evidence"], "live_proof": packet["live_proof"]}
            config = await (await page.request.get(url + "/api/config")).json()
            headers = {"Origin": url, "X-Workspace-Token": config["token"]}
            report = await page.request.post(url + "/api/report", data=data, headers=headers)
            assert report.ok and "RECORDED EVIDENCE" not in await report.text()
            data["evidence"]["limitations"].append("Changed evidence")
            changed = await page.request.post(url + "/api/report", data=data, headers=headers)
            assert changed.ok and "RECORDED EVIDENCE" in await changed.text()
            assert evidence.termination == "UNSUPPORTED_CLAIM"

    with workspace_url(tmp_path / "runs") as url:
        asyncio.run(run(url))


def test_recorded_timeline_and_inspector_are_keyboard_operable(tmp_path):
    async def run(url):
        async with browser_runtime() as browser:
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            await page.goto(url)
            await expect(page.locator("#environment input")).to_have_count(4)
            selected = page.get_by_role("radio", name="B · Pointer reference")
            await selected.focus()
            await page.keyboard.press("ArrowRight")
            await expect(page.get_by_role("radio", name="C · Disclosure route")).to_be_checked()
            await page.locator("#example").select_option("C")
            await page.get_by_role("button", name="Open example").press("Enter")
            timeline = page.get_by_role("region", name="Scrollable keyboard evidence timeline")
            await expect(timeline).to_be_visible()
            keys = timeline.get_by_role("button", name="Inspect step", exact=False)
            recorded = Evidence.parse_json((workspace.ROOT / "examples/evidence/C.json").read_bytes())
            assert await keys.count() == len(recorded.original.steps)
            await expect(timeline.locator(".replay-matched")).to_have_count(len(recorded.original.steps) + 1)
            await keys.last.press("Enter")
            await expect(keys.last).to_have_attribute("aria-pressed", "true")
            await expect(page.get_by_role("tabpanel", name="Step observation")).to_contain_text(
                recorded.original.final.assertion_text
            )
            await page.get_by_role("tab", name="Step observation").press("ArrowRight")
            await expect(page.get_by_role("tab", name="Run metadata")).to_be_focused()
            await expect(page.get_by_role("tabpanel", name="Run metadata")).to_contain_text(
                recorded.original.resource.sha256
            )
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert await timeline.evaluate("element => element.scrollWidth > element.clientWidth")

    with workspace_url(tmp_path / "runs") as url:
        asyncio.run(run(url))
