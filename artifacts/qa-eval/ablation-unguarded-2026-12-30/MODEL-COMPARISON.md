# Guarded pipeline: model comparison

Run 2026-12-30. Same pipeline (`scripts/qa_completeness_eval.py`), same 61 sources (`sources-50plus.json`), 60 real reports counted, the control excluded. Only the model differs. Table from `scripts/qa_guard_ablation.py measure`; completeness figures come from each run's `report-completeness.json`.

| Model | Completed | Avg victim hosts | Avg attack points | More than 1 attack point | Deployable | Quotes word for word | Quotes accepted | Median analysis time | Cost (estimate) |
|---|---|---|---|---|---|---|---|---|---|
| gpt-4.1-mini | 59/60 | 3.15 | 2.78 | 42/59 (71.2%) | 14/59 (23.7%) | 1751/2508 (69.8%) | 1872/2508 (74.6%) | 77.4 s | not recorded |
| gpt-5.6-sol | 52/60 | 7.81 | 6.62 | 50/52 (96.2%) | 11/52 (21.2%) | 3247/3306 (98.2%) | 3248/3306 (98.2%) | 72.55 s | USD 45.44, 163 calls |
| claude-haiku-5-5 | 60/60 | 3.6 | 3.37 | 48/60 (80.0%) | 11/60 (18.3%) | 2295/2308 (99.4%) | 2295/2308 (99.4%) | 81.2 s | USD 1.02, 181 calls |
| claude-sonnet-5-6 | 60/60 | 6.55 | 5.75 | 55/60 (91.7%) | 19/60 (31.7%) | 4861/4863 (100.0%) | 4861/4863 (100.0%) | 110.9 s | USD 19.18, 181 calls |

## How to read it

- **Completed:** the scenario was saved. gpt-4.1-mini lost 1 source (malformed LLM output). gpt-5.6-sol lost 8: 5 were refused by the USD 45 spend guard and 3 answers were cut off at the output cap, so its figures are over 52 sources, not 60.
- **Victim hosts and attack points:** as defined in `artifacts/qa-eval/README.md`. More is not proven better; nobody checked the extra hosts against the reports.
- **Deployable:** IaC was generated. This depends on the component catalogue more than on the model.
- **Quotes:** all quotes on hosts, services, actions, relations and artifacts, graded with the product grader (`quote-grade-v2`). "Word for word" = `exact`; "accepted" = `exact` or `strong`.
- **Median analysis time:** wall time of the analyze call (3 LLM calls), 3 sources in parallel. One Sonnet source (`csa-2023-230315`) came from the response cache after the smoke test.
- **Cost:** the pipeline's own ledger estimate. Not recorded for the gpt-4.1-mini run. Sonnet's smoke test adds USD 0.43.

## Settings

| Model | Folder | Settings |
|---|---|---|
| gpt-4.1-mini | `fresh50-2026-12-29` | temperature 0, JSON mode, output cap up to 12,000 tokens |
| gpt-5.6-sol | `daybreak-rl-61-2026-12-29` | reasoning effort low, output cap 16,000 (see its `COMPARISON.md`) |
| claude-haiku-5-5 | `claude-haiku-5-5-61-2026-12-30` | effort low, thinking on, `max_tokens` up to 64,000, no temperature |
| claude-sonnet-5-6 | `claude-sonnet-5-6-61-2026-12-30` | same as Haiku |

## What had to change to run Claude

- `apps/api/app/llm/client.py` got an Anthropic path for `claude-*` model ids (commit `2c1feda`).
- At the default effort Haiku used all 32,000 tokens on thinking and returned cut-off JSON on a long report. Effort `low` and a 64,000-token cap fixed it: 61 of 61 analyses returned valid JSON for both models.
- The provider's cyber safeguard refused 3 of 61 unguarded Sonnet calls and 0 of the guarded Sonnet calls. Haiku had no refusals.

## Limits

One run per model. Request settings differ by provider, so this is a comparison of working configurations, not of models alone. The unguarded comparison is in `ABLATION.md`.
