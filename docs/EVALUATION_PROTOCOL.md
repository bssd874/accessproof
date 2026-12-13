# Frozen exploratory evaluation

## Material Passport

- Origin skill and mode: academic research suite, experiment-agent execution.
- Input version: ACCESSPROOF V2.2. The benchmark manifest records the pre-run SHA-256 freeze.
- Evidence class: 12 developer-authored synthetic workflows, zero independently authored cases.

## Question and design

On new controlled settings workflows, does adding a confirmed claim to an equivalent local browser planner improve discovery of usable keyboard paths? A deterministic baseline tests whether either model method adds value over generic keyboard exploration. The 12 cases comprise four direct routes, four alternative routes, two authored pointer-only controls, and two unsupported claims. A–D and the injected acceptance fixtures are excluded.

The trusted catalog specifies the local document, objective selector, pending and success text, task, and optional pointer comparison. The separate ground-truth file classifies the cases and lists a reference path for validation. The harness verifies those reference paths, pointer observations, and abstentions before comparing methods. The production planner receives no ground-truth class or reference sequence. A negative keyboard reference on an authored pointer-only case tests only that sequence.

| Method | Configuration |
| --- | --- |
| Fixed deterministic | One generic rule set for every case. It prioritizes visible shortcut hints, native disclosure and selection controls, focused activation for relevant labels, and forward/reverse navigation. It tracks attempted actions from the current state. |
| Task-only browser model | Same cached Gemma, system prompt, observation, task, objective ID, history and structured keyboard action menu as ACCESSPROOF. The prompt omits the claim excerpt, WCAG criterion and product version. This is an ablation with equivalent browser tools. |
| ACCESSPROOF | Production planner includes the confirmed synthetic excerpt, criterion and version along with the same task and objective. |

Every attempted case gets 10 actions and 60 seconds for the full run. Chromium starts clean for each case and replay. Both Gemma configurations use temperature 0, 4,096 context tokens, a 100-token turn cap, and the same loopback Ollama manifest. Methods run serially and rotate order by case. Only keyboard actions count toward discovery. Deterministic replay and pointer validation use common code across methods. No tool-assisted baseline was included.

## Scoring and stop rules

- Score direct and alternative discovery on observed original objective text following actual permitted keyboard actions. Report reproduced completion using matching replay separately. Evaluate incorrect machine completions against the authored ground truth and observed assertion.
- Report pointer-only cases with relevant flags and separately report flags on accessible cases. A flag is a potentially useful observation and does not prove inaccessibility. Limited flags cover a single action or one distinct key.
- Score unsupported claims only when preflight abstains without browser or inference. Report replay matches over attempted replays, and action, chat-call, token and runtime counts from executed rows. Timing covers runner setup through replay/reference and cleanup. Median and total use the ten supported cases per method.
- Record errors from executed rows. Fail the comparative gate on reference, model manifest, browser or resource integrity failure and retain partial evidence. Do not tune the methods after inspecting this evaluation.

```powershell
$env:PYTHONPATH = Join-Path $PWD 'src'
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $PWD 'artifacts/playwright-browsers'
$env:ACCESSPROOF_LOCAL_MODEL = 'accessproof-gemma4b:latest'
.venv/Scripts/python.exe scripts/run_benchmark.py freeze
.venv/Scripts/python.exe scripts/run_benchmark.py execute
```

The frozen source, catalog, scoring criteria and raw traces define this one-run comparison. The samples support descriptive counts. Independent authorship, repeated-seed performance and vendor generalization require further evaluation.
