"use strict";

const pick = (id) => document.getElementById(id);
const tabs = [...document.querySelectorAll('[role="tab"]')];
let config;
let active;
let review;
let working = false;
let runtimeUnavailable = false;

function node(tag, value) {
  const element = document.createElement(tag);
  element.textContent = value ?? "Unavailable";
  return element;
}

function showStatus(message, error = false) {
  pick("status").textContent = message;
  pick("status").classList.toggle("error", error);
}

async function request(path, data) {
  const options = data === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Workspace-Token": config.token},
    body: JSON.stringify(data),
  };
  const response = await fetch(path, options);
  if (!response.ok) {
    const body = await response.clone().json().catch(() => ({}));
    if (path === "/api/run" && [429, 503].includes(response.status) && body.evidence) return response;
    throw new Error(body.error || "The workspace request failed.");
  }
  return response;
}

function mode(text, state = "") {
  pick("mode-state").textContent = text;
  pick("mode-state").className = ["mode", state].join(" ");
  pick("runtime-banner").hidden = !runtimeUnavailable || state === "recorded";
}

async function readiness() {
  pick("refresh").disabled = true;
  const indicators = [pick("model-state"), pick("browser-state")];
  for (const indicator of indicators) {
    indicator.textContent = "Checking…";
    indicator.className = "";
  }
  try {
    const detail = await (await request("/api/readiness")).json();
    const gemini = detail.provider === "gemini";
    indicators[0].textContent = gemini ? (detail.model_ready ? "Google Gemini API configured" : "Google Gemini API unavailable")
      : (detail.model_ready ? "Local model responded" : "Local model unavailable");
    indicators[0].className = detail.model_ready ? "ready" : "offline";
    indicators[1].textContent = detail.browser ? "Chromium " + detail.browser : "Chromium unavailable";
    indicators[1].className = detail.browser ? "ready" : "offline";
    pick("model-name").textContent = detail.model || "No explicit model selection";
    runtimeUnavailable = !detail.model_ready || !detail.browser;
  } catch {
    for (const indicator of indicators) {
      indicator.textContent = "Readiness check failed";
      indicator.className = "offline";
    }
    runtimeUnavailable = true;
  } finally {
    pick("refresh").disabled = false;
    pick("runtime-banner").hidden = !runtimeUnavailable || active?.recorded === true;
  }
}

function selectScope() {
  const selected = document.querySelector('input[name="environment"]:checked');
  const workflow = config.workflows.find((item) => item.id === selected.value);
  for (const field of ["excerpt", "task", "version", "assertion"]) {
    pick(field).value = workflow[field];
  }
  pick("confirmed").checked = false;
  pick("environment-detail").textContent = workflow.id + " · " + workflow.title;
  pick("header-environment").textContent = workflow.id + " · " + workflow.title;
  pick("assertion-help").textContent = workflow.objective
    ? "Expected completion text: “" + workflow.objective + "”" : "The completion condition is unspecified.";
}

function showFacts(container, values) {
  container.replaceChildren(...Object.entries(values).flatMap(([label, value]) => [
    node("dt", label), node("dd", value),
  ]));
}

function focusLabel(focus) {
  if (!focus) return "Unavailable";
  return [focus.label || focus.tag, focus.element_id ? "#" + focus.element_id : "",
    focus.expanded === null ? "" : focus.expanded ? "expanded" : "collapsed"].filter(Boolean).join(" · ");
}

function objective(observation) {
  if (!observation || (!observation.completed && !observation.assertion_text)) return "Unavailable";
  return observation.completed ? "Completed" : "Pending";
}

function actionLabel(action) {
  return action.kind === "type" ? "Type “" + action.value + "”" : action.value;
}

function traceRows(trace) {
  if (!trace) return [];
  const steps = trace.steps.map((step, index) => ({...step, index: index + 1}));
  return trace.initial ? [{index: 0, observation: trace.initial}, ...steps] : steps;
}

function selectTab(tab) {
  for (const item of tabs) {
    const selected = item === tab;
    item.setAttribute("aria-selected", String(selected));
    item.tabIndex = selected ? 0 : -1;
    pick(item.getAttribute("aria-controls")).hidden = !selected;
  }
}

