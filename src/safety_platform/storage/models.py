"""Versioned evidence records and repository input objects."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text, Uuid, UniqueConstraint, event, inspect
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> UUID:
    return uuid4()


class Base(DeclarativeBase):
    pass


@dataclass(frozen=True)
class RequirementCreate:
    code: str
    title: str
    description: str = ""
    category: str = "general"
    priority: str = "medium"
    source: str = ""


@dataclass(frozen=True)
class RequirementUpdate:
    title: str | None = None
    description: str | None = None
    category: str | None = None
    priority: str | None = None
    source: str | None = None


@dataclass(frozen=True)
class SafetyLabelInput:
    value: str
    operator: str
    reason: str


@dataclass(frozen=True)
class TraceResult:
    requirement: RequirementVersion
    links: list[RequirementScenarioLink]
    scenes: list[ScenarioVersion]
    runs: list[SimulationRun]
    labels: list[SafetyLabel]


@dataclass(frozen=True)
class ScenarioTraceResult:
    scenario: ScenarioVersion
    links: list[RequirementScenarioLink]
    requirements: list[RequirementVersion]
    runs: list[SimulationRun]


class Requirement(Base):
    __tablename__ = "requirements"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    code: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RequirementVersion(Base):
    __tablename__ = "requirement_versions"
    __table_args__ = (UniqueConstraint("requirement_id", "version"),)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    requirement_id: Mapped[UUID] = mapped_column(ForeignKey("requirements.id"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(100), default="general")
    priority: Mapped[str] = mapped_column(String(100), default="medium")
    source: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ScenarioTemplate(Base):
    __tablename__ = "scenario_templates"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    template_id: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    current_version: Mapped[str] = mapped_column(String(100), nullable=False)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)


class Scenario(Base):
    __tablename__ = "scenarios"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    current_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    template_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ScenarioVersion(Base):
    __tablename__ = "scenario_versions"
    __table_args__ = (UniqueConstraint("scenario_id", "version"),)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    scenario_id: Mapped[UUID] = mapped_column(ForeignKey("scenarios.id"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    template_id: Mapped[str] = mapped_column(String(100), nullable=False)
    template_version: Mapped[str] = mapped_column(String(100), nullable=False)
    spec_json: Mapped[str] = mapped_column(Text, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    bundle_path: Mapped[str] = mapped_column(Text, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RequirementScenarioLink(Base):
    __tablename__ = "requirement_scenario_links"
    __table_args__ = (UniqueConstraint("requirement_version_id", "scenario_version_id"),)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    requirement_version_id: Mapped[UUID] = mapped_column(ForeignKey("requirement_versions.id"), nullable=False, index=True)
    scenario_version_id: Mapped[UUID] = mapped_column(ForeignKey("scenario_versions.id"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), default="current", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SimulationRun(Base):
    __tablename__ = "simulation_runs"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    scenario_version_id: Mapped[UUID] = mapped_column(ForeignKey("scenario_versions.id"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    trajectory_path: Mapped[str] = mapped_column(Text, nullable=False)
    trajectory_sha256: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(30), default="generated", nullable=False)
    public_clip_id: Mapped[str | None] = mapped_column(String(200))
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    policy_version: Mapped[str] = mapped_column(String(100), nullable=False)
    metrics_version: Mapped[str] = mapped_column(String(100), nullable=False)
    metadrive_version: Mapped[str] = mapped_column(String(100), nullable=False)
    metadrive_sha: Mapped[str] = mapped_column(String(100), nullable=False)
    collision: Mapped[bool] = mapped_column(Boolean, nullable=False)
    out_of_road: Mapped[bool] = mapped_column(Boolean, nullable=False)
    completed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    min_ttc: Mapped[float] = mapped_column(Float, nullable=False)
    valid: Mapped[bool] = mapped_column(Boolean, nullable=False)
    validity_reason: Mapped[str | None] = mapped_column(Text)
    event_occurred: Mapped[bool] = mapped_column(Boolean, nullable=False)
    termination_reason: Mapped[str] = mapped_column(String(100), nullable=False)
    steps: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ModelTrainingJob(Base):
    __tablename__ = "model_training_jobs"
    __table_args__ = (Index("ix_model_training_jobs_status_created_at", "status", "created_at"),)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)
    run_ids_json: Mapped[list] = mapped_column(JSON, nullable=False)
    training_run_ids_json: Mapped[list] = mapped_column(JSON, nullable=False)
    frozen_scenario_ids_json: Mapped[list] = mapped_column(JSON, nullable=False)
    config_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    metrics_json: Mapped[dict | None] = mapped_column(JSON)
    covered_patterns_json: Mapped[list | None] = mapped_column(JSON)
    artifact_path: Mapped[str | None] = mapped_column(Text)
    artifact_sha256: Mapped[str | None] = mapped_column(String(64))
    model_version: Mapped[str | None] = mapped_column(String(36))
    coverage_rule_version: Mapped[str | None] = mapped_column(String(100))
    training_digest: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExperimentJob(Base):
    __tablename__ = "experiment_jobs"
    __table_args__ = (Index("ix_experiment_jobs_status_created_at", "status", "created_at"),)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    model_job_id: Mapped[UUID] = mapped_column(ForeignKey("model_training_jobs.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="queued", nullable=False)
    config_json: Mapped[dict] = mapped_column(JSON, nullable=False)
    report_json: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RunJob(Base):
    __tablename__ = "run_jobs"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'stopped')",
                        name="run_job_status"),
        Index("ix_run_jobs_status_created_at", "status", "created_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    scenario_version_id: Mapped[UUID] = mapped_column(ForeignKey("scenario_versions.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    visualize: Mapped[bool] = mapped_column(Boolean, default=False)
    stop_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    sim_time_s: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class Metric(Base):
    __tablename__ = "metrics"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("simulation_runs.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    algorithm_version: Mapped[str] = mapped_column(String(100), nullable=False)


class SafetyLabel(Base):
    __tablename__ = "safety_labels"
    __table_args__ = (UniqueConstraint("run_id", "revision"),)
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("simulation_runs.id"), nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    auto_value: Mapped[str] = mapped_column(String(20), nullable=False)
    auto_threshold_s: Mapped[float] = mapped_column(Float, nullable=False)
    auto_algorithm_version: Mapped[str] = mapped_column(String(100), nullable=False)
    value: Mapped[str] = mapped_column(String(20), nullable=False)
    manual_operator: Mapped[str | None] = mapped_column(String(100))
    manual_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AuditRecord(Base):
    __tablename__ = "audit_records"
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=new_id)
    entity_type: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    operator: Mapped[str | None] = mapped_column(String(100))
    detail_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


def _immutable(_mapper, _connection, target):
    raise InvalidRequestError(f"{type(target).__name__} is immutable")


for _model in (RequirementVersion, ScenarioVersion, Metric, SafetyLabel):
    event.listen(_model, "before_update", _immutable)
    event.listen(_model, "before_delete", _immutable)


@event.listens_for(SimulationRun, "before_update")
def _completed_run_immutable(_mapper, _connection, target):
    history = inspect(target).attrs.status.history
    old_status = history.deleted[0] if history.deleted else target.status
    if old_status in {"completed", "failed", "stopped"}:
        raise InvalidRequestError("finished SimulationRun is immutable")


@event.listens_for(SimulationRun, "before_delete")
def _finished_run_cannot_delete(_mapper, _connection, target):
    if target.status in {"completed", "failed", "stopped"}:
        raise InvalidRequestError("finished SimulationRun is immutable")

