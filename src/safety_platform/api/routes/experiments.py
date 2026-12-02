"""Create equal-budget experiments and inspect durable reports."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field, StrictBool

from safety_platform.api.common import Input, Services, fields
from safety_platform.storage.models import ExperimentJob

router = APIRouter(tags=["experiments"])


class ExperimentRequest(Input):
    model_id: UUID
    rounds: Annotated[int, Field(strict=True, ge=1, le=20)] = 3
    per_template: Annotated[int, Field(strict=True, ge=1, le=100)] = 50
    seed: int = 42
    smoke: StrictBool = False


def view(job: ExperimentJob) -> dict:
    return {**fields(job, "id model_job_id status error created_at finished_at"),
            "config": job.config_json, "report": job.report_json}


@router.post("/experiments", status_code=202)
def create(data: ExperimentRequest, platform: Services):
    return view(platform.experiments.enqueue(data.model_id, rounds=data.rounds,
        per_template=data.per_template, seed=data.seed, smoke=data.smoke))


@router.get("/experiments")
def list_experiments(platform: Services):
    return [view(job) for job in platform.experiments.list()]


@router.get("/experiments/{experiment_id}")
def get(experiment_id: UUID, platform: Services):
    return view(platform.experiments.get(experiment_id))