for (const tab of tabs) {
  tab.addEventListener("click", () => selectTab(tab));
  tab.addEventListener("keydown", (event) => {
    const available = tabs.filter((item) => !item.hidden);
    const current = available.indexOf(tab);
    const target = {
      ArrowLeft: (current - 1 + available.length) % available.length,
      ArrowRight: (current + 1) % available.length,
      Home: 0,
      End: available.length - 1,
    }[event.key];
    if (target === undefined) return;
    event.preventDefault();
    selectTab(available[target]);
    available[target].focus();
  });
}

function inspectStep(entry, replay, agreement, buttons = []) {
  for (const button of buttons) button.setAttribute("aria-pressed", String(Number(button.dataset.step) === entry.index));
  selectTab(pick("step-tab"));
  const observation = entry.observation;
  const label = entry.index === 0 ? "Initial state" : "Step " + entry.index + " · " + actionLabel(entry.action);
  pick("step-selection").textContent = label;
  const fields = document.createElement("dl");
  fields.className = "facts";
  showFacts(fields, {
    "Focus": focusLabel(observation.focus),
    "Objective": objective(observation),
    "Observed assertion": observation.assertion_text || "Unavailable",
    "Captured (UTC)": observation.timestamp,
    "Replay": agreement,
    "Replay input": replay ? (replay.action ? actionLabel(replay.action) : "Initial state") : "Unavailable",
    "Replay focus": replay ? focusLabel(replay.observation.focus) : "Unavailable",
    "Replay assertion": replay?.observation.assertion_text || "Unavailable",
  });
  const tree = document.createElement("div");
  tree.append(node("h3", "Captured accessibility tree"), node("pre", observation.aria_snapshot || "Unavailable"));
  pick("step-panel").replaceChildren(fields, tree);
}

function lane(body, name, items, cellClass) {
  const row = body.insertRow();
  const heading = node("th", name);
  heading.scope = "row";
  row.append(heading);
  let previous;
  for (const item of items) {
    if (item.group && previous?.group === item.group) {
      previous.cell.colSpan += 1;
      continue;
    }
    const cell = row.insertCell();
    if (item.content instanceof Node) cell.append(item.content);
    else cell.textContent = item.content;
    cell.className = [cellClass, item.className].filter(Boolean).join(" ");
    previous = {group: item.group, cell};
  }
}

function drawTimeline(packet) {
  const original = packet.evidence.original;
  const replay = packet.evidence.replay;
  const rows = traceRows(original);
  const replayRows = traceRows(replay);
  const container = pick("timeline-scroll");
  container.replaceChildren();
  container.className = "";
  container.removeAttribute("tabindex");
  container.removeAttribute("role");
  container.removeAttribute("aria-label");
  pick("timeline-note").hidden = !rows.length;
  const unverified = [original?.unverified_action, replay?.unverified_action];
  const messages = unverified.flatMap((attempt, index) => attempt ? [
    (index === 0 ? "Keyboard" : "Replay") + " action without a verified observation: " + actionLabel(attempt.action) + ".",
  ] : []);
  if (replay && replay.steps.length > (original?.steps.length || 0)) {
    messages.push("Replay contains additional steps beyond the original capture.");
  }
  pick("unverified").textContent = messages.join(" ");
  pick("unverified").hidden = !messages.length;
  if (!rows.length) {
    const empty = node("p", "No captured keyboard observations are available for this investigation.");
    empty.className = "trace-empty";
    container.append(empty);
    pick("step-selection").textContent = "";
    pick("step-panel").replaceChildren(node("p", "No step observation is available."));
    return;
  }

  container.className = "overflow-region";
  container.tabIndex = 0;
  container.setAttribute("role", "region");
  container.setAttribute("aria-label", "Scrollable keyboard evidence timeline");
  const table = document.createElement("table");
  table.className = "timeline-table";
  const caption = table.createCaption();
  caption.className = "sr-only";
  caption.textContent = "Keyboard, focus, objective and replay observations aligned by step";
  const top = table.createTHead().insertRow();
  for (const label of ["Step", ...rows.map((entry) => entry.index || "Initial")]) {
    const column = node("th", label);
    column.scope = "col";
    top.append(column);
  }
  const agreements = rows.map((entry) => packet.replay_alignment[entry.index] || "Unavailable");
  const buttons = rows.map((entry, index) => {
    const key = entry.action ? actionLabel(entry.action) : "";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "key";
    button.dataset.step = entry.index;
    button.append(node(key ? "kbd" : "span", key || "Initial"));
    button.setAttribute("aria-label", key ? "Inspect step " + entry.index + ", " + key : "Inspect initial state");
    button.addEventListener("click", () => inspectStep(entry, replayRows.find((row) => row.index === entry.index),
      agreements[index], buttons));
    return button;
  });
  const body = table.createTBody();
  lane(body, "Key", buttons.map((button) => ({content: button})));
  lane(body, "Focus", rows.map((entry) => ({
    content: focusLabel(entry.observation.focus), group: JSON.stringify(entry.observation.focus),
  })), "focus-cell");
  lane(body, "Objective", rows.map((entry) => {
    const state = objective(entry.observation);
    return {content: state, group: JSON.stringify([state, entry.observation.assertion_text]),
      className: "state-" + state.toLowerCase()};
  }), "state-cell");
  lane(body, "Replay", agreements.map((agreement) => ({
    content: agreement, className: "replay-" + agreement.toLowerCase(),
  })));
  container.append(table);
  const initialSelection = rows.length > 1 && rows[0].index === 0 ? 1 : 0;
  const entry = rows[initialSelection];
  inspectStep(entry, replayRows.find((row) => row.index === entry.index), agreements[initialSelection], buttons);
}

