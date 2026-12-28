# QA and report completeness evaluation

Run on 2026-12-29, branch `agent/qa-eval`, code at `0c3f4e9`. Isolated stack: own API, data folder and account, local Docker backend.

## Status

| Part | Result |
|---|---|
| A. Browser, import to report | **Not passed end to end.** Analysis fails: the OpenAI key is expired (401). All later stages pass on seeded scenarios. |
| B. Completeness, 25 sources | **Baseline from cached-replay only. 0 fresh rows.** See `SCORECARD.md`. |

No LLM call succeeded, so API spend was US$0. Both parts need a fresh run when the key works.

## Part A: browser

| Stage | cisa-aa20-296a (5 hosts) | demo-web-db (2 hosts) |
|---|---|---|
| 01 import form and file upload | pass | pass |
| 02 analysis | **FAIL** (expired key; the UI explains it clearly) | **FAIL** (same) |
| 03 analysis view, 04 flow, 05 dependencies, 06 topology, 07 IaC, 08 approve | pass | pass |
| 09 deploy on local Docker | pass (1 of 5 hosts deploys) | pass (2 of 2 hosts deploy) |
| 10 report | pass, 23 checks, all 5 hosts listed | pass, 15 checks, both hosts listed |
| 11 teardown, no containers left | pass | pass |

- Stages 03-11 use a **seeded** earlier analysis result, not the file uploaded in stage 01. `run-log.json` records this.
- The demo seed's old quote grades were changed to `none` so it could be saved (see bug 1).
- Report levels: `env_build` PARTIAL / PASS, `behavior_repro` NOT_TESTED in both, `full_chain` PARTIAL in both. No attack was reproduced.
- Traces and videos are not committed: they contain login data. The password was removed from the HTML reports.

### Bugs found (not fixed, outside this task's scope)

1. **Older scenarios cannot be saved.** `apps/api/app/routers/scenario.py:85` returns `quote_match: "未分級"` for ungraded quotes, but the contract rejects that value on PUT (422). The Flow page shows "儲存失敗". Evidence: `browser/bug-legacy-save-422/`.
2. **Unsupported ports block a whole scenario.** csa-2023-230907 (6 hosts) fails IaC because the nginx substitute gets ports 22 and 3389 from other services on the same host.
3. **Unsupported WordPress guess.** csa-2023-231213: the planner adds WordPress, with no evidence reference, to the JetBrains TeamCity host. IaC then fails because WordPress needs a MySQL host.

## Part B: completeness

**cached-replay** means: the analysis is the stored output of an earlier eval (2026-11, older analysis prompt). Extract, dependencies, topology, inventory, IaC and report were real calls to the current API. Each row has the origin file and its hash.
The current prompt extracts differently. One current-prompt Equifax run on the live API, before the isolated stack existed, gave 4 victim hosts; the replay gives 2. That run is not in the scorecard and its raw file was not kept. Expect fresh numbers to differ.

Replay file choice is fixed: eval-100, then eval-200, then keyed eval run 1. The source list was fixed before any results were seen.

### API sequence

`POST /api/ingest/extract` → `POST /api/ingest/analyze` (skipped in replay) → `POST /api/planning/{id}/dependencies` → `POST /api/planning/{id}/topology` → `GET /api/planning/{id}/inventory` → `POST /api/iac/{id}/generate` → `GET /api/validate/{id}/report` → `GET /api/poc/{id}/report` → `GET /api/scenario/{id}`

### Definitions

- **host_count**: victim hosts in the topology, deployable or not. Attacker machines are not counted.
- **attack_point_count**: victim hosts that at least one attack action targets.
- **has_pii_database**: a host or service named as a database, where its own text, its quotes or actions on that host mention personal data. Pattern match; positive rows and database names were checked by hand. `NTDS.dit` is not counted.
- **deployable**: the API generated IaC. This can be a stand-in only: MOVEit deploys just MySQL, with no MOVEit application.
- **Points /8**: one each for more than one host, more than one attack point, any connection, no untargeted action, PII database, PII database deploys, deployable, vulnerable image deploys. Ties: more hosts first.
- **validation_report** is empty in every row because Part B deploys nothing.
- Several advisories describe a campaign, not one single incident.

### Gaps for the enrichment work to close

1. No scenario deploys more than one victim host. 15 of 25 have no deployable host at all.
2. 5 of the 7 sources that mention personal data have no PII database. Equifax has one, but it does not deploy.
3. 14 of 25 topologies have no connection, so there is no path to an internal target.
4. The exploited application is usually missing. Only Equifax gets a vulnerable image.
5. 34 of 296 actions have no target host in the topology.

Composed items are 0 now, as expected before enrichment.

## Run again with a working key

```sh
CR_QA_DATA=<new dir> CR_QA_ADMIN_PASS=<any> CR_QA_ENV_FILE=<.env> CR_QA_VENV=<venv> scripts/qa_isolated_api.sh
python3 scripts/qa_completeness_eval.py run --sources artifacts/qa-eval/sources.json --out <new folder>
```

`sources.json` reads the CISA PDFs from the sibling `eval-100` worktree. Browser spec: `apps/web/e2e/qa-pipeline.spec.ts` (settings in its header). Run `scripts/qa_scrub_report.py` on its HTML report before committing.
