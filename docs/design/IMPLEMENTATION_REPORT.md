# Forensic Investigation Studio RC1 verification

The public tree was curated from the owner-approved RC1 archive. Production source, test source, all 24 files covered by the frozen evaluation manifest, and the published developer benchmark data retain the approved archive bytes.

RC1 SHA-256: `d7df315df86883e7b43558cc68ad88fef9126cee101834bdb70d7858d19ad25b`.

- The final combined run passed 78 checks in 82.26 seconds. The first attempt passed 77 checks and had a Windows loopback connection abort in the request-boundary test. The test passed 12 isolated reruns and the unchanged full rerun. [Final output](../../examples/verification/studio-checks.txt)
- The complete local workspace check verified 89 historical artifacts and 24 frozen inputs. The original RC and private working files are retained outside the public tree. [Hash and representative contrast output](../../examples/verification/studio-integrity-and-contrast.txt)
- The combined run included genuine local Gemma inference on supported fixtures and preflight without inference on fixture D. The live B capture used ten keyboard actions. Its replay matched and its keyboard assertion remained pending. The separate pointer reference completed.
- QA exercised four viewport sizes, keyboard-operated controls and focus indicators. Manual assistive-technology and human reviewer validation are pending.
- The independent auditor authored six synthetic cases. Their aggregate results were provided for disclosure by the project coordinator. Private raw traces, reviewer artifacts, and solutions are outside the public tree. [Evaluation provenance](../BENCHMARK_REPORT.md)

[Production studio capture](../../design/exports/final-demo-1920x1080.png) · [Setup](../../README.md)