function drawPointer(evidence, coverage) {
  const container = pick("pointer-lane");
  container.replaceChildren(node("strong", "Pointer"));
  const pointer = evidence.pointer_reference;
  if (!pointer) {
    container.append(node("span", "No isolated pointer reference available."));
    return;
  }
  const control = pointer.initial?.reference_control_label || pointer.initial?.reference_control_id;
  const action = pointer.activation_attempted ? "Activation attempted" : "Activation unconfirmed";
  container.append(node("span", "Separate browser context · " + action + (control ? " on " + control : "")),
    node("span", coverage.pointer + (pointer.final?.assertion_text ? " · " + pointer.final.assertion_text : "")));
  if (!evidence.potential_blocker) container.append(node("span", "Other keyboard paths remain unknown."));
}

function showCase(evidence) {
  const claim = evidence.claim;
  const environment = config.workflows.find((item) => item.id === claim.scope);
  pick("header-environment").textContent = environment ? environment.id + " · " + environment.title : claim.scope;
  pick("case-quote").textContent = claim.source_excerpt;
  showFacts(pick("case-facts"), {
    "Environment": claim.scope, "Criterion": "WCAG " + claim.criterion_id,
    "Version": claim.product_version, "Task": claim.task_description,
    "Objective": claim.success_assertion, "Confirmed by": claim.reviewer_confirmation?.reviewer,
  });
  pick("run-form").hidden = true;
  pick("case-summary").hidden = false;
}

