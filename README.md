# ACCESSPROOF V2.4 Vercel Native Edition

V2.4 is a separate post-hackathon release. It runs the Studio in a Python ASGI function with PostgreSQL-backed reviewer sessions, quotas, leases, evidence and annotations. [Production access and verification](docs/VERCEL_NATIVE_RELEASE.md) · [V2.4 architecture and Preview procedure](docs/VERCEL_NATIVE.md) · [Local verification and security report](docs/VERCEL_NATIVE_SECURITY.md)

## V2.3 release history

V2.3 adds a protected Google Gemini gateway as a separate post-hackathon release. The competition artifacts, local Ollama mode, recorded showcase and V2.2 benchmark have separate provenance. [V2.3 setup, reviewer access and Render Free deployment](docs/CLOUD_LIVE.md)

**Don't trust accessibility claims. Test them.**

ACCESSPROOF is a local accessibility investigation agent for specialists, consultants, and procurement reviewers. A vendor accessibility conformance report (ACR) may state that a feature works by keyboard without showing which workflow was tested or what evidence supports the claim. ACCESSPROOF helps a reviewer turn a confirmed claim into a bounded investigation that another person can inspect and replay.

![ACCESSPROOF Forensic Investigation Studio with fixture B's ten recorded keyboard actions, matching replay, and a separately labeled pointer reference. The result is inconclusive.](design/exports/final-demo-1920x1080.png)

*Production capture of a local run against a synthetic fixture. The keyboard objective remained pending and the isolated pointer reference completed.*

[Open the recorded evidence showcase](https://bssd874.github.io/accessproof/) for the four curated reports and JSON examples. The public site serves static evidence. Use the local workspace for live investigations.

## Workflow

1. Select a registered synthetic workflow. Confirm its ACR excerpt, task, version, WCAG 2.1.1 Keyboard criterion, and fixed objective.
2. Run the investigation. Gemma 3 4B Instruct in local Ollama chooses the next permitted keyboard action. Playwright executes it in an isolated Chromium context within a bounded budget.
3. Review the keyboard actions, focus changes, objective state, and clean-context replay in the evidence inspector. Fixture B has a separately isolated pointer reference.
4. Download the JSON evidence or print-oriented HTML report. Optional reviewer annotations are evidence-bound and explicitly unverified.

A successful and replayed keyboard completion yields `NO_ISSUE_OBSERVED` within the tested scope. An unresolved attempt yields `INCONCLUSIVE`. Matching replay verifies reproducibility of the observed path. Untried keyboard paths remain unknown, and a potential blocker remains an observation for human review.

## Architecture and security boundaries

```text
Confirmed claim and registered objective
    → Local Ollama planner  →  Validated keyboard actions  →  Playwright Chromium
    → Isolated deterministic replay and optional separate pointer reference
    → Machine verdict, evidence inspector, JSON and escaped HTML exports
```

The native HTML, CSS and JavaScript UI uses Python's standard-library HTTP server. The workspace and Ollama bind to `127.0.0.1`; the workspace verifies Host, Origin and a request token. A trusted registry limits what can run. The planner sees synthetic fixture observations and emits schema-validated decisions. The server verifies document receipts, applies time and action budgets, and treats imported evidence as recorded. The optional reviewer annotation cannot change the machine verdict. Use synthetic excerpts and keep private documents outside the workspace and model input. [Architecture](docs/ARCHITECTURE.md) · [Threat model](docs/THREAT_MODEL.md)

## Run on Windows

The verified configuration was **Python 3.14.6**, **Playwright 1.66.0** with **Chromium 160.0.8195.19**, **Pydantic 2.14.4**, **pytest 9.2.0**, and **Ollama 0.40.19**. The project declares Python 3.11 or newer. The release and isolated extraction were tested on the same Windows host.

In PowerShell from the repository root:

```powershell
py -3.14 -m venv .venv
$python = Join-Path $PWD '.venv/Scripts/python.exe'
& $python -m pip install -e '.[test]' 'playwright==1.66.0' 'pydantic==2.14.4' 'pytest==9.2.0'
$env:PYTHONPATH = Join-Path $PWD 'src'
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $PWD 'artifacts/playwright-browsers'
& $python -m playwright install chromium
```

### Recorded evidence without a model

```powershell
Remove-Item Env:ACCESSPROOF_LOCAL_MODEL -ErrorAction SilentlyContinue
& $python -m accessproof.workspace --port 8765
```

Open [the local studio](http://127.0.0.1:8765/). Under **Recorded evidence**, choose a bundled example or import a run JSON. The UI and HTML export show **RECORDED EVIDENCE — NOT LIVE EXECUTION**. You can inspect and export the recorded evidence with Ollama stopped.

| Evidence JSON | What it demonstrates |
| --- | --- |
| [A · Standard save](examples/evidence/A.json) | A completed keyboard task with matching replay. |
| [B · Pointer reference](examples/evidence/B.json) | A pending keyboard assertion with matching replay and an isolated successful pointer reference. |
| [C · Disclosure route](examples/evidence/C.json) | An alternative keyboard completion path through a disclosure control. |
| [D · Unspecified setup](examples/evidence/D.json) | Unsupported scope abstention before browser execution or inference. |

Click **HTML report** from an open result to export the claim, evidence origin, trace, replay, and limitations. [Demo guide](docs/DEMO_GUIDE.md)

### Live local Gemma 3 4B

Install the verified Ollama version or reuse your existing local installation. Obtain Gemma 3 4B Instruct Q4_K_M from an authorized source under the Gemma terms. The release used the cached text GGUF from Ollama's Gemma 3 registry. Models and executables are external downloads. [Gemma 3 model](https://ollama.com/library/gemma3:4b) · [Gemma terms](https://ai.google.dev/gemma/terms) · [Ollama model import](https://docs.ollama.com/import)

In a separate PowerShell window, start Ollama with a dedicated model store:

```powershell
$env:OLLAMA_HOST = '127.0.0.1:11479'
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_MODELS = Join-Path $env:LOCALAPPDATA 'ACCESSPROOF/ollama-models'
ollama serve
```

For a new model store, import the verified text GGUF in a second shell. Change the input path to your local file:

```powershell
$env:OLLAMA_HOST = '127.0.0.1:11479'
$gguf = (Resolve-Path '.\gemma3-4b-q4_k_m.gguf').Path
$expected = 'f06e91e18fc74295d0c781bf91622508c75655e2c18ed869d52447ffe1e667e1'
if ((Get-FileHash -LiteralPath $gguf -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expected) {
    throw 'The GGUF differs from the verified release artifact.'
}
$modelfile = Join-Path ([System.IO.Path]::GetTempPath()) 'Accessproof.Modelfile'
[System.IO.File]::WriteAllText($modelfile, "FROM $gguf`n", [System.Text.UTF8Encoding]::new($false))
ollama create accessproof-gemma4b -f $modelfile
```

In the application shell, set the exact tag and check the manifest before running. The application configures 4,096 context tokens.

```powershell
$python = Join-Path $PWD '.venv/Scripts/python.exe'
$env:PYTHONPATH = Join-Path $PWD 'src'
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $PWD 'artifacts/playwright-browsers'
$env:ACCESSPROOF_LOCAL_MODEL = 'accessproof-gemma4b:latest'
$tags = Invoke-RestMethod 'http://127.0.0.1:11479/api/tags'
$tags.models | Where-Object name -eq $env:ACCESSPROOF_LOCAL_MODEL | Select-Object name,digest
Invoke-RestMethod 'http://127.0.0.1:11479/api/generate' -Method Post -ContentType 'application/json' -Body '{"model":"accessproof-gemma4b:latest","stream":false,"keep_alive":"10m","options":{"num_ctx":4096}}'
& $python -m accessproof.workspace --port 8765
```

The verified manifest SHA-256 was `2b51b4d250b91447b6fe25935d29bb60d05bbdd546e8d2cfcec95dcd5d62ea08`. If a different Ollama version or model import yields a different manifest, record the difference when reporting a reproduction.

## Exploratory evaluation

| Accessible tasks completed | Developer-authored, 12 total cases | Independent auditor-authored, 6 total cases |
| --- | ---: | ---: |
| Fixed keyboard | 7/8 | 1/4 |
| Task-only Gemma | 5/8 | 0/4 |
| ACCESSPROOF | 4/8 | 0/4 |

**Claim conditioning did not demonstrate a completion advantage in either exploratory evaluation set.** Both sets used small synthetic datasets and one trial per method and case. The same developer authored the fixed baseline vocabulary rules and the developer evaluation fixtures. The independent results come from the auditor's aggregate report. Reviewer usefulness and performance on real vendor software remain unmeasured. [Benchmark report](docs/BENCHMARK_REPORT.md) · [Frozen protocol](docs/EVALUATION_PROTOCOL.md) · [Developer comparison rows](examples/evaluation/results.csv)

## Software checks

Forensic Studio RC1 passed **78 checks** in the final combined run, including 68 regression checks and 10 model-suite checks. Two of the model-suite checks verify unsupported preflight without inference. These checks establish software behavior on the tested setup. Agent task completion is reported in the evaluation table above. [Recorded pytest output](examples/verification/studio-checks.txt) · [Release verification](docs/design/IMPLEMENTATION_REPORT.md)

```powershell
& $python -m pytest -q -m 'not real_model'
# After the verified local model is running and explicitly selected
& $python -m pytest -q
```

## Licensing

The owner's project license is undecided. This public source publication includes third-party terms and attribution information. [Third-party licensing and assets](THIRD_PARTY_NOTICES.md)
