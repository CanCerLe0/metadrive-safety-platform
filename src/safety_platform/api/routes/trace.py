"""Trace requirements and scenarios back to their versioned evidence."""

from collections import defaultdict
from uuid import UUID

from fastapi import APIRouter
from sqlalchemy import select

from safety_platform.api.common import Services, fields, label_view, run_view, scenario_view
from safety_platform.api.routes.requirements import requirement_view
from safety_platform.storage.models import Requirement, RunJob
from safety_platform.storage.repository import EvidenceIntegrityError

router = APIRouter(prefix="/trace", tags=["trace"])


def _links(platform, items, runs: list[dict]) -> list[dict]:
    current_versions = {item.scenario_version_id for item in items if item.status == "current"}
    candidates = defaultdict(list)
    for run in runs:
        if run["scenario_version_id"] in current_versions and run["status"] == "completed" and run["valid"]:
            candidates[run["scenario_version_id"]].append(run)
    for group in candidates.values():
        group.sort(key=lambda run: run["created_at"], reverse=True)

    checked: dict[UUID, bool] = {}
    result = []
    for item in items:
        link = fields(item, "id requirement_version_id scenario_version_id status created_at")
        status = "pending"
        if item.status == "current":
            for run in candidates[item.scenario_version_id]:
                # The run view uses the enqueue timestamp when the run has a job.
                if run["created_at"] < link["created_at"]:
                    break
                run_id = run["run_id"]
                if run_id not in checked:
                    try:
                        platform.runs.read_verified_trajectory(run_id)
                        checked[run_id] = True
                    except EvidenceIntegrityError:
                        checked[run_id] = False
                if checked[run_id]:
                    status = "verified"
                    break
                status = "unavailable"
        result.append({**link, "verification_status": status})
    return result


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
    runs = _runs(platform, trace.runs, trace.labels)
    return {"requirement": current, "links": _links(platform, trace.links, runs),
            "scenes": [scenario_view(scene) for scene in trace.scenes],
            "runs": runs,
            "labels": [label_view(label) for label in trace.labels]}


@router.get("/scenarios/{scenario_id}")
def scenario(scenario_id: UUID, platform: Services):
    trace = platform.scenarios.trace_scenario(scenario_id)
    with platform.db.session() as session:
        heads = {head.id: head for head in session.scalars(select(Requirement).where(
            Requirement.id.in_([version.requirement_id for version in trace.requirements])))}
    runs = _runs(platform, trace.runs)
    return {"scenario": scenario_view(trace.scenario), "links": _links(platform, trace.links, runs),
            "requirements": [requirement_view(heads[version.requirement_id], version)
                             for version in trace.requirements],
            "runs": runs}