function present(packet) {
  const evidence = packet.evidence;
  const detail = packet.coverage;
  const final = evidence.original?.steps.at(-1)?.observation || evidence.original?.initial;
  const complete = evidence.verdict === "NO_ISSUE_OBSERVED";
  active = packet;
  review = undefined;
  pick("annotation-form").reset();
  pick("annotation-download").hidden = true;
  pick("annotation-status").textContent = "";
  pick("annotation-tab").hidden = packet.recorded;
  selectTab(pick("step-tab"));
  const cloud = packet.execution === "cloud";
  const preflight = cloud && ["UNSUPPORTED_CLAIM", "REVIEW_REQUIRED"].includes(evidence.termination);
  mode(packet.recorded ? "Recorded evidence" : preflight ? "Cloud preflight" : cloud ? "Cloud live execution" : "Local execution",
    packet.recorded ? "recorded" : "live");
  pick("recorded-banner").hidden = !packet.recorded;
  pick("result-mode").textContent = packet.recorded ? "RECORDED EVIDENCE — NOT LIVE EXECUTION" :
    preflight ? "CLOUD PREFLIGHT · NO MODEL OR BROWSER EXECUTION" : cloud ? "CLOUD LIVE EXECUTION" : "LIVE INVESTIGATION";
  pick("result-heading").textContent = complete ? "Keyboard path demonstrated" : "Investigation inconclusive";
  pick("result-summary").classList.toggle("complete", complete);
  pick("verdict").textContent = evidence.verdict;
  const reason = {
    ACTION_BUDGET: "The investigation reached its keyboard action budget.",
    TIMEOUT: "The investigation reached its time budget.",
    MODEL_FAILURE: "Local model inference failed.",
    REPLAY_MISMATCH: "The replay diverged from the captured keyboard path.",
  }[evidence.reason] || evidence.reason;
  pick("reason").textContent = [reason, evidence.failure_detail].filter(Boolean).join(" · ");
  pick("blocker").hidden = !evidence.potential_blocker;
  pick("limited").hidden = !detail.limited;
  if (evidence.potential_blocker) {
    const actions = detail.action_count === 1 ? " keyboard action tested (" : " keyboard actions tested (";
    pick("blocker-context").textContent = detail.action_count + actions +
      (detail.distinct_keys.join(", ") || "none") + "). " +
      "Observed control: " + (final.reference_control_label || final.reference_control_id) +
      " (tab index " + final.reference_control_tab_index + "). The tested sequence stayed incomplete. " +
      "The isolated pointer reference completed.";
  }
  const summary = {
    "Outcome": objective(final), "Keys": detail.action_count, "Replay": detail.replay,
    "Pointer": detail.pointer, "Ended": evidence.termination,
  };
  pick("summary-facts").replaceChildren(...Object.entries(summary).map(([label, value]) => {
    const group = document.createElement("div");
    group.append(node("dt", label), node("dd", value));
    return group;
  }));
  const manifest = evidence.model_replies.find((reply) => reply.model_manifest_digest)?.model_manifest_digest;
  showFacts(pick("facts"), {
    "Run ID": evidence.run_id, "Scope": evidence.claim.scope + " · " + evidence.claim.product_version,
    "Criterion": evidence.claim.criterion_id, "Objective": detail.assertion_id,
    "Final keyboard assertion": detail.assertion_state,
    "Executed actions": detail.action_count, "Distinct keys": detail.distinct_keys.join(", ") || "None",
    "Termination": evidence.termination, "Replay": detail.replay, "Isolated pointer": detail.pointer,
    "Duration": evidence.duration_s.toFixed(3) + " s", "Captured (UTC)": evidence.timestamp,
    "Model adapter": evidence.planner, "Model manifest SHA-256": manifest,
    "Chromium": evidence.browser_version, "Received resource SHA-256": evidence.original?.resource.sha256,
    "Replay resource SHA-256": evidence.replay?.resource.sha256,
    "Pointer resource SHA-256": evidence.pointer_reference?.resource.sha256,
    "Expected resource SHA-256": evidence.fixture?.sha256,
  });
  drawTimeline(packet);
  drawPointer(evidence, detail);
  pick("limitations").replaceChildren(...[...evidence.observations, ...evidence.limitations,
    detail.limitation].map((value) => node("li", value)));
  showCase(evidence);
  pick("result-body").hidden = false;
  pick("empty").hidden = true;
  pick("json-export").disabled = false;
  pick("report-export").disabled = false;
  showStatus(packet.recorded ? "Recorded evidence opened." : cloud ? "Cloud investigation finished." : "Local investigation finished.");
  pick("results-title").focus({preventScroll: true});
  if (matchMedia("(max-width: 800px)").matches) pick("main").scrollIntoView();
  else window.scrollTo(0, 0);
}

async function changeResult(callback, message, pendingMode) {
  if (!config || working) return;
  working = true;
  active = undefined;
  review = undefined;
  pick("result-body").hidden = true;
  pick("empty").hidden = false;
  pick("recorded-banner").hidden = true;
  pick("json-export").disabled = true;
  pick("report-export").disabled = true;
  pick("case-fields").disabled = true;
  pick("edit-scope").disabled = true;
  pick("open-example").disabled = true;
  pick("open-file").disabled = true;
  pick("empty-heading").textContent = message;
  pick("empty-text").textContent = pendingMode === "running"
    ? "Recorded steps will appear after the investigation finishes." : "The local workspace is checking the evidence.";
  mode(message);
  showStatus(message);
  try {
    present(await callback());
  } catch (error) {
    mode("Local workspace");
    pick("empty-heading").textContent = "Evidence unavailable";
    pick("empty-text").textContent = "Check the case file or choose a recorded example.";
    pick("run-form").hidden = false;
    pick("case-summary").hidden = true;
    showStatus(error.message, true);
    pick("results-title").focus();
  } finally {
    working = false;
    pick("case-fields").disabled = false;
    pick("edit-scope").disabled = false;
    pick("open-example").disabled = !pick("example").options.length;
    pick("open-file").disabled = false;
  }
}

