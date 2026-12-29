# ARTEX-inspired rework — gap analysis

Spec: `docs/artex-reference-brief.md`. ARTEX is a design reference only; no ARTEX code was read into this
repository, copied or ported. This file compares what CyberRange had on `agent/auto-flag` (commit e452e6a)
with the three rounds of the brief, so that each round changes only what is missing.

## What CyberRange already has

| Subject | Where | State |
|---|---|---|
| Hosts and services | Scenario IR `hosts`, `services`; `environment_plan.hosts` with `component_mode`, `substitute_for`, `substitute_basis`, `substitute_origin`; `iac.generator.inspect_plan` resolves each plan host to the component it deploys | Complete. One authority (`inspect_plan`) says what a host really deploys. |
| Source quotes | IR `evidence[]` (`quote`, `locator`, `quote_match`); `actions[].evidence_refs`, `relations[].evidence_refs` | Complete. Shown in Flow and Import. |
| Temporal vs dependency | `relations[].kind`; `poc.service._predecessors` uses `dependency` only; `chain.validation` never makes an edge from time order | Complete. Not changed. |
| Two-step state hand-over | `chain.validation._transfer_for`: a `produced` receipt in the predecessor run and a `consumed` receipt in the successor run must match on state id, value hash, run id and source evidence, in the same job | Complete. Not changed. |
| Real evidence | `poc.runner` writes hash-recorded artifacts in `poc-runs/<scenario>/<run>/`; `chain.evidence.execution_log` binds a result to one run, one IR snapshot and one deployment; `verify_execution` gives PASS only with a registered verifier and the marker in the artifact bytes | Complete. Not changed. |
| Full chain verdict | `validate_chain`: all actions PASS, declared edges cited, order correct, all transfers verified | Complete. Not changed. |
| Module 8 checks | `validator.runner`: service, version, connectivity, liveness, attack probe, segmentation, per-action checks; three levels kept apart | Complete as checks. |
| Substitute vs original | `SubstituteCard`, `VersionBasisCard` (per host, from the current plan); `fidelity.substitutes_used` (per run) | Per host only. Not per step. |
| Graph canvases | TopologyPage, FlowPage, AttackReplay, PlacementPanel | Exist. Round 2. |

## Round 1 — Traceability

| Need | Before | Gap |
|---|---|---|
| Step → host and service it ran against | PoC plan has `target_host_ref` and `service_ref` as raw ids in one mixed column. The host the runner really hit is only in the hashed run log. Module 8 checks carry the host only inside the check name. | No structured link. The log's target was never shown. |
| Step → source quote | The quote is on the IR action. The PoC page and the Report page did not show it. | The user had to go to Flow and find the step again. |
| Step → actual evidence | PoC result card showed evidence file paths and hashes, not the content. Module 8 `check.evidence` is the path of the saved report itself; the page showed that path under "Evidence output". | No way to read what happened. The module 8 link was circular. |
| One click | None. | Missing. |
| Substitute vs original, per step | Only per host, in a different card from the result. A PASS on a substitute and a PASS on the original product looked the same in the check table and in the PoC result. | Missing where the result is read. |
| Redundancy | PoC page: "five metrics, never merged" said three times (section text, notice, backend summary); result card repeated internal paths and hashes. Report page: substitutes listed twice (card from the plan, table from the report). | Removed in Round 1 where touched. |

Round 1 adds (this commit):

- `app/traceability.py`: one function that says what a plan host deploys: `original`, `substitute`,
  `not_deployed` or `unknown`. Module 8 and module 9 both use it.
- Module 8: each check records `host_ref`, `source_host_ref`, `port` and the `target` as deployed when the
  check ran. Additive fields; old reports stay valid and show "not recorded".
- Module 9: `GET /api/poc/{id}/trace` (read-only join of plan, IR, current job runs, verified status,
  hashed log, module 8 checks) and `GET /api/poc/{id}/trace/evidence` (content of one evidence file of the
  selected run; hash-checked, found by action and index, never by a path from the client).
  The frozen `poc-validation` shapes are not changed.
