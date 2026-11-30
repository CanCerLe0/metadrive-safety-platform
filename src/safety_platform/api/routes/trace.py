"""Trace requirements and scenarios back to their versioned evidence."""

from uuid import UUID

from fastapi import APIRouter
from sqlalchemy import select

from safety_platform.api.common import Services, fields, label_view, run_view, scenario_view
from safety_platform.api.routes.requirements import requirement_view
from safety_platform.storage.models import Requirement, RunJob

router = APIRouter(prefix="/trace", tags=["trace"])


def _links(items) -> list[dict]:
    return [fields(item, "id requirement_version_id scenario_version_id status created_at") for item in items]


def _runs(platform, runs, labels=()) -> list[dict]:
    labels_by_run = {label.run_id: label for label in labels}
    with platform.db.session() as session:
        jobs = {job.id: job for job in session.scalars(select(RunJob).where(
            RunJob.id.in_([run.id for run in runs])))}
    return [run_view(jobs.get(run.id), run, labels_by_run.get(run.id)) for run in runs]


@router.get("/requirements/{requirement_id}")
def requirement(requirement_id: UUID, platform: Services):
    trace = platform.scenarios.trace_requirement(requirement_id)
    with platform.db.session() as session:
        head = session.get(Requirement, requirement_id)
        current = requirement_view(head, trace.requirement)
    return {"requirement": current, "links": _links(trace.links),
            "scenes": [scenario_view(scene) for scene in trace.scenes],
            "runs": _runs(platform, trace.runs, trace.labels),
            "labels": [label_view(label) for label in trace.labels]}


@router.get("/scenarios/{scenario_id}")
def scenario(scenario_id: UUID, platform: Services):
    trace = platform.scenarios.trace_scenario(scenario_id)
    with platform.db.session() as session:
        heads = {head.id: head for head in session.scalars(select(Requirement).where(
            Requirement.id.in_([version.requirement_id for version in trace.requirements])))}
    return {"scenario": scenario_view(trace.scenario), "links": _links(trace.links),
            "requirements": [requirement_view(heads[version.requirement_id], version)
                             for version in trace.requirements],
            "runs": _runs(platform, trace.runs)}
