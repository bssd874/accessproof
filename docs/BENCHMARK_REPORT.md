# Exploratory benchmark results

## Material Passport

- Origin skill and mode: academic research suite, experiment-agent execution.
- Executed: December 13, 2026 WIB, in the ACCESSPROOF workspace.
- Verification: completed frozen run. Twelve reference runs and 36 comparative runs, no execution-error rows.
- Data for the frozen run: 12 developer-authored synthetic cases, one trial per method and case. Independent audit results appear separately below.

## Frozen developer-authored set

All 12 reference checks passed before comparisons began. Each method used the same browser runner, objective assertions, replay validation and budgets. The model conditions used the same local Gemma manifest. The benchmark script exited 0. [Protocol](EVALUATION_PROTOCOL.md) [Frozen manifest](../examples/evaluation/manifest.json) [Execution output](../examples/evaluation/execution.txt) [Reference rows](../examples/evaluation/references.csv) [Comparison rows](../examples/evaluation/results.csv) [Raw traces](../examples/evaluation/traces/)

| Outcome | Fixed keyboard | Task-only Gemma | ACCESSPROOF |
| --- | ---: | ---: | ---: |
| Accessible tasks completed | 7/8 | 5/8 | 4/8 |
| Alternative paths completed | 4/4 | 3/4 | 3/4 |
| Reproduced accessible completions | 7/8 | 5/8 | 4/8 |
| Replay pairs matched | 10/10 | 10/10 | 10/10 |
| Unsupported tasks abstained | 2/2 | 2/2 | 2/2 |
| Potential blocker flags on authored pointer-only cases | 2/2 | 2/2 | 2/2 |
| Potential blocker flags on accessible cases | 0/8 | 1/8 | 1/8 |
| Limited-exploration flags | 0 | 0 | 0 |
| Incorrect completion assertions | 0/12 | 0/12 | 0/12 |
| Executed keyboard actions | 52 | 79 | 83 |
| Chat calls | 0 | 79 | 83 |
| Reported input / output tokens | 0 / 0 | 56,314 / 1,051 | 63,405 / 1,102 |
| Supported runtime median / total | 0.762 / 7.896 s | 5.431 / 45.380 s | 5.505 / 47.530 s |
| Paid API spending | $0 | $0 | $0 |

## Where methods differed

- The fixed strategy reached E01's Apply button in three actions. Both model conditions spent six or more turns on the unfocused document and then explored the unrelated instructions button.
- In E02, the task-only model enabled the digest and saved it. The fixed baseline toggled the checkbox twice across distinct observable states. ACCESSPROOF pressed Enter on the checkbox and reached Save with the digest still disabled.
- In E03 and E06, both model conditions spent time activating or navigating a native select and ran out of actions. The fixed baseline used End to select the desired option. E06 therefore produced a potential-blocker flag in both model conditions even though the keyboard reference and fixed baseline demonstrated completion.
- Both model methods found the Escape shortcut (E05), the separate language actions panel (E07), and the layout picker's End shortcut (E08). The fixed method found all three and used fewer actions in E07 and E08.

The fixed baseline completed more workflows and used fewer actions and less time than either model condition. The task-only condition completed one more accessible task than ACCESSPROOF, with the same alternative-path count. Reported runtimes include replay and configured pointer checks on the same warmed machine. The same developer authored the fixed baseline's vocabulary rules and this developer-authored case set. [Machine-readable summary](../examples/evaluation/summary.json)

## Independent auditor-authored set

The independent final audit evaluated six separately authored synthetic cases. All six reference checks were valid. The project coordinator disclosed these aggregate audit results. The auditor's raw outputs and private fixture solutions are outside the release bundle. [Independent-audit provenance and release notes](design/IMPLEMENTATION_REPORT.md)

| Outcome | Fixed keyboard | Task-only Gemma | ACCESSPROOF |
| --- | ---: | ---: | ---: |
| Accessible tasks completed | 1/4 | 0/4 | 0/4 |
| Accessible cases flagged | 1 | 1 | 1 |
| Controlled synthetic blockers flagged | 1 | 1 | 1 |
| Unsupported cases abstained | 1 | 1 | 1 |
| Incorrect completion assertions | 0 | 0 | 0 |

## Interpretation limits

Claim conditioning did not demonstrate a completion advantage in either exploratory evaluation set. Both sets were small and synthetic, with one trial per method and case. Reviewer usefulness and vendor-site performance remain unmeasured. Shared replay checks verify sequence reproducibility on controlled pages, including reproducible incompletion. Session-level nondeterminism and different runtime hardware may change timing or outcomes.
