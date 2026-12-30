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

## Round 2 — Graphs (done)

Library: `reactflow` 11.11.4, which was already a dependency. No graph or layout library was added. The layout
code is this project's own (`lib/layout.ts`, `components/ScenarioGraph.tsx`). ARTEX was a design reference
only; no ARTEX code was read into the repository, copied or ported.

One component, `components/ScenarioGraph.tsx`, now draws the planned range in three places. It always shows
the plan the same way, and each page adds its own state on top, in words and in one shared set of colours.

| Page | What the graph adds to the plan |
|---|---|
| Topology | Deployment state per host, once the runtime has answered |
| Deploy (the placement panel) | Deployment state per host, live |
| Report (replaces the replay card) | The state of the steps the report recorded per host; each line coloured by its own connection or segmentation check |

| Need | Now |
|---|---|
| Automatic layout | Segments stacked, hosts layered left to right along their paths. The graph is fitted again when the detail panel opens. Flow keeps its own layered layout and its "Auto layout" control. |
| Status colours | One vocabulary (`lib/palette.ts`: ok, warn, err, muted) for hosts, lines and Flow step cards. A colour is never shown without its words. |
| Node detail panel | Selecting a host opens a panel: state, VM or container, component, plan status, segments, services, allowed in and out, paths that must be blocked, plus what the page adds (on Report: the host's checks, each with its trace). Flow keeps its inspector. |
| Collapse / expand | Each segment collapses to one box that says how many hosts it holds; lines then end at the box. "Collapse all / Expand all". Flow step cards collapse to number, technique and name. |
| VM vs container | A word on every host card and in the panel, not only an icon. |
| Network segments | Zones with the segment name and "isolated / not isolated". A host on several segments is drawn once, with a thin line to its other segment. |
| Allowed and blocked connections | Both drawn on every scenario graph, including Deploy and Report, which did not draw blocked paths before. |
| Deployment state | On Topology and Deploy, per host, as the runtime reports it. Never guessed from the overall state. |
| Temporal vs dependency | Unchanged rules: solid line for dependency, dashed for order only, and no dependency is drawn from time order. The Flow legend always explains these two and lists other kinds of line only when the canvas has one. |
| An edge is not a chain result | Scenario graph lines are plan connections. On Report a coloured line is one check's result, and the legend says it does not mean the attack chain passed. No graph draws an attack path. |
| Reduced motion, nothing loops | The only motion is the one-time line draw after planning (already off under reduced motion). The replay card and its looping styles are removed. The browser check asserts that no animation runs without end. |
| Redundancy removed | Three hand-made maps became one component. Removed: the replay card and its legend and captions, the placement panel's own zone map, inspector and edge code, the Topology legend sentences that the graph now says in words, 28 unused strings and about 90 lines of styles. Legends list only what the graph contains. |
| Phone | The graph fits the width; the same hosts are listed below it in full-size text and open the same panel. |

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

---

## Round 3 — done (step provenance and waiting)

One read-only module, `apps/api/app/poc/provenance.py`, restates facts that the existing rules already
produced. It adds no rule and changes no verdict. The trace (`GET /api/poc/{id}/trace`, instructor only)
now carries, for each step:

| Field | Content | Source |
|---|---|---|
| `why` | basis in the report, quotes found and missing, `depends_on` (dependency relations with their reason, carried state and whether a quote supports them), `after` (order only) | scenario relations |
| `preconditions` | required earlier steps, hand-overs, deployed target, registered verifier, ownership — each `met` or `unmet` | plan `required_predecessors`, chain hand-overs, run record |
| `received` | what each step it depends on handed over; recorded or not, verified or not | chain `transfers` of the current job |
| `facts` | three separate values: `inferred` (the claim), `deployed`, `tested` | scenario, deployment record, run record |
| `waiting` | `done`, `waiting`, `blocked`, `failed`, `not_runnable`, `not_planned`, with blockers as keys | chain status + the runner's `blocked_by` |

`chain.why` lists which chain rule does not hold: steps not passed, dependencies with no quote, hand-overs
not recorded or not verified, order.

Rules kept:

- A temporal relation appears in `after` only. It is never a precondition and never a blocker (test).
- "Deployed" from the deployment record reads "the record says running (not inspected here)". Only a run's
  ownership check reads "checked at the run".
- A passed step with an unverified hand-over stays passed; the hand-over is listed as what the CHAIN lacks.

Where it shows:

| Page | Change |
|---|---|
| PoC — plan table | new column "Standing": state and what stops the step |
| PoC — chain | "Why the chain did not pass" (one box); each row shows the standing in place of the bare "needs" list |
| PoC — trace dialog | three facts on top; "Why this step exists" (with the quotes, once); "Preconditions and standing" |
| Report — last level | the steps that did not pass, grouped by the recorded reason |
| Deploy | "Conditions for a start", each met or not, above the existing notices |

Removed: the "Needs" row and the separate "Source" section of the dialog (both are now part of the two
new sections), `tr.needs`.

After the Round 3 review (see `docs/artex-round3-fixes.md`): `facts.deployed` has the value
`scenario_record_only` in place of `recorded_running`; `waiting.state` has `not_run`; `chain.why` is the
rule-by-rule record of the chain decision itself; analysis and validation record the stages they reach
(`app/progress.py`) and both pages show them.
