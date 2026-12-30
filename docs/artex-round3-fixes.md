# ARTEX Round 3 — fixes after review

Review: `docs/artex-round3-review.md` (on 78e0143 + cd393f0). Every item, with its test.

## P1

| # | Finding | Fix | Test |
|---|---|---|---|
| 1 | Two hand-overs between the same two steps (a credential and a token) collapsed into one, so an unverified one read as verified | `provenance.received` matches a hand-over by step from, step to AND carried state, and each record answers one relation. The chain reasons list each unverified hand-over with its state. Nothing inherits a verdict. | `test_two_states_between_the_same_two_steps_keep_their_own_verdicts` |
| 2 | `chain.why` left out the "all steps joined" rule and called `order_ok=false` a wrong run order | `validate_chain(..., explain=)` fills the outcome of each of its own rules in the same call that makes the verdict (`_explain`): no steps, duplicate ids, steps not passed, no dependency, dependency to an unknown step, no quote, loop, steps no dependency joins, predecessor the plan requires but the scenario does not declare, run times out of order, no state named, hand-over unverified. `order` is stated only from the recorded times of two existing runs. `chain.why.complete` says the reasons account for the verdict; the page shows a fallback line if they ever do not, so a failed chain never shows no reason. The verdict code is unchanged. | `test_a_step_that_no_dependency_joins_is_named`, `test_no_dependency_is_not_reported_as_a_wrong_order`, `test_order_is_stated_only_from_the_recorded_run_times`, `test_the_reasons_always_account_for_the_verdict`; all existing chain tests pass unchanged |
| 3 | The accepted socket limit said "state and codes only", but a stage event carried stderr text | Socket frames are built by `events.wire` (fixed fields, fixed words / identifiers / numbers / booleans / time; `has_detail` in place of the text). The single gate checks every frame with `events.is_wire_frame` and refuses the rest; a refused frame ends the socket. The text is read over HTTP: `GET /api/deploy/{id}/stage-details`. The Deploy page reads it only when a failed stage says it has one. | four tests in `apps/api/app/deploy/test_events.py` (named in `docs/artex-round2-fixes.md`) |

## P2

| # | Finding | Fix | Test |
|---|---|---|---|
| 4 | "Deployed" was taken from a scenario-level record for any host of today's plan | One source per value. `verified_at_run`: only the ownership check of a run that is this job's selected run. A scenario record alone gives `scenario_record_only` ("on record for the scenario; no record confirms this host") and the target precondition is `unknown` (shown as "?"), not met. | `test_a_host_added_to_the_plan_after_the_deployment_is_not_called_deployed`, `test_a_waiting_step_names_the_step_it_waits_for` |
| 5 | A step of an ended batch read "Waiting" | `waiting()` gets the job state. `waiting` only while the batch is pending or running; an ended batch gives `not_run` with `batch_ended` and the state (done, cancelled, error); no batch gives `not_run`. | `test_a_step_of_an_ended_batch_is_not_waiting` |
| 6 | Deploy list ticked "approved" from plan metadata while the backend refused | The row uses the same gate as the Start button: the backend refusal first; "met" only when the backend has answered and does not refuse; "being checked" before it answers. | browser case `deploy-stale` (plan says approved, backend says `scenario_changed`) × zh-TW/en × 1440/390 |
| 7 | No waiting display for analysis and validation | `app/progress.py` records the stage a request is in at the points where the code reaches it (never from a timer or an expected order): analysis `parse → analyze | extract → synthesis → review → context → build → check → store`, validation `precondition → environment → behavior → paths → rollup`. A failure records the stage and a fixed code. Read with `GET /api/ingest/analyze/progress/{id}` and `GET /api/validate/{id}/progress` (instructor only). Import and Report show the stages while the request runs and, after a failure, the stage it stopped at and why; a stage not reached reads "Not reached". | `apps/api/app/test_progress.py` (5 tests); browser cases `analysis-stopped`, `validation-stopped` |

A defect found by the browser case and fixed: the request id used `crypto.randomUUID`, which does not exist on a plain-http page.

## P3 — redundancy

| # | Change |
|---|---|
| 1 | A `not_executable` step with a specific reason shows the state only; the generic sentence is gone. |
| 2 | Trace dialog: the standing line leaves out every blocker the precondition list states; with no run the "This run" section is not drawn ("Tested: not run" says it). |
| 3 | Chain rows leave out hand-over blockers; the hand-over table states them. |
| 4 | Report reason groups show the reason and the count; the step names are in the table only. |
| 5 | Deploy: the list is the overview; the notices keep their title (reason) and button (next step), their restating body lines are removed. |

## Limits that remain

- The stage record of analysis and validation is kept in the server process (newest 200). After a restart
  a page shows no stages for an old request; it never shows invented ones.
- The stages inside one model call are not visible; a stage is as fine as the code's own steps.

Also: the chain header shows "Order correct" only when the flag is true. A false flag has several causes, so it is not drawn as a wrong order; the reasons box names the rule.
