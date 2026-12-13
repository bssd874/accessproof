import asyncio
import hashlib
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from playwright.async_api import Browser, Error, Page, Route, async_playwright
from pydantic import ValidationError

from .schemas import Decision, DocumentReceipt, FixtureIdentity, Observation
from .workflows import DEMO_WORKFLOWS, PREFERENCES, WORKFLOWS, Objective

FIXTURE_IDS = tuple(DEMO_WORKFLOWS)

# This static probe reads the DOM. Input and activation use Playwright's keyboard.
OBSERVE_DOM = """
({referenceSelector, statusSelector}) => {
  const focus = document.activeElement;
  const details = focus?.tagName === 'SUMMARY' ? focus.closest('details') : null;
  const ariaExpanded = focus?.getAttribute('aria-expanded');
  const reference = referenceSelector ? document.querySelector(referenceSelector) : null;
  const status = document.querySelector(statusSelector);
  const assertion = status?.checkVisibility({visibilityProperty: true}) ? status.innerText : '';
  return {
    fixture_marker: document.querySelector('main')?.id ?? '',
    focus: {
      tag: focus?.tagName ?? '',
      element_id: focus?.id ?? '',
      expanded: details ? details.open : (ariaExpanded === 'true' ? true :
        (ariaExpanded === 'false' ? false : null)),
      label: (focus?.labels?.[0]?.innerText || focus?.getAttribute('aria-label') ||
        (focus?.tagName === 'BODY' ? '' : focus?.innerText) || '').trim().slice(0, 100)
    },
    visible_text: document.body.innerText.slice(0, 2500),
    assertion_text: assertion,
    reference_control_id: reference?.id ?? '',
    reference_control_label: (reference?.getAttribute('aria-label') ||
      reference?.innerText || '').trim().slice(0, 100),
    reference_control_visible: reference?.checkVisibility({visibilityProperty: true}) ?? false,
    reference_control_tab_index: reference?.tabIndex ?? null
  };
}
"""


@dataclass(frozen=True)
class Fixture:
    identity: FixtureIdentity
    html: bytes
    pointer_selector: str | None = None
    objective: Objective = PREFERENCES

    @property
    def path(self) -> str:
        return f"/{self.identity.fixture_id}.html"


def load_fixture(fixture_id: str) -> Fixture:
    workflow = WORKFLOWS.get(fixture_id)
    if workflow is None:
        raise ValueError("Choose a registered synthetic workflow")
    html = workflow.filename.read_bytes()
    return Fixture(FixtureIdentity(fixture_id=fixture_id, version=workflow.version,
                                  sha256=hashlib.sha256(html).hexdigest()),
                   html, workflow.pointer_selector, workflow.objective or PREFERENCES)


@contextmanager
def serve_fixture(fixture: Fixture) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != fixture.path:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(fixture.html)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(fixture.html)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{fixture.path}"
        finally:
            server.shutdown()
            thread.join()


class BoundaryViolation(Error):
    pass


class ObservationFailure(Exception):
    pass


class BrowserSession:
    def __init__(self, page: Page, url: str, blocked: list[str], resource: DocumentReceipt,
                 pointer_selector: str | None, objective: Objective) -> None:
        self._page = page
        self._url = url
        self.blocked = blocked
        self.resource = resource
        self._pointer_selector = pointer_selector
        self._objective = objective

    def _check_boundary(self) -> None:
        if self.blocked or self._page.url != self._url:
            raise BoundaryViolation("Fixture navigation or network boundary exceeded")

    async def observe(self) -> Observation:
        self._check_boundary()
        try:
            data = await self._page.evaluate(OBSERVE_DOM, {
                "referenceSelector": self._pointer_selector, "statusSelector": self._objective.selector,
            })
            aria_snapshot = (await self._page.locator("body").aria_snapshot(timeout=2000))[:4000]
            observation = Observation.model_validate({
                **data, "completed": data["assertion_text"] == self._objective.success,
                "aria_snapshot": aria_snapshot,
            })
        except (ValidationError, KeyError, TypeError) as error:
            raise ObservationFailure("Browser observation failed schema validation") from error
        self._check_boundary()
        return observation

    async def apply(self, decision: Decision) -> None:
        self._check_boundary()
        checked = Decision.model_validate(decision.model_dump())
        if checked.kind == "press":
            await self._page.keyboard.press(checked.value)
        elif checked.kind == "type":
            await self._page.keyboard.type(checked.value)
        else:
            raise ValueError("Stop is a planner decision, not a browser operation")
        self._check_boundary()


@asynccontextmanager
async def browser_runtime() -> AsyncIterator[Browser]:
    if os.environ.get("ACCESSPROOF_BROWSER_PACKAGE") == "vercel" or os.environ.get("VERCEL") == "1":
        from .chromium_package import packaged_browser

        async with packaged_browser() as browser:
            yield browser
        return
    executable = os.environ.get("ACCESSPROOF_CHROMIUM_EXECUTABLE")
    if not executable or executable == "auto":
        executable = None
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=executable,
            args=["--disable-background-networking", "--no-proxy-server"],
            timeout=8000,
        )
        try:
            yield browser
        finally:
            async with asyncio.timeout(4):
                await browser.close()


@asynccontextmanager
async def browser_session(browser: Browser, url: str, *,
                          pointer_selector: str | None = None,
                          objective: Objective = PREFERENCES) -> AsyncIterator[BrowserSession]:
    context = await browser.new_context(service_workers="block", accept_downloads=False)
    blocked: list[str] = []
    document_served = False

    async def restrict(route: Route) -> None:
        nonlocal document_served
        request = route.request
        if (document_served or request.url != url or request.method != "GET"
                or not request.is_navigation_request()):
            blocked.append(request.url)
            await route.abort()
            return
        document_served = True
        # Fetch only the verified loopback document and never follow a redirect.
        response = await route.fetch(max_redirects=0, max_retries=0, timeout=2000)
        try:
            if response.status == 200:
                await route.fulfill(response=response)
            else:
                blocked.append(request.url)
                await route.abort()
        finally:
            await response.dispose()

    async def close_web_socket(socket) -> None:
        blocked.append(socket.url)
        await socket.close()

    async def close_popup(popup: Page) -> None:
        blocked.append("popup")
        await popup.close()

    try:
        await context.route("**/*", restrict)
        await context.route_web_socket("**/*", close_web_socket)
        page = await context.new_page()
        page.on("popup", close_popup)
        page.on("download", lambda _: blocked.append("download"))
        navigation = await page.goto(url, wait_until="domcontentloaded", timeout=4000)
        if navigation is None or navigation.url != url or navigation.status != 200:
            raise BoundaryViolation("No verified fixture document response")
        body = await navigation.body()
        if not body:
            raise BoundaryViolation("The fixture response body is empty")
        receipt = DocumentReceipt(sha256=hashlib.sha256(body).hexdigest(), size_bytes=len(body))
        yield BrowserSession(page, url, blocked, receipt, pointer_selector, objective)
    finally:
        async with asyncio.timeout(3):
            await context.close()


async def activate_pointer_reference(session: BrowserSession) -> None:
    """Used only in a dedicated pointer reference context."""
    session._check_boundary()
    if session._pointer_selector is None:
        raise ValueError("The fixture has no configured pointer reference")
    await session._page.locator(session._pointer_selector).click(timeout=2000)
