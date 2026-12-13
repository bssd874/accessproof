# ACCESSPROOF V2.3 Cloud Live

This is a separate, post-hackathon build. The published Agent Stack 48 window closed December 13, 2026 at 23:00 WIB. RC1, the competition materials, the V2.2 benchmark, and the recorded Vercel showcase remain separate. [Organizer schedule](https://luma.com/lablab-ckep) [Recorded fallback](https://accessproof-recorded-studio.vercel.app/)

## Configuration and local acceptance

1. In Google AI Studio, select or create a Gemini Developer API project with **billing disabled**, confirm that the account and region have a free quota, and create an API key restricted to the Gemini API. Google lists both configured model IDs as eligible for standard free-tier text input and output. Eligibility and available limits vary by project. [API key management](https://ai.google.dev/gemini-api/docs/api-key) [Model pricing](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.5-flash-lite) [Rate limits](https://ai.google.dev/gemini-api/docs/rate-limits)
2. From this directory, create a gitignored `.env` using `.env.example` if one is absent. Set `GEMINI_API_KEY`, `ACCESSPROOF_REVIEWER_PASSWORD`, and `ACCESSPROOF_FREE_TIER_CONFIRMED=true`. Keep `ACCESSPROOF_GEMINI_LOOPBACK=true` for development. Choose the reviewer password as a random URL-safe string of at least 24 characters. Use a password manager or the Python `secrets` module. Keep both secrets outside chat, source control, screenshots and logs.
3. In a standalone checkout, create a virtual environment, install `.[test]`, and run `python -m playwright install chromium` in that environment. Use that interpreter and set `PYTHONPATH` to `src`. In the existing isolated Windows working copy, reuse the verified parent environment and Chromium:

```powershell
$project = (Resolve-Path ../..).Path
$python = Join-Path $project '.venv/Scripts/python.exe'
$env:PYTHONPATH = Join-Path $PWD 'src'
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $project 'artifacts/playwright-browsers'
& $python -m accessproof.cloud
```

Open `http://127.0.0.1:8767/` and authenticate with username `reviewer` and the chosen password. Use `python -m accessproof.workspace` for the independent loopback Ollama edition. Its existing `ACCESSPROOF_LOCAL_MODEL` configuration remains in use.

## Render Free Docker Web Service

After the owner authorizes publication, connect the separate `v2.3-cloud-live` branch or a dedicated V2.3 repository to Render. In Render, choose **New → Blueprint** for `render.yaml`, or **New → Web Service** with runtime **Docker**, instance **Free**, and health check path `/healthz`. Use the V2.3 repository root as the Docker context. Stop if the dashboard requires a paid plan or resource. Leave Docker’s provided startup command in effect. [Render web services](https://render.com/docs/web-services) [Free hosting limits](https://render.com/docs/free)

Set the following in the service’s protected **Environment** panel, then deploy the isolated version. Use Render's `PORT` and `RENDER_EXTERNAL_URL`. If adding a custom domain later, set `ACCESSPROOF_PUBLIC_ORIGIN` to its exact HTTPS origin and confirm Render’s health-check Host matches it.

| Variable | Value |
| --- | --- |
| `ACCESSPROOF_MODEL_PROVIDER` | `gemini` |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` by default. Alternatively, explicitly select `gemini-3.1-flash-lite`. |
| `GEMINI_API_KEY` | Owner-provided key from the billing-disabled project |
| `ACCESSPROOF_FREE_TIER_CONFIRMED` | `true` after the billing check |
| `ACCESSPROOF_REVIEWER_PASSWORD` | Strong, separate reviewer password |
| `ACCESSPROOF_DAILY_MODEL_CALLS` | Default 40. Configurable from 1 to 100. |

The cloud gateway must use HTTPS. Leave `ACCESSPROOF_GEMINI_LOOPBACK` unset on Render. Direct browser access prompts for the reviewer credentials. Use the existing public recording when a reviewer has no credentials.

Verify the deployed `/healthz`, the reviewer login, and real A–D investigations. Run the same acceptance script for local Gemini or after hosting. It takes the reviewer password from the protected local environment and writes new JSON evidence, HTML exports, runtimes, and gateway-counted provider attempts to `artifacts/gemini-acceptance/`. It checks that D abstains before browser activity and inference. The host can have a healthy Chromium check before it has a usable Gemini key.

```powershell
& $python scripts/verify_gemini.py http://127.0.0.1:8767
# After a public HTTPS deployment, pass its exact HTTPS origin to the same script.
```

## Protection and operational limits

- Only the four registered synthetic fixtures can execute. The Gemini adapter reconstructs the prompt claim from the registry and sends focus, objective state, limited public fixture text, and attempted actions. Reviewer names and annotations stay in the gateway and evidence. Google discloses that free-tier inputs may be used to improve its products. [Gemini pricing disclosures](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.5-flash-lite)
- The gateway checks exact Host and Origin, reviewer authentication, a signed session cookie and a session-specific CSRF token. Live annotation and report receipts are scoped to the originating session. The protected provider key is sent only in the Gemini HTTPS header and removed from child-process environment variables.
- The service has one active investigation, at most eight admitted HTTP workers, bounded request sizes, at most ten provider calls per investigation, an eight-second network timeout and zero retries. The server charges model attempts to an atomic daily SQLite counter before sending the request. An hourly cap limits each session to four investigations and 30 writes, and the worker to eight investigations and 120 writes.
- SQLite preserves quota state across process restarts when its file survives. Render Free has an ephemeral filesystem, which can reset counters and temporary evidence after restarts or spin-down. Reviewer authentication stays mandatory on that plan. Keep the API project billing disabled. Download evidence before a restart. [Render Free storage behavior](https://render.com/docs/free#local-files-lost-on-redeploy)
- The service tries a real Chromium launch at startup. On Linux with readable cgroup counters, run logs report elapsed time and container memory counters. The peak is the container high-water mark, and the counters may be unavailable depending on the runtime. Confirm browser launch, memory, replay and export on the actual Render instance before reporting a successful deployment.
- The V2.2 evaluations used local Gemma, and claim conditioning did not demonstrate a completion advantage. The Gemini adapter does not change those results. [V2.2 benchmark](BENCHMARK_REPORT.md)

## Executed verification

- The combined Windows suite passed 92 checks, including the existing on-device Ollama suite and 14 new Gemini gateway checks. Gemini transport was mocked. A protected Chromium UI smoke check verified model and recorded labels, clean-context replay, and HTML export.
- The Debian-based image built in local Docker. Chromium 160.0.8195.19 ran with no container network, a 512 MiB memory ceiling, and a 0.10 CPU cap. The peak container memory was 336.8 MiB. Controlled provider responses yielded A and C completion with matching replay, an inconclusive and replayed B with a completed isolated pointer reference, and D unsupported-scope abstention with zero provider calls. A, B, and C took 12.780, 19.016, and 13.415 seconds respectively. These are local capacity checks.
- The owner’s Google API key and Render authorization were unavailable during verification. Genuine Gemini acceptance, Render deployment, and target-platform memory measurements remain pending.