- Web: one trace dialog, opened with one click from the PoC plan row, the PoC result, the chain row and each
  Report check. It shows host, service, substitute or original, source quotes, what was tested, what
  happened and the evidence content. A target tag is also in the rows.

Not changed in Round 1: verdict rules, chain rules, guards, the canvases.

## Round 2 — Graphs (not started)

| Need | Now | Gap |
|---|---|---|
| Automatic layout | `lib/layout.ts` (Topology), manual positions in Flow, fixed three columns in AttackReplay | No shared layout; AttackReplay cuts each column at five hosts. |
| Status colours | Each canvas has its own colour map | No shared status legend. |
| Node detail panel | Flow has an inspector. Topology, AttackReplay and PlacementPanel do not. | Round 1 trace data can fill this panel. |
| Collapse / expand | None | Missing. |
| VM vs container | `runtime` is in the plan; not drawn | Missing. |
| Network segments | Topology draws networks; AttackReplay draws two fixed zones | AttackReplay does not show real segments. |
| Allowed and blocked connections | `connections` drawn in Topology; `verify_blocked` not drawn | Blocked paths missing. |
| Deployment state | Deploy page only | Not on the graph. |
| Nothing loops | AttackReplay restarts its animation without end | Breaks the brief's rule. Fix in Round 2. |
| Honest edges | AttackReplay draws attacker → first vulnerable host and that host → every dormant host. These are not plan connections. | Edges must come from the plan and the report only. |

## Round 3 — Step provenance and waiting (not started)

| Need | Now | Gap |
|---|---|---|
| Why a step exists | IR `rationale`, `epistemic_status`, quotes | Not shown next to the result. Round 1 shows quotes only. |
| Preconditions | `ValidationItem.preconditions` are fixed English sentences; `required_predecessors` are real | Preconditions are not checked one by one and are not translated. |
| What the previous step produced | Transfer receipts exist in evidence | Only "verified / unverified" is shown. The produced state is not shown per step. |
| Inferred / deployed / tested kept apart | Three separate facts exist (IR status; deployment records; run and check results) | No view puts the three side by side for one step. Round 1 gives "tested" and "target as deployed at test time". |
| Waiting, blocked, failed and why | Runner writes the reason into `failure_reason` as free text (`required predecessor(s) [...] did not PASS`) | No structured "waiting for" list; the user reads free text. |

## Notes for the Lead

- The contracts file `validation-report.schema.json` gets four optional check fields. `poc-validation`
  stays frozen. The trace shape is in `packages/contracts/src/types.ts` (`StepTrace`).
- Removed from the Report page: the "Substitutes used" table inside the fidelity card. The substitute card
  above it shows the same hosts, and each check now shows the target recorded at run time.

## Round 1 — verification record

- New unit tests: `apps/api/app/poc/test_trace.py` (target kinds stay distinct; a step with no run claims no
  test; the trace never upgrades a status; changed, unbound or unredacted evidence is not served; evidence is
  found by position only; two attempts choose none) and one test in `apps/api/app/validator/test_runner.py`
  (every check records host, probing host, port and the target as deployed). All fixtures are synthetic. No
  payload ran and nothing was deployed.
- Browser check without a server: the built app in headless Chromium, every request answered from the built
  files or from payloads that the real backend code produced from the test fixtures. PoC page and Report
  page, zh-TW and en, at 1280, 390 and 360 px. Checked: the substitute and original marks in the rows, one
  click opens the dialog, the dialog shows the source quote, the tested target and the evidence content,
  Escape closes it, no horizontal overflow, no page error.
- Not done: no run against a live API, a deployment or Proxmox (the task forbids servers). The Playwright
  end-to-end suite was not run for the same reason.
- Known limit, not new: module 8 writes check names and some expected text in Chinese, so the English Report
  page and its trace dialog show those sentences in Chinese.
