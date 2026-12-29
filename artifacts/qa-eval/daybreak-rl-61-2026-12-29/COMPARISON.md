# Daybreak Blue (gpt-5.6-sol, reasoning=low) vs gpt-4.1-mini — clean comparison

Date: 2026-12-30. Same pipeline, same 61 CTI sources (`sources-50plus.json`), run through a live API.
Only the model differs. Daybreak run config: `CR_MODEL_CHEAP=CR_MODEL_STRONG=gpt-5.6-sol`,
`CR_MAX_OUTPUT_TOKENS=16000`, `CR_REASONING_EFFORT=low`, fresh data dir (no cache carryover).
Cost: $45.44 / 163 analyze calls. Baseline: `fresh50-2026-12-29` (gpt-4.1-mini).

## Completeness (completed, non-control rows)

| metric | gpt-4.1-mini | Daybreak gpt-5.6-sol (low) |
|---|---|---|
| completed / 61 | 59 | 52 |
| avg victim hosts | 3.15 | 7.81 |
| avg attack points | 2.78 | 6.62 |
| >1 attack point | 71% | 96% |
| avg hosts that would deploy | 0.29 | 0.25 |
| deployable | 24% | 21% |
| PII DB (of PII sources) | 3% | 0% |

## Failure breakdown (8 of 61) — not model-quality failures
- 5 = `BudgetExceeded`: the run hit the $45 spend guard; those cases were refused, not failed.
- 3 = output still truncated: very large advisories exceed 16k output even at reasoning=low.
So true completion is ~57/61 with a higher budget; only ~3 need a larger output cap.

## Reading
On the same pipeline, the cyber-tuned frontier model yields ~2.5x the victim hosts and ~2.4x the
attack points, and far more multi-point scenarios (96% vs 71%), at similar deployability (21% vs 24%).
Deployability and PII-DB composition did not improve — those are gated by the local image catalogue
and the evidence/composition guards, not by extraction richness.

## Pipeline fixes required to run Daybreak at all (apps/api/app)
1. `llm/client.py`: drop `temperature` and retry when a model reports it unsupported (gpt-5.6-sol rejects it).
2. `config.py` + `llm/client.py`: env-configurable `CR_REASONING_EFFORT`; a reasoning model shares
   `max_output_tokens` between reasoning and output, so high effort truncates the JSON. Set to `low`.
3. Cache keying note: a truncated (invalid-JSON) response was cached as if successful and keyed without
   reasoning effort, so a re-run replayed the failure; used a fresh data dir. (Client cache keying is a
   follow-up: it should not cache a response the caller rejects, and should include reasoning in the key.)
