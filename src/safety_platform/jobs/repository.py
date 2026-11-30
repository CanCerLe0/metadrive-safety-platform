"""Transactional run queue. Final evidence is written by RunRepository."""

from typing import Literal
from uuid import UUID

from sqlalchemy import select

from safety_platform.storage.db import Database
from safety_platform.storage.models import RunJob, ScenarioVersion, SimulationRun, now

TERMINAL_STATUSES = frozenset({"completed", "failed", "stopped"})


class VisualRunBusy(ValueError):
    pass


class JobRepository:
    def __init__(self, db: Database):
        self.db = db

    def enqueue(self, scenario_version_id: UUID, visualize: bool) -> RunJob:
        with self.db.write_session() as session:
            if session.get(ScenarioVersion, scenario_version_id) is None:
                raise KeyError(scenario_version_id)
            if visualize and session.scalar(select(RunJob.id).where(
                RunJob.visualize.is_(True), RunJob.status.in_(("queued", "running"))
            ).limit(1)) is not None:
                raise VisualRunBusy("a visual run is already queued or running")
            job = RunJob(scenario_version_id=scenario_version_id, visualize=visualize)
            session.add(job)
            session.commit()
            return job

    def get(self, run_id: UUID) -> RunJob | None:
        with self.db.session() as session:
            return session.get(RunJob, run_id)

    def claim(self) -> RunJob | None:
        with self.db.write_session() as session:
            job = session.scalar(select(RunJob).where(RunJob.status == "queued")
                                 .order_by(RunJob.created_at, RunJob.id).limit(1))
            if job is None:
                return None
            job.status = "running"
            session.commit()
            return job

    def stop(self, run_id: UUID) -> RunJob | None:
        with self.db.write_session() as session:
            job = session.get(RunJob, run_id)
            if job is None or job.status in TERMINAL_STATUSES:
                return job
            job.stop_requested = True
            if job.status == "queued":
                job.status = "stopped"
                job.finished_at = now()
            session.commit()
            return job

    def update_progress(self, run_id: UUID, sim_time_s: float) -> None:
        with self.db.write_session() as session:
            job = session.get(RunJob, run_id)
            if job is not None and job.status == "running":
                job.sim_time_s = sim_time_s
                session.commit()

    def finish_without_evidence(self, run_id: UUID, status: Literal["failed", "stopped"],
                                reason: str | None = None) -> None:
        with self.db.write_session() as session:
            job = session.get(RunJob, run_id)
            if job is not None and job.status == "running":
                job.status = status
                job.error = reason
                job.finished_at = now()
                session.commit()

    def recover(self) -> list[UUID]:
        """Only call while holding the worker process lock."""
        with self.db.write_session() as session:
            jobs = list(session.scalars(select(RunJob).where(RunJob.status == "running")))
            for job in jobs:
                job.status = "failed"
                job.error = "worker_interrupted"
                job.finished_at = now()
            session.commit()
            return [job.id for job in jobs]

    def unarchived_terminal_output_ids(self) -> list[UUID]:
        """Find terminal jobs whose partial output has no saved run evidence."""
        with self.db.session() as session:
            statement = (
                select(RunJob.id)
                .outerjoin(SimulationRun, SimulationRun.id == RunJob.id)
                .where(RunJob.status.in_(("failed", "stopped")), SimulationRun.id.is_(None))
            )
            return list(session.scalars(statement))
