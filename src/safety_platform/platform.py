"""Shared paths and repositories for the HTTP process and the local worker."""

import fcntl
import os
import shutil
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from safety_platform.config import VAR_DIR
from safety_platform.domain.registry import DEFAULT_REGISTRY, ScenarioRegistry
from safety_platform.jobs.repository import JobRepository
from safety_platform.ml.registry import ModelRepository
from safety_platform.ml.experiment_repository import ExperimentRepository
from safety_platform.storage.db import Database
from safety_platform.storage.repository import RequirementRepository, RunRepository, ScenarioRepository


@dataclass
class Platform:
    var_dir: Path
    db: Database
    requirements: RequirementRepository
    scenarios: ScenarioRepository
    runs: RunRepository
    jobs: JobRepository
    models: ModelRepository
    experiments: ExperimentRepository

    @classmethod
    def open(cls, var_dir: Path | None = None, *, registry: ScenarioRegistry = DEFAULT_REGISTRY):
        if var_dir is None:
            var_dir = Path(os.environ.get("SAFETY_PLATFORM_VAR", VAR_DIR)).resolve()
            database_path = Path(os.environ.get("SAFETY_PLATFORM_DB", var_dir / "safety_platform.sqlite3"))
        else:
            var_dir = Path(var_dir).resolve()
            database_path = var_dir / "safety_platform.sqlite3"
        db = Database(database_path)
        runs = RunRepository(db)
        scenarios = ScenarioRepository(db, registry=registry)
        models = ModelRepository(db, var_dir, runs)
        return cls(var_dir, db, RequirementRepository(db), scenarios, runs, JobRepository(db), models,
                   ExperimentRepository(db, var_dir, models, scenarios, runs))

    def initialize(self) -> None:
        # The API and worker can start together on an empty database.
        with self.db.path.with_name(f"{self.db.path.name}.migration.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.db.create_schema()

    @contextmanager
    def new_bundle_directory(self, scenario_id: UUID):
        directory = self.var_dir / "scenarios" / str(scenario_id) / uuid4().hex
        try:
            yield directory
        except Exception:
            if directory.is_dir():
                shutil.rmtree(directory)
            raise

    def frame_path(self, run_id: UUID) -> Path:
        return self.var_dir / "run-frames" / str(run_id) / "latest.jpg"

    @property
    def snapshot_root(self) -> Path:
        return self.var_dir / "snapshots"
