"""Trusted local model artifact serialization with content digest checks."""

from __future__ import annotations

import hashlib
from pathlib import Path
from uuid import UUID

import joblib
from sqlalchemy import select

from safety_platform.domain.spec import ScenarioSpec
from safety_platform.ml.dataset import RecordedRun, build_training_rows, group_split
from safety_platform.ml.model import TrainConfig, train_risk_model
from safety_platform.ml.model import ModelArtifact
from safety_platform.storage.db import Database
from safety_platform.storage.models import ModelTrainingJob, ScenarioVersion, SimulationRun, now
from safety_platform.storage.repository import RunRepository, _verify_archived_bundle


def save_artifact(model: ModelArtifact, path: Path) -> tuple[Path, str]:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    joblib.dump(model, temporary, compress=3)
    temporary.replace(path)
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def load_artifact(path: Path, expected_sha256: str) -> ModelArtifact:
    path = Path(path)
    if path.is_symlink():
        raise ValueError("model artifact path is unsafe")
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256:
        raise ValueError("model artifact hash mismatch")
    model = joblib.load(path)
    if not isinstance(model, ModelArtifact):
        raise ValueError("model artifact has an unexpected type")
    return model


class ModelRepository:
    """Durable FIFO training queue; only the local worker deserializes models."""

    def __init__(self, db: Database, var_dir: Path, runs: RunRepository):
        self.db, self.var_dir, self.runs = db, Path(var_dir), runs

    def enqueue(self, frozen_scenario_ids: set[UUID], config: TrainConfig, *,
                training_run_ids: set[UUID]) -> ModelTrainingJob:
        if not frozen_scenario_ids:
            raise ValueError("at least one frozen scenario ID is required")
        if not training_run_ids:
            raise ValueError("at least one training run ID is required")
        with self.db.write_session() as session:
            pairs = list(session.execute(select(SimulationRun.id, ScenarioVersion.scenario_id)
                                         .join(ScenarioVersion)
                                         .where(SimulationRun.status == "completed",
                                                SimulationRun.valid.is_(True),
                                                SimulationRun.trajectory_sha256.is_not(None))
                                         .order_by(SimulationRun.created_at, SimulationRun.id)))
            observed = {scenario_id for _, scenario_id in pairs}
            if not frozen_scenario_ids <= observed:
                raise ValueError("frozen scenario IDs must have valid completed runs")
            observed_run_ids = {run_id for run_id, _ in pairs}
            if not training_run_ids <= observed_run_ids:
                raise ValueError("training run IDs must reference valid completed runs")
            if any(run_id in training_run_ids and scenario_id in frozen_scenario_ids
                   for run_id, scenario_id in pairs):
                raise ValueError("training run IDs cannot belong to frozen scenarios")
            selected_pairs = [(run_id, scenario_id) for run_id, scenario_id in pairs
                              if run_id in training_run_ids or scenario_id in frozen_scenario_ids]
            job = ModelTrainingJob(
                status="queued", run_ids_json=[str(run_id) for run_id, _ in selected_pairs],
                training_run_ids_json=sorted(str(run_id) for run_id in training_run_ids),
                frozen_scenario_ids_json=sorted(str(item) for item in frozen_scenario_ids),
                config_json={"seed": config.seed,
                             "max_iter_candidates": list(config.max_iter_candidates),
                             "min_samples_leaf": config.min_samples_leaf},
            )
            session.add(job)
            session.commit()
            return job

    def get(self, model_id: UUID) -> ModelTrainingJob:
        with self.db.session() as session:
            job = session.get(ModelTrainingJob, model_id)
            if job is None:
                raise KeyError(model_id)
            return job

    def claim(self) -> ModelTrainingJob | None:
        with self.db.write_session() as session:
            job = session.scalar(select(ModelTrainingJob).where(ModelTrainingJob.status == "queued")
                                 .order_by(ModelTrainingJob.created_at, ModelTrainingJob.id).limit(1))
            if job is None:
                return None
            job.status = "running"
            session.commit()
            return job

    def recover(self) -> None:
        with self.db.write_session() as session:
            jobs = list(session.scalars(select(ModelTrainingJob).where(ModelTrainingJob.status == "running")))
            for job in jobs:
                job.status, job.error, job.finished_at = "failed", "worker_interrupted", now()
            session.commit()

    def _recorded_runs(self, job: ModelTrainingJob) -> list[RecordedRun]:
        return self.recorded_runs([UUID(item) for item in job.run_ids_json])

    def recorded_runs(self, identifiers: list[UUID]) -> list[RecordedRun]:
        with self.db.session() as session:
            pairs = list(session.execute(select(SimulationRun, ScenarioVersion)
                                         .join(ScenarioVersion)
                                         .where(SimulationRun.id.in_(identifiers))))
        indexed = {run.id: (run, scene) for run, scene in pairs}
        records = []
        for run_id in identifiers:
            run, scene = indexed[run_id]
            self.runs.read_verified_trajectory(run_id)
            _verify_archived_bundle(scene)
            spec = ScenarioSpec.model_validate_json(scene.spec_json)
            if run.seed != spec.seed:
                raise ValueError("run seed differs from archived scenario")
            records.append(RecordedRun(
                run_id=run.id, scenario_id=scene.scenario_id, scenario_version_id=scene.id,
                spec=spec, status=run.status, valid=run.valid, min_ttc=run.min_ttc,
                collision=run.collision, source=run.source, public_clip_id=run.public_clip_id,
                policy_version=run.policy_version, metadrive_sha=run.metadrive_sha,
                metadrive_version=run.metadrive_version,
                metrics_version=run.metrics_version, manifest_sha256=scene.manifest_sha256,
                trajectory_sha256=run.trajectory_sha256,
                trajectory_path=run.trajectory_path,
            ))
        return records

    def train(self, job: ModelTrainingJob) -> ModelTrainingJob:
        if not job.training_run_ids_json or not set(job.training_run_ids_json) <= set(job.run_ids_json):
            raise ValueError("training cohort is missing or inconsistent")
        rows = build_training_rows(self._recorded_runs(job))
        split = group_split(rows, set(job.frozen_scenario_ids_json), job.config_json["seed"])
        config = TrainConfig(seed=job.config_json["seed"],
                             max_iter_candidates=tuple(job.config_json["max_iter_candidates"]),
                             min_samples_leaf=job.config_json["min_samples_leaf"])
        artifact = train_risk_model(split, config)
        path, digest = save_artifact(artifact, self.var_dir / "models" / f"{job.id}.joblib")
        with self.db.write_session() as session:
            current = session.get(ModelTrainingJob, job.id)
            current.status, current.finished_at = "completed", now()
            current.metrics_json = artifact.metrics
            current.covered_patterns_json = list(artifact.covered_patterns)
            current.model_version = artifact.version
            current.coverage_rule_version = artifact.coverage_rule_version
            current.training_digest = artifact.training_digest
            current.artifact_path, current.artifact_sha256 = str(path), digest
            session.commit()
            return current

    def fail(self, model_id: UUID, error: str) -> None:
        with self.db.write_session() as session:
            job = session.get(ModelTrainingJob, model_id)
            if job is not None and job.status == "running":
                job.status, job.error, job.finished_at = "failed", error, now()
                session.commit()
