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

Round 1 adds (state after the review fixes in `docs/artex-round1-fixes.md`):

- `app/traceability.py`: one place that says what a plan host deploys (`original`, `substitute`,
  `not_deployed`, `unknown`) and what a step is aimed at (plan host, service, source quotes). A host or
  service is named only when the plan gives one clear answer.
- Module 8: each check records `kind`, `host_ref`, `source_host_ref`, `port`, `service` and the `target` as
  deployed when the check ran. The report records each step as it stood (`steps`). Additive fields; old
  reports stay valid and show "not recorded". `full_chain` is PASS only when module 9's chain validation
  passes.
- PoC runner: each hashed run log records the step's target, service and quotes at run time, and which gate
  stopped a blocked step.
- Module 9: `GET /api/poc/{id}/trace` and `GET /api/poc/{id}/trace/evidence`. Instructor only, read-only,
  not cached. The trace shows the current plan and the run's own record apart. Evidence is served for the
  run id and file hash the caller names, by action and position, never by a path. The frozen
  `poc-validation` shapes are not changed.
- Web: one trace dialog, opened with one click from the PoC plan row, the PoC result, the chain row and each
  Report check.

Not changed in Round 1: module 9 verdict and chain rules, guards, the Topology, Flow and Placement canvases.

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
| Nothing loops | Fixed in Round 1: AttackReplay plays once | Keep this rule in the new canvases. |
| Honest edges | Fixed in Round 1: AttackReplay draws the plan's connections only | Blocked paths and tested paths still need their own look. |

## Round 3 — Step provenance and waiting (not started)

| Need | Now | Gap |
|---|---|---|
| Why a step exists | IR `rationale`, `epistemic_status`, quotes | Not shown next to the result. Round 1 shows quotes only. |
| Preconditions | `ValidationItem.preconditions` are fixed English sentences; `required_predecessors` are real | Preconditions are not checked one by one and are not translated. |
| What the previous step produced | Transfer receipts exist in evidence | Only "verified / unverified" is shown. The produced state is not shown per step. |
| Inferred / deployed / tested kept apart | Three separate facts exist (IR status; deployment records; run and check results) | No view puts the three side by side for one step. Round 1 gives "tested" and "target as deployed at test time". |
| Waiting, blocked, failed and why | Runner writes the reason into `failure_reason` as free text (`required predecessor(s) [...] did not PASS`) | No structured "waiting for" list; the user reads free text. |

## Notes for the Lead

- `validation-report.schema.json` gets optional fields only. `poc-validation` stays frozen. Trace types are in
  `packages/contracts/src/types.ts`.
- What changed after the Codex review, the tests, and the verification record: `docs/artex-round1-fixes.md`.