function save(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function saveJSON(data, filename) {
  save(new Blob([JSON.stringify(data, null, 2) + "\n"], {type: "application/json"}), filename);
}

pick("run-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const fields = Object.fromEntries(new FormData(event.currentTarget));
  fields.confirmed = pick("confirmed").checked;
  changeResult(async () => (await request("/api/run", fields)).json(), "Running keyboard investigation…", "running");
});
pick("environment").addEventListener("change", selectScope);
for (const field of ["excerpt", "task", "reviewer"]) {
  pick(field).addEventListener("input", () => { pick("confirmed").checked = false; });
}
pick("edit-scope").addEventListener("click", () => {
  const claim = active.evidence.claim;
  active = undefined;
  review = undefined;
  pick("recorded-banner").hidden = true;
  pick("json-export").disabled = true;
  pick("report-export").disabled = true;
  pick("result-body").hidden = true;
  pick("run-form").hidden = false;
  pick("case-summary").hidden = true;
  pick("empty").hidden = false;
  pick("empty-heading").textContent = "No investigation yet";
  pick("empty-text").textContent = "Confirm the case file or open a recorded example to inspect its keyboard steps.";
  mode("Local workspace");
  showStatus("Confirm the updated case file to start a new investigation.");
  const registered = [...document.querySelectorAll('input[name="environment"]')]
    .find((input) => input.value === claim.scope);
  if (registered) registered.checked = true;
  selectScope();
  if (registered) {
    pick("excerpt").value = claim.source_excerpt;
    pick("task").value = claim.task_description;
  }
  document.querySelector('input[name="environment"]:checked').focus();
});
pick("refresh").addEventListener("click", readiness);
pick("open-example").addEventListener("click", () => {
  changeResult(async () => (await request("/api/example/" + pick("example").value)).json(),
    "Opening recorded evidence…");
});
pick("open-file").addEventListener("click", () => {
  const file = pick("evidence-file").files[0];
  if (!file || file.size > 1_000_000) {
    showStatus("Choose a run JSON file smaller than 1 MB.", true);
    return;
  }
  changeResult(async () => (await request("/api/import", {content: await file.text()})).json(),
    "Validating recorded evidence…");
});
pick("json-export").addEventListener("click", () => {
  if (active) saveJSON(active.evidence, "accessproof-" + active.evidence.run_id + ".json");
});
pick("report-export").addEventListener("click", async () => {
  if (!active) return;
  const current = active;
  try {
    const response = await request("/api/report", {
      evidence: current.evidence, recorded: current.recorded, live_proof: current.live_proof,
      annotation: review?.annotation,
    });
    save(await response.blob(), "accessproof-" + current.evidence.run_id + ".html");
  } catch (error) {
    showStatus(error.message, true);
  }
});
pick("annotation-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!active || active.recorded) return;
  const current = active;
  const submit = event.submitter;
  submit.disabled = true;
  const data = {
    evidence: current.evidence, live_proof: current.live_proof, reviewer: pick("annotation-reviewer").value,
    observations: pick("observations").value, recommendations: pick("recommendations").value,
    limitations: pick("annotation-limits").value,
  };
  try {
    const response = await (await request("/api/annotate", data)).json();
    if (active !== current) return;
    review = response;
    pick("annotation-status").textContent = "REVIEWER_STATEMENTS_UNVERIFIED · Saved separately";
    pick("annotation-download").hidden = false;
  } catch (error) {
    if (active === current) pick("annotation-status").textContent = error.message;
  } finally {
    submit.disabled = false;
  }
});
pick("annotation-download").addEventListener("click", () => {
  if (review) saveJSON(review, "annotation-" + review.annotation.review_id + ".json");
});

async function initialize() {
  try {
    config = await (await request("/api/config")).json();
    if (config.provider === "gemini") {
      pick("cloud-privacy").hidden = false;
      pick("excerpt").readOnly = true;
      pick("task").readOnly = true;
      pick("runtime-help").textContent = "Check Gemini and Chromium readiness or open recorded evidence.";
      mode("Cloud workspace");
    }
    for (const item of config.workflows) {
      const label = node("label", item.id);
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "environment";
      radio.value = item.id;
      radio.setAttribute("aria-label", item.id + " · " + item.title);
      label.className = "segment";
      label.append(radio);
      pick("environment").append(label);
      if (item.id === "B") radio.checked = true;
      if (item.recorded_available) pick("example").add(new Option(item.id + " · " + item.title, item.id));
    }
    pick("example").value = "B";
    pick("case-fields").disabled = false;
    pick("open-example").disabled = !pick("example").options.length;
    selectScope();
    await readiness();
  } catch {
    showStatus("Could not load the local workspace configuration.", true);
  }
}
initialize();
