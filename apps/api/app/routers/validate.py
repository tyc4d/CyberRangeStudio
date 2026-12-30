"""Module 8: harmless local service, network, dependency, and behavior checks."""
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response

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


VALIDATION_STAGES = ["precondition", "environment", "probes", "rollup"]
_PROGRESS_ID = r"^[A-Za-z0-9_-]{8,64}$"


def _progress_key(scenario_id: str, progress_id: str) -> str:
    """The record key of one run. An id that cannot be recorded is refused, never dropped."""
    key = f"validation:{scenario_id}:{progress_id}"
    if not progress.valid_key(key):
        raise HTTPException(status_code=422, detail="progress_id cannot be recorded for this scenario id")
    return key


@router.get("/{scenario_id}/progress/{progress_id}")
def validation_progress(scenario_id: str, progress_id: str = Path(pattern=_PROGRESS_ID)):
    """The stages ONE validation run reached: the run started with this ``progress_id``. Fixed words only.

    There is no "latest run of the scenario" read: two runs can overlap, and a page must see its own.
    """
    return progress.read(_progress_key(_validate(scenario_id), progress_id))


@router.post("/{scenario_id}/run")
def run_validation(scenario_id: str, progress_id: str | None = Query(default=None, pattern=_PROGRESS_ID)):
    scenario_id = _validate(scenario_id)
    if store.get(scenario_id) is None:
        raise HTTPException(status_code=404, detail="找不到情境")
    with progress.track(_progress_key(scenario_id, progress_id) if progress_id else None, VALIDATION_STAGES):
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
