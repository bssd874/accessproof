# V2.4 local verification and security report

The test environment combined Python 3.12, FastAPI, real PostgreSQL 15.2 on an internal Docker network, and packaged Chromium 158.0.8127.0. Tests exercised the Vercel entry point in ASGI and replaced the Gemini network transport with controlled responses. The simulated provider call counters describe calls to that test adapter. Hosted Gemini acceptance is a separate approval gate.

The final native suite passed 9 checks in 30.81 seconds. The inherited suite passed 82 checks in 78.86 seconds with 10 `real_model` cases deselected. The migration applied once and returned `Schema already current` on repetition. No paid API calls were made.

| Control | Local check |
| --- | --- |
| Mandatory authentication | Anonymous UI, API, evidence, and annotation requests returned 401. The one public health response contains a status field only. |
| Authority and origin | Requests with a wrong or duplicate Host or Origin were rejected. Forwarded headers cannot supply a missing or corrected authority or origin. |
| Reviewer sessions and CSRF | Cookies carry `__Host-`, `Secure`, `HttpOnly`, and `SameSite=Strict`. Wrong CSRF tokens and expired database sessions were rejected. Refresh issued a new session-specific token. |
| Request bounds and safe errors | Oversize input returned 413 and malformed JSON or missing media type returned 400. The app uses bounded request streaming and a bounded HTML export. |
| Atomic quotas | Concurrent independent connections reserved exactly ten calls per investigation. A new store instance observed the same forty-attempt daily counter. A rejected per-session POST did not consume its global budget. |
| Safe investigation leases | Competing database clients obtained one lease. An expired lease could be replaced, and the old token could neither reserve, save, nor release the replacement. Competing HTTP investigations returned 503. |
| Failure evidence | A controlled provider 429 saved and exported `INCONCLUSIVE` evidence. A failed quota reservation issued zero calls to provider transport. |
| Session isolation and exports | A fresh app instance retrieved saved evidence for its originating session. Another session could neither fetch it nor annotate or report it. Modified evidence and annotations were rejected. The owner downloaded JSON and HTML, and a recorded report remained available. |
| Deployment safeguards | A Vercel production target without release approval failed closed, and hosted DB configuration without TLS hostname verification was rejected. |

Initial local diagnostics were retained. WSL shut down the disposable PostgreSQL daemon between separate shell commands, so the successful test command held WSL open through migration and verification. A later entry-point assertion expected a longer text label than the actual Studio title. The assertion was corrected to match the unchanged frontend.

## Controlled local fixture results

| Fixture | Verdict | Controlled calls | Keyboard actions | Replay | Run-handler time |
| --- | --- | ---: | ---: | --- | ---: |
| A | `NO_ISSUE_OBSERVED` | 2 | 2 | Matched | 4.438 s |
| B | `INCONCLUSIVE` | 4 | 3 | Matched, isolated pointer completed | 4.113 s |
| C | `NO_ISSUE_OBSERVED` | 4 | 4 | Matched | 6.326 s |
| D | `INCONCLUSIVE` | 0 | 0 | Abstained before Chromium | 0.049 s |

During the controlled series, the cgroup reached 542,736,384 bytes under a 2 GiB limit. Scratch growth peaked at 235,266,048 bytes. The upload allowlist staged 41 files totaling 76,798,459 bytes. Gitleaks reported zero findings in that tree and the inherited Git history, and the staging check found zero local environment files or credential files. The upload size measures local source and bundled browser assets. Vercel still needs to build and measure the V2.4 deployed function.

Hosted follow-up covers actual Vercel ingress headers, memory and `/tmp` under cold and warm runs, Neon accounts and cross-instance persistence, actual provider responses A–D, and reviewer access from the approved Preview. Keep the preview behind Vercel Authentication until production receives separate approval.
