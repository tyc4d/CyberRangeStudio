# Dependency and topology planner

Offline fixtures: `fixtures/offline_scenario.json` exercises exact catalogue mapping, substitutes, and unmet dependencies. `fixtures/demo_roles.json` models an exposed web application and an internal database with a confirmed dependency; role-only hosts receive explicitly labelled substitutes.

Run the structural checks from the repository root:

```sh
source /home/tyc4d/cr-project/.venv/bin/activate
PYTHONPATH=apps/api python -m pytest apps/api/app/planner/test_offline.py -q
```

`pytest apps/api/app/planner/test_offline.py -q` passed all 7 checks. The API smoke test used an isolated `CR_DATA_DIR` on port `8082`; catalogue, dependency generation, topology generation/readback, scenario PUT/versioning, and action/relation CRUD returned the expected results.

## Composition pass

`build_environment_plan` returns only what the source states. `attach_environment_plan(ir, mode="training")` then runs `compose_environment_plan`, which adds the internal infrastructure that a deployable application target implies: a required backing database, a database with synthetic personal data when the source affirms that personal data is involved, and an account store when the source describes accounts or a login on the application.

- Every composed host, service, connection and objective has `epistemic_status: "composed"` and a `rationale`. The scenario's own hosts, services and actions are never changed.
- Modes `training` (default) and `kali-lab` compose. Mode `analysis` returns the source-only plan.
- Composed hosts join only the internal network: no host port and no egress. IaC generation refuses a composed or seeded host on an exposed network.
- A plan names a dataset from `synthetic_data.py` by id. It never carries SQL.
- Nothing is composed when no application target can be deployed.

## Evidence guard

Software that only prose names becomes a service when a verified quote names it, and the wording does not describe the attacker's own infrastructure or a file name. If the source already records another product on the host, the wording must also name the host. Mentions that fail are listed in `unattached_mentions` with the reason. A scenario with no evidence pool (written by hand) skips only the quote check.

The composition pass also needs evidence: the application and the personal-data or login wording must trace to verified quotes or to the user. `implied_by` on each composed host records them.
