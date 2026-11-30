"""Shared HTTP dependencies and public evidence response fields."""

import json
from dataclasses import dataclass
from datetime import timezone
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Query, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict

from safety_platform.platform import Platform
from safety_platform.storage.models import RunJob, SafetyLabel, ScenarioVersion, SimulationRun


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class APIError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


def get_platform(request: Request) -> Platform:
    return request.app.state.platform


Services = Annotated[Platform, Depends(get_platform)]


@dataclass
class Pagination:
    offset: Annotated[int, Query(ge=0)] = 0
    limit: Annotated[int, Query(ge=1, le=100)] = 50

    def result(self, items: list) -> dict:
        return {"items": items, "offset": self.offset, "limit": self.limit}


Page = Annotated[Pagination, Depends()]


def fields(row, names: str) -> dict:
    data = {}
    for name in names.split():
        value = getattr(row, name)
        if name.endswith("_at") and value is not None:
            value = value.replace(tzinfo=timezone.utc)
        data[name] = value
    return data


def scenario_view(row: ScenarioVersion) -> dict:
    return {**fields(row, "id scenario_id version template_id template_version fingerprint created_at"),
            "spec": json.loads(row.spec_json)}


RUN_EVIDENCE_FIELDS = (
    "seed policy_version metrics_version metadrive_version metadrive_sha collision out_of_road "
    "completed min_ttc valid validity_reason event_occurred termination_reason steps trajectory_sha256"
)


def run_view(job: RunJob | None, evidence: SimulationRun | None, label: SafetyLabel | None = None) -> dict:
    row = job if job is not None else evidence
    if row is None:
        raise KeyError("run")
    data = fields(row, "id scenario_version_id status created_at")
    return {
        **data,
        "run_id": row.id,
        "visualize": job.visualize if job is not None else False,
        "stop_requested": job.stop_requested if job is not None else False,
        "sim_time_s": job.sim_time_s if job is not None else evidence.steps / 10,
        "finished_at": fields(job, "finished_at")["finished_at"] if job is not None else None,
        "error": job.error if job is not None else None,
        **(fields(evidence, RUN_EVIDENCE_FIELDS) if evidence is not None
           else dict.fromkeys(RUN_EVIDENCE_FIELDS.split())),
        "label": label_view(label) if label is not None else None,
    }


def label_view(label: SafetyLabel) -> dict:
    return fields(label, "id run_id revision auto_value auto_threshold_s auto_algorithm_version "
                         "value manual_operator manual_reason created_at")


def run_detail(platform: Platform, run_id: UUID) -> dict:
    with platform.db.session() as session:
        job = session.get(RunJob, run_id)
        evidence = session.get(SimulationRun, run_id)
        # A worker may commit between the two reads.
        if evidence is not None and job is not None and job.status != evidence.status:
            session.refresh(job)
        row = job if job is not None else evidence
        if row is None:
            raise KeyError(run_id)
        scene = session.get(ScenarioVersion, row.scenario_version_id)
    label = platform.runs.get_label(run_id) if evidence is not None else None
    return {**run_view(job, evidence, label), "scenario_id": scene.scenario_id, "scenario_version": scene.version}


def error_response(code: str, message: str, details=None) -> dict:
    error = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return jsonable_encoder({"error": error})
