# Daybreak Blue (gpt-5.6-sol) vs gpt-4.1-mini — completeness comparison

Date: 2026-12-29. Same pipeline, same 61 CTI sources (`sources-50plus.json`), run through a live API.
Only the model differs: `CR_MODEL_CHEAP=CR_MODEL_STRONG=gpt-5.6-sol` (OpenAI Daybreak Blue snapshot)
vs the `gpt-4.1-mini` baseline (`fresh50-2026-12-29`). Cost of the Daybreak run: $45.31 / 120 analyze calls.

## Headline numbers (completed, non-control rows)

| metric | gpt-4.1-mini | Daybreak gpt-5.6-sol |
|---|---|---|
| completed / 61 | 59 | 29 |
| failed | 1 | 31 |
| avg victim hosts | 3.15 | 7.21 |
| avg attack points | 2.78 | 6.17 |
| >1 attack point | 71% | 93% |
| avg hosts that would deploy | 0.29 | 0.31 |
| deployable | 24% | 21% |
| PII DB (of PII sources) | 3% | 3% |

## IMPORTANT caveat — the comparison is NOT yet apples-to-apples

All 31 Daybreak failures are the SAME failure: the `analyze` step returned **truncated JSON**
(valid but cut off mid-object, e.g. `"target_host_r…`). Cause: `CR_MAX_OUTPUT_TOKENS = 4000`,
tuned for gpt-4.1-mini's terse output. Daybreak (a) emits much longer, richer extractions and
(b) is a reasoning model, so reasoning tokens + the JSON share the 4000-token budget and the JSON
truncates. This is a pipeline-config mismatch, not a model quality problem.

Consequence: the "richer topology" numbers above (2x hosts, 2.2x attack points) are real for the
29 that fit, but are subject to survivorship bias — the longer/harder extractions are exactly the
ones that truncated and dropped out.

## To get a fair comparison
Re-run with a larger output budget (e.g. `CR_MAX_OUTPUT_TOKENS=16000`) so Daybreak's reasoning +
output fit. Expect higher cost (more output + reasoning tokens). Then recompute this table.

## Code change required for Daybreak at all
`apps/api/app/llm/client.py` now drops `temperature` and retries when a model reports it
unsupported (gpt-5.6-sol rejects `temperature`). Without it, every analyze call 502s.
