# Acceptance report: `agent/test-eng`

Date: 2026-12-29. Base: 4699647 (integrated HEAD).

## Verdict: GREEN, with one operator action

| Suite | Before | Final |
|---|---|---|
| `pytest -q` (repo root) | 28 failed, 1193 passed, 1 skipped | **0 failed, 1227 passed, 4 skipped** (284 s) |
| Playwright, `CR_E2E_LLM=fixed` | 22 failed, 0 passed, 24 skipped or not run | **0 failed, 40 passed, 7 skipped** (2.2 min) |
| `tsc --noEmit` / `i18n:check` | | pass / pass (0 hard-coded strings) |

**Action needed: the OpenAI key in the main `.env` is refused as expired (401).** Importing a report in the product fails
until it is renewed. The Playwright result above therefore uses a fixed analysis answer from a local stand-in: no model was
called. Against the real LLM, the two `full-flow` tests skip with that reason, so **real report analysis is not verified**.

The green result also does not cover a real Proxmox host (mocked here) or the student Kali page in a browser (API tests only).

## Product bugs found and fixed

| Bug | Fix |
|---|---|
| Attack-flow page sometimes opened without fitting the graph (7 of 18 loads at phone size): the one-time fit was dropped if the cards were measured before React Flow's `onInit`. On a phone the fields were then 28 px high. | `FlowPage.tsx`: the fit waits for both events. 40 of 40 loads correct afterwards. |
| Signed-in user name was 13 px on phones, below the project's 14 px minimum. | `theme.css`: 14 px at 760 px and below. |

No backend product code was changed. The stale-host guard is unchanged.

## Triage: pytest (28 failures)

| Tests | Count | Cause | Action |
|---|---|---|---|
| `test_local_compose_integration.py` | 2 | Stale fixture: deployed hosts had no backing service, so the stale-host guard answered 422 | Added the matching `hosts`/`services` |
| `test_segmentation_real.py` (2), `test_not_deployed_validation.py` (1), `test_log4shell_product_validation.py` (1), `test_struts_product_validation.py` (1), `test_struts_multiaction_attribution.py` (1) | 6 | Same | Same. The three vulnerable-image tests now skip with the real reason (D6) instead of "transient infra" |
| M9 `review/`: delayed launch after cancel | 1 | Obsolete: the runner now uses fenced PVE operations | Rewritten against the fence, both outcomes |
| M9 `review2/`: public-batch cancel, Proxmox fail-closed reason | 2 | Obsolete result shape and reason text | Updated |
| M9 `review3/`: remaining actions (2), newer job hides older | 3 | Obsolete cancel result shape | Updated |
| M9 `review4/`: cancel results (4), spoof cases (10) | 14 | Obsolete result shape; patched a removed function | Updated. "Never launched" checks now watch the current transport; before, they could not fail |

Also added `pytest.ini`: test subsets now import `app`, and `cr_contracts` comes from this checkout.

## Triage: Playwright (22 failures)

All 22 failed first for one reason: the specs predate the login page. The run now creates a temporary instructor, signs in
through the real login endpoint, and removes the account afterwards. That exposed the following:

| Test | Cause | Action |
|---|---|---|
| `full-flow` (analysis) | Environment: expired LLM key | Skips on a refused credential only; `CR_E2E_LLM=fixed` runs the whole flow |
| `full-flow` (deploy), `qa-fixes` (version basis) | Obsolete: address panel removed from the deploy page in 909e3e1 | Check the API: ports bound to 127.0.0.1 only. `qa-fixes` also checks that the port answers |
| `qa-fixes` (version basis) | Obsolete CSS class after the topology restyle | Selector updated |
| `qa-fixes` (deploy record reason) | Obsolete: `down` with nothing deployed now succeeds by design | Uses a refused `up` instead |
| `inventory-panel` (zh-TW flow) | Obsolete wording | Reads the locale file |
| `inventory-panel` (zh-TW flow, phone width) | Obsolete: host OS adjustment is locked, and the API refuses it | Asserts the lock; version choice is tested on a service row |
| `mobile-rwd` (16 tests, previously skipped) | Needed a hand-supplied scenario | Prepares its own. This exposed both product bugs |

The remaining failures needed only the login fix.

## New acceptance tests

`tests/acceptance/test_platform_acceptance.py` (8 tests, public API, fixed LLM answer, fake PVE behind the real request guard):

- **Import and enrichment:** import records only what the report says; a personal-data report goes import -> enrich -> topology -> IaC with a composed PII database and an exfiltration goal.
- **kali-lab:** a student gets an isolated Kali and target, and teardown frees both; the brief describes only the caller's own lab.
- **Instructor controls:** delete, unassign (one, then all), reset and solve again; students are refused.

Six deliberate defects were put into a scratch copy to test these tests; all six were caught.

`apps/web/e2e/auth.spec.ts`: login required, wrong password, login, reload, and logout ending the server session.

## Residual skips

| Skipped | Count | Needs |
|---|---|---|
| pytest: Struts Proxmox product flow | 1 | `CR_DEPLOY_BACKEND=proxmox` and a real PVE |
| pytest: Log4Shell, Struts, Struts multi-action | 3 | An isolated Proxmox worker (D6: local Docker refuses vulnerable images) |
| Playwright: instructor access panel | 7 | Not environment: the panel was removed in 909e3e1 |
| Playwright: `full-flow`, only without `CR_E2E_LLM=fixed` | 2 | A valid LLM key |

## Decision for the Lead

The deploy page no longer shows the address of a running lab; the API still returns it. If the removal is final, delete
`InstructorAccess.tsx` and its 7 skipped tests. If not, restore the panel and remove the skip.

## Reproduce

```bash
CR_DEPLOY_BACKEND=local-docker CR_DATA_DIR=$(mktemp -d) .venv/bin/python -m pytest -q -rs

cd apps/web    # CR_VENV and CR_ENV_FILE are needed in a worktree
CR_E2E_LLM=fixed CR_DATA_DIR=$(mktemp -d) CR_E2E_API_PORT=8177 CR_E2E_WEB_PORT=5284 \
CR_E2E_ARTIFACTS=$(mktemp -d) npx playwright test
```

Both runs deploy harmless labs on local Docker. No lab containers or networks were left behind. The final runs had no PVE credentials.
