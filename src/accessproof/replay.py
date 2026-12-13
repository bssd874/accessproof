from dataclasses import dataclass, field

from playwright.async_api import Browser

from .browser import BrowserSession, Fixture, browser_session
from .schemas import ActionAttempt, Decision, DocumentReceipt, FixtureIdentity, Observation, Step, Trace, now


def equivalent(left: Observation, right: Observation) -> bool:
    return left.model_dump(exclude={"timestamp"}) == right.model_dump(exclude={"timestamp"})


def replay_matches(original: Trace, replay: Trace) -> bool:
    return (original.fixture == replay.fixture and original.resource == replay.resource
            and original.resource.sha256 == original.fixture.sha256
            and original.initial is not None and replay.initial is not None
            and equivalent(original.initial, replay.initial)
            and original.unverified_action is None and replay.unverified_action is None
            and len(original.steps) == len(replay.steps)
            and all(
                a.action == b.action and equivalent(a.observation, b.observation)
                for a, b in zip(original.steps, replay.steps, strict=True)
            ))


@dataclass
class TraceCapture:
    """Keep received bytes and partial actions even if a context fails."""
    fixture: FixtureIdentity
    resource: DocumentReceipt | None = None
    initial: Observation | None = None
    steps: list[Step] = field(default_factory=list)
    unverified_action: ActionAttempt | None = None

    async def apply(self, session: BrowserSession, action: Decision) -> Observation:
        self.unverified_action = ActionAttempt(timestamp=now(), action=action)
        await session.apply(action)
        observed = await session.observe()
        self.steps.append(Step(timestamp=self.unverified_action.timestamp, action=action,
                               observation=observed))
        self.unverified_action = None
        return observed

    def trace(self) -> Trace | None:
        if self.resource is None:
            return None
        return Trace(fixture=self.fixture, resource=self.resource, initial=self.initial,
                     steps=tuple(self.steps), unverified_action=self.unverified_action)


async def replay_trace(browser: Browser, fixture: Fixture, url: str, original: Trace,
                       capture: TraceCapture) -> None:
    async with browser_session(browser, url, pointer_selector=fixture.pointer_selector,
                               objective=fixture.objective) as session:
        capture.resource = session.resource
        if session.resource != original.resource or session.resource.sha256 != fixture.identity.sha256:
            return
        capture.initial = await session.observe()
        if original.initial is None or not equivalent(capture.initial, original.initial):
            return
        for expected in original.steps:
            observation = await capture.apply(session, expected.action)
            if not equivalent(observation, expected.observation):
                break
