"""Durable experiment queue and trusted real-simulator adapter."""

from __future__ import annotations

import logging
import shutil
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select

from safety_platform.domain.spec import ScenarioSpec
from safety_platform.ml.dataset import _near_duplicate, _parameter_region, build_training_rows
from safety_platform.ml.experiment import (ExperimentConfig, ExperimentOutcome,
                                           _frozen_conflict, prepare_acquisition_model,
                                           run_experiment, validate_frozen_isolation)
from safety_platform.ml.model import predict_risk
from safety_platform.ml.registry import ModelRepository, load_artifact, save_artifact
from safety_platform.sim.builder import build_native
from safety_platform.sim.bundle import BundleIntegrityError
from safety_platform.sim.policy import PolicyConfig
from safety_platform.sim.runner import run_bundle
from safety_platform.storage.db import Database
from safety_platform.storage.models import (ExperimentJob, ModelTrainingJob,
                                            ScenarioVersion, SimulationRun, now)
from safety_platform.storage.repository import EvidenceIntegrityError, RunRepository, ScenarioRepository

logger = logging.getLogger(__name__)
BUILTIN_TEMPLATES = ("cut_in", "front_brake", "lane_change")


class ExperimentRepository:
    def __init__(self, db: Database, var_dir: Path, models: ModelRepository,
                 scenarios: ScenarioRepository, runs: RunRepository):
        self.db, self.var_dir, self.models = db, Path(var_dir), models
        self.scenarios, self.runs = scenarios, runs

    def enqueue(self, model_id: UUID, *, rounds: int = 3, per_template: int = 50,
                seed: int = 42, smoke: bool = False) -> ExperimentJob:
        if rounds < 1 or per_template < 1 or rounds > 20 or per_template > 100:
            raise ValueError("experiment rounds or per-template budget is outside limits")
        with self.db.write_session() as session:
            model = session.get(ModelTrainingJob, model_id)
            if model is None:
                raise KeyError(model_id)
            if model.status != "completed" or not model.artifact_sha256 or not model.artifact_path:
                raise ValueError("experiment requires a completed model")
            training_ids = set(model.training_run_ids_json)
            training_records = list(session.execute(select(
                SimulationRun.id, SimulationRun.status, SimulationRun.valid,
                SimulationRun.trajectory_sha256, ScenarioVersion.template_id,
            ).join(ScenarioVersion).where(
                SimulationRun.id.in_([UUID(value) for value in training_ids]))))
            if len(training_records) != len(training_ids) or any(
                    status != "completed" or not valid or not digest
                    for _, status, valid, digest, _ in training_records):
                raise ValueError("model initial cohort is no longer valid archived evidence")
            training_counts = Counter(template for _, _, _, _, template in training_records)
            templates = tuple(name for name in BUILTIN_TEMPLATES if training_counts[name] >= 4)
            if not templates:
                raise ValueError("model does not cover a built-in scenario template")
            if not smoke:
                if (rounds != 3 or per_template != 50 or len(model.training_run_ids_json) != 300
                        or len(model.run_ids_json) - len(model.training_run_ids_json) != 200
                        or len(set(model.frozen_scenario_ids_json)) != 200
                        or templates != BUILTIN_TEMPLATES):
                    raise ValueError("full protocol requires 300 initial runs, 200 frozen runs, three templates and 3 × 50 rounds")
                run_ids = {UUID(value) for value in model.run_ids_json}
                records = list(session.execute(select(
                    SimulationRun.id, SimulationRun.status, SimulationRun.valid,
                    SimulationRun.trajectory_sha256, ScenarioVersion.template_id,
                    ScenarioVersion.scenario_id,
                ).join(ScenarioVersion).where(SimulationRun.id.in_(run_ids))))
                if len(records) != 500 or any(
                    status != "completed" or not valid or not digest
                    for _, status, valid, digest, _, _ in records
                ):
                    raise ValueError("full protocol requires 500 archived valid completed runs")
                if training_counts != {name: 100 for name in BUILTIN_TEMPLATES}:
                    raise ValueError("full protocol requires 100 initial valid runs per template")
                frozen_records = [(template, str(scenario_id))
                                  for run_id, _, _, _, template, scenario_id in records
                                  if str(run_id) not in training_ids]
                if (len(frozen_records) != 200 or
                        {scenario_id for _, scenario_id in frozen_records}
                        != set(model.frozen_scenario_ids_json) or
                        {template for template, _ in frozen_records} != set(BUILTIN_TEMPLATES)):
                    raise ValueError("full protocol requires 200 distinct frozen scenarios across all templates")
            job = ExperimentJob(model_job_id=model_id, config_json={
                "rounds": rounds, "per_template": per_template, "seed": seed,
                "smoke": smoke, "templates": list(templates),
                "initial_run_ids": list(model.training_run_ids_json),
                "frozen_scenario_ids": list(model.frozen_scenario_ids_json),
                "model_version": model.model_version,
                "score_weights": [0.5, 0.3, 0.2],
            })
            session.add(job)
            session.commit()
            return job

    def get(self, job_id: UUID) -> ExperimentJob:
        with self.db.session() as session:
            job = session.get(ExperimentJob, job_id)
            if job is None:
                raise KeyError(job_id)
            return job

    def list(self) -> list[ExperimentJob]:
        with self.db.session() as session:
            return list(session.scalars(select(ExperimentJob).order_by(
                ExperimentJob.created_at.desc(), ExperimentJob.id.desc()).limit(100)))

    def claim(self) -> ExperimentJob | None:
        with self.db.write_session() as session:
            job = session.scalar(select(ExperimentJob).where(ExperimentJob.status == "queued")
                                 .order_by(ExperimentJob.created_at, ExperimentJob.id).limit(1))
            if job is not None:
                job.status = "running"
                session.commit()
            return job

    def recover(self) -> None:
        with self.db.write_session() as session:
            for job in session.scalars(select(ExperimentJob).where(ExperimentJob.status == "running")):
                job.status, job.error, job.finished_at = "failed", "worker_interrupted", now()
            session.commit()

    def fail(self, job_id: UUID, error: str) -> None:
        with self.db.write_session() as session:
            job = session.get(ExperimentJob, job_id)
            if job is not None and job.status == "running":
                job.status, job.error, job.finished_at = "failed", error, now()
                session.commit()

    def _candidate_pools(self, job: ExperimentJob, model, blocked: tuple[ScenarioSpec, ...],
                         frozen_rows, holdout_specs: tuple[ScenarioSpec, ...]):
        count = job.config_json["rounds"] * job.config_json["per_template"] * 3
        pools = {"guided": [], "random": []}
        seen = {spec.fingerprint() for spec in blocked}
        for index, name in enumerate(job.config_json["templates"]):
            source = self.scenarios.registry.get(name)
            if name not in BUILTIN_TEMPLATES:
                raise ValueError("experiment only accepts built-in templates")
            for arm_index, arm in enumerate(("guided", "random")):
                chosen = []
                attempt = 0
                while len(chosen) < count and attempt < 10:
                    batch = source.sample(count * 2, job.config_json["seed"] + index * 100000
                                          + arm_index * 10000 + attempt * 1000)
                    for spec in batch:
                        fingerprint = spec.fingerprint()
                        if (fingerprint in seen or _frozen_conflict(spec, frozen_rows)
                                or any(_near_duplicate(spec, item) or
                                       _parameter_region(spec) == _parameter_region(item)
                                       for item in holdout_specs)):
                            continue
                        if predict_risk(model, spec).status != "ready":
                            continue
                        seen.add(fingerprint)
                        chosen.append(spec)
                        if len(chosen) == count:
                            break
                    attempt += 1
                if len(chosen) < count:
                    raise ValueError(f"candidate pool exhausted for {name}")
                pools[arm].extend(chosen)
        return tuple(pools["guided"]), tuple(pools["random"])

    def _simulate(self, spec: ScenarioSpec, arm: str, round_number: int) -> ExperimentOutcome:
        scenario_id, attempt_id = uuid4(), uuid4()
        output_dir = self.var_dir / "runs" / str(attempt_id)
        try:
            with self._new_bundle(scenario_id, spec) as version:
                with self.scenarios.verified_bundle_snapshot(
                        version.id, scratch_root=self.var_dir / "snapshots") as snapshot:
                    outcome = run_bundle(snapshot.directory, PolicyConfig(), spec.seed,
                        registry=self.scenarios.registry, output_dir=output_dir,
                        scratch_root=self.var_dir / "snapshots")
        except (EvidenceIntegrityError, BundleIntegrityError):
            if output_dir.is_dir():
                shutil.rmtree(output_dir)
            raise
        except Exception:
            logger.exception("Experiment simulation failed for %s round %s", arm, round_number)
            if output_dir.is_dir():
                shutil.rmtree(output_dir)
            return ExperimentOutcome(None, False, None, False, None)
        try:
            run = self.runs.save(outcome, version.id)
            rows = build_training_rows(self.models.recorded_runs([run.id])) if run.valid else []
        except Exception:
            if output_dir.is_dir():
                shutil.rmtree(output_dir)
            raise
        return ExperimentOutcome(str(run.id), bool(run.valid), run.min_ttc,
                                 bool(run.collision), rows[0] if rows else None)

    def _new_bundle(self, scenario_id: UUID, spec: ScenarioSpec):
        from contextlib import contextmanager

        @contextmanager
        def create():
            directory = self.var_dir / "scenarios" / str(scenario_id) / uuid4().hex
            try:
                bundle = build_native(spec, directory, registry=self.scenarios.registry)
                yield self.scenarios.create_version(scenario_id, spec, bundle)
            except Exception:
                if directory.is_dir():
                    shutil.rmtree(directory)
                raise
        return create()

    def execute(self, job: ExperimentJob) -> ExperimentJob:
        model_job = self.models.get(job.model_job_id)
        if model_job.status != "completed" or model_job.model_version != job.config_json["model_version"]:
            raise ValueError("pinned model version is unavailable")
        source_model = load_artifact(Path(model_job.artifact_path), model_job.artifact_sha256)
        records = self.models.recorded_runs([UUID(item) for item in model_job.run_ids_json])
        rows = build_training_rows(records)
        initial_ids = set(job.config_json["initial_run_ids"])
        frozen_ids = set(job.config_json["frozen_scenario_ids"])
        initial = tuple(row for row in rows if str(row.run_id) in initial_ids)
        frozen = tuple(row for row in rows if str(row.scenario_id) in frozen_ids)
        if len(initial) != len(initial_ids) or {str(row.scenario_id) for row in frozen} != frozen_ids:
            raise ValueError("pinned initial or frozen evidence is incomplete")
        if any(_near_duplicate(left.spec, right.spec) for left in initial for right in frozen):
            raise ValueError("initial and frozen cohorts contain near-duplicate scenarios")
        validate_frozen_isolation(initial, frozen, job.config_json["seed"])
        model, holdout_ids = prepare_acquisition_model(
            initial, source_model.config, tuple(job.config_json["templates"]))
        holdout_specs = tuple(
            row.spec for row in initial if str(row.scenario_id) in holdout_ids)
        guided_pool, random_pool = self._candidate_pools(
            job, model, tuple(row.spec for row in (*initial, *frozen)), frozen, holdout_specs)

        def archive_model(arm: str, round_number: int, artifact) -> dict[str, str]:
            path, sha256 = save_artifact(artifact, self.var_dir / "experiments" / str(job.id)
                                          / f"{arm}-{round_number}.joblib")
            return {"arm": arm, "round": str(round_number), "version": artifact.version,
                    "path": str(path.relative_to(self.var_dir)), "sha256": sha256}

        initial_artifact = archive_model("shared", 0, model)
        report = run_experiment(ExperimentConfig(model, initial, frozen, guided_pool, random_pool,
            job.config_json["rounds"], job.config_json["per_template"], job.config_json["seed"],
            self._simulate, model.config, archive_model, holdout_ids, initial_artifact,
            smoke=bool(job.config_json["smoke"])))
        with self.db.write_session() as session:
            current = session.get(ExperimentJob, job.id)
            current.report_json = asdict(report)
            current.status, current.finished_at = "completed", now()
            session.commit()
            return current
