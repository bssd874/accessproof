# ACCESSPROOF V2.4 Vercel Native release

Verified on 14 December 2026 WIB. This post-hackathon release runs on a separate Vercel Hobby project with Fluid Compute, Neon Free PostgreSQL, and a billing-disabled Gemini project. V2.2 remains the competition submission. [Open the reviewer-gated Studio](https://accessproof-vercel-native-probe.vercel.app/)

The browser prompts for HTTP Basic authentication. Use `reviewer` and the password supplied by the project owner. Reviewers can sign in without a Vercel account. A reviewer session owns its live evidence and export access. The public health endpoint returns only a generic status. Preview and the immutable Production deployment URL still require Vercel Authentication. [Vercel Authentication](https://vercel.com/docs/deployment-protection/methods-to-protect-deployments/vercel-authentication)

## Production verification

The release promoted deployment `dpl_EiSYiYHJAyABsUfHsHoPEVWNjTE7` after staging the same 41-file upload used in Preview. Vercel reported a 95.37 MB FastAPI bundle in `iad1`. The Production function reported 5.504 seconds for the live investigation and replay. The HTTPS call took 6.008 seconds. This invocation did not report a cgroup memory peak.

| Check | Observed result |
| --- | --- |
| Reviewer access | Fresh Chromium context opened the Studio and loaded all four fixture controls. The anonymous context received HTTP 401 for the Studio, configuration, investigation, and report routes. `/healthz` returned HTTP 200. |
| Origin and request integrity | The noncanonical hostname, wrong origin, and invalid CSRF token each returned HTTP 403. The reviewer cookie was Secure, HttpOnly, and SameSite=Strict. |
| Live investigation | Fixture A completed with Chromium `158.0.8127.0`, two genuine `gemini-3.5-flash-lite` replies, and two keyboard actions. The assertion was “Preferences saved.” The verdict was `NO_ISSUE_OBSERVED` within the tested scope. |
| Replay and export | Replay matched the original. A later HTTPS request downloaded the stored JSON and matched it to the run response. A separate invocation exported the HTML. |
| Evidence ownership | A separate reviewer session received HTTP 404 for JSON and HTTP 403 for HTML and annotations, including when given the owner’s evidence proof. |
| Persistence and TLS | Separate invocations used Neon Free. The pooled connection retained `sslmode=verify-full`, the Amazon Linux trust bundle, and `channel_binding=require`. The app role lacks superuser, role-creation, and RLS-bypass privileges. |
| Distributed quotas and lease | Two requests received HTTP 503 while another database connection held the investigation lease. A fresh synthetic session seeded at its POST cap received HTTP 429 without incrementing the global POST counter. The daily Gemini ledger rose from 17 to 19, matching the two real calls. Existing usage counters were preserved. |
| Secret scan | Gitleaks found no leaks in the staged upload or local source history. A scan of 13 Production verification artifacts and 31 Vercel log records found no credential markers. Preview and Production secrets were independently configured in Vercel. |

## Protected Preview acceptance

| Fixture | Observed result |
| --- | --- |
| A | Completed with two genuine Gemini replies and matching replay. |
| B | First attempt timed out after one provider request and returned HTTP 503. A later attempt used ten replies, matched the keyboard replay, and finished `INCONCLUSIVE` with the keyboard objective pending. The isolated pointer reference completed. |
| C | Completed with four genuine Gemini replies and matching replay. |
| D | Abstained before Chromium startup or provider inference because the claim was unsupported. |

The Preview consumed 17 provider attempts and recorded 16 valid replies. The highest reported Preview peak was 760.57 MiB of the 2 GiB function limit. The application HTTP 429 came from a controlled quota check. The initial B provider timeout is retained in the acceptance record.

## Review scope and operating limits

- The hosted runner accepts four registered synthetic fixtures for WCAG 2.1.1 Keyboard. A successful path supports only the tested task. A failed or incomplete search stays inconclusive. Any procurement conclusion requires a human reviewer.
- The Production test covers Fixture A. The A–D Preview acceptance measures hosted integration behavior. Historical Gemma benchmarks remain separate from Gemini acceptance.
- The database caps model attempts at ten per run and forty per UTC day. One investigation can hold the lease at a time. Provider or hosting free-tier limits can pause live work sooner. [Vercel Hobby limits](https://vercel.com/docs/plans/hobby) · [Neon Free limits](https://neon.com/docs/introduction/plans)
- Reviewers share a project password. The app isolates browser sessions and binds evidence and annotations to their originating session. Export from that session before its 30-minute expiry. Stored runs have a 72-hour retention limit.

## Hold and rollback

In the isolated `accessproof-vercel-native-probe` project, set Vercel Authentication to **All Deployments** first to hold the stable alias behind Vercel sign-in. Confirm an anonymous request redirects to Vercel. If necessary, open the deployment history and roll back to the prior isolated Production deployment `dpl_GtDdQWn5cmAxox48PuAtbFcbDyoX`. From the linked project directory, the equivalent command is `vercel rollback dpl_GtDdQWn5cmAxox48PuAtbFcbDyoX --scope bssd874s-projects --yes`. Confirm the alias resolves to that deployment and remains Vercel-protected. The previous deployment was the feasibility bootstrap. Keep database state and usage counters intact. [Vercel rollback](https://vercel.com/docs/cli/rollback)
