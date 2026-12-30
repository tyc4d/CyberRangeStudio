"""Module 8: harmless local service, network, dependency, and behavior checks."""
from fastapi import APIRouter, Depends, HTTPException, Response

from app import progress, store
from app.auth import STAFF_ONLY
from app.iac.generator import PlanError, validate_id
from app.deploy import manager
from app.validator import runner

# Instructor only and never cached: these answers carry source quotes, output or evidence.
router = APIRouter(prefix="/api/validate", tags=["validate"], dependencies=STAFF_ONLY)


def _validate(scenario_id: str) -> str:
    try:
        return validate_id(scenario_id)
    except PlanError as exc:
        raise HTTPException(status_code=422, detail=exc.errors)


VALIDATION_STAGES = ["precondition", "environment", "behavior", "paths", "rollup"]


@router.get("/{scenario_id}/progress")
def validation_progress(scenario_id: str):
    """The stages the current or last validation run of this scenario reached. Fixed words only."""
    return progress.read(f"validation:{_validate(scenario_id)}")


@router.post("/{scenario_id}/run")
def run_validation(scenario_id: str):
    scenario_id = _validate(scenario_id)
    if store.get(scenario_id) is None:
        raise HTTPException(status_code=404, detail="找不到情境")
    with progress.track(f"validation:{scenario_id}", VALIDATION_STAGES):
        progress.stage("precondition")
        # `compose ps` reports `not_created` when no successful deployment exists;
        # check this before the validator can mislabel it as an environment failure.
        live = manager.do_status(scenario_id)
        if live.get("state") != "running":
            progress.fail("not_deployed")
            raise HTTPException(status_code=400, detail="尚未部署，請先部署")
        try:
            return runner.run(scenario_id)
        except KeyError:
            progress.fail("scenario_missing")
            raise HTTPException(status_code=404, detail="scenario not found")
        except PlanError as exc:
            progress.fail("plan_not_deployable")
            raise HTTPException(status_code=409, detail={"errors": exc.errors, "report": exc.report})


@router.get("/{scenario_id}/report")
def latest_report(scenario_id: str):
    scenario_id = _validate(scenario_id)
    report = runner.get_latest_report(scenario_id)
    if report is None:
        raise HTTPException(status_code=404, detail="no validation report exists for this scenario")
    return report
