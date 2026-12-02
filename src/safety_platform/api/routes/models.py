"""Queue model training and inspect immutable completed model versions."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field

from safety_platform.api.common import Input, Services
from safety_platform.ml.model import TrainConfig
from safety_platform.storage.models import ModelTrainingJob


router = APIRouter(tags=["models"])


class TrainRequest(Input):
    frozen_scenario_ids: Annotated[list[UUID], Field(min_length=1)]
    training_run_ids: Annotated[list[UUID], Field(min_length=1)]
    seed: int = 42
    max_iter_candidates: Annotated[list[int], Field(min_length=1)] = [20, 50, 100]
    min_samples_leaf: Annotated[int, Field(ge=1)] = 2


def model_view(job: ModelTrainingJob) -> dict:
    return {
        "id": job.id, "status": job.status,
        "run_count": len(job.run_ids_json),
        "training_run_ids": job.training_run_ids_json,
        "frozen_scenario_ids": job.frozen_scenario_ids_json,
        "config": job.config_json, "metrics": job.metrics_json,
        "covered_patterns": job.covered_patterns_json,
        "model_version": job.model_version,
        "coverage_rule_version": job.coverage_rule_version,
        "training_digest": job.training_digest,
        "artifact_sha256": job.artifact_sha256,
        "error": job.error, "created_at": job.created_at,
        "finished_at": job.finished_at,
    }


@router.post("/models/train", status_code=202)
def train(data: TrainRequest, platform: Services):
    config = TrainConfig(seed=data.seed, max_iter_candidates=tuple(data.max_iter_candidates),
                         min_samples_leaf=data.min_samples_leaf)
    if any(value <= 0 for value in config.max_iter_candidates):
        raise ValueError("max_iter_candidates must contain positive values")
    return model_view(platform.models.enqueue(
        set(data.frozen_scenario_ids), config, training_run_ids=set(data.training_run_ids),
    ))


@router.get("/models/{model_id}")
def get(model_id: UUID, platform: Services):
    return model_view(platform.models.get(model_id))
