"""Transactional versioning, search and evidence traversal."""

from __future__ import annotations

import hashlib
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from safety_platform.domain.registry import DEFAULT_REGISTRY, ScenarioRegistry
from safety_platform.domain.spec import ScenarioSpec
from safety_platform.sim.bundle import MANIFEST_FILE, NativeBundle, snapshot_bundle, verify_bundle
from safety_platform.sim.runner import RunOutcome
from safety_platform.storage.db import Database
from safety_platform.storage.models import (
    AuditRecord, Metric, Requirement, RequirementCreate, RequirementScenarioLink, RunJob,
    RequirementUpdate, RequirementVersion, SafetyLabel, SafetyLabelInput, Scenario,
    ScenarioTemplate, ScenarioTraceResult, ScenarioVersion, SimulationRun, TraceResult, now,
)


class EvidenceIntegrityError(ValueError):
    """An archived scene or trajectory differs from its stored digest."""


class RunStopRequested(RuntimeError):
    """A stop was recorded after the runner finished but before evidence committed."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _verify_archived_bundle(scene: ScenarioVersion) -> Path:
    directory = Path(scene.bundle_path)
    try:
        actual = _sha256_file(directory / MANIFEST_FILE)
    except OSError as exc:
        raise EvidenceIntegrityError("archived manifest is missing") from exc
    if actual != scene.manifest_sha256:
        raise EvidenceIntegrityError("archived manifest has changed")
    manifest = verify_bundle(directory)
    if manifest.scene_id != scene.fingerprint:
        raise EvidenceIntegrityError("archived bundle belongs to another scene")
    return directory


class RequirementRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, data: RequirementCreate) -> RequirementVersion:
        if not data.code.strip() or not data.title.strip():
            raise ValueError("requirement code and title are required")
        with self.db.write_session() as session:
            requirement = Requirement(code=data.code.strip(), current_version=1)
            session.add(requirement)
            session.flush()
            version = RequirementVersion(requirement_id=requirement.id, version=1,
                                         title=data.title, description=data.description,
                                         category=data.category, priority=data.priority, source=data.source)
            session.add(version)
            session.flush()
            session.add(AuditRecord(entity_type="requirement", entity_id=requirement.id, action="create"))
            session.commit()
            return version

    def revise(self, requirement_id: UUID, data: RequirementUpdate) -> RequirementVersion:
        with self.db.write_session() as session:
            requirement = session.get(Requirement, requirement_id)
            if requirement is None or requirement.archived:
                raise KeyError(requirement_id)
            current = session.scalar(select(RequirementVersion).where(
                RequirementVersion.requirement_id == requirement_id,
                RequirementVersion.version == requirement.current_version))
            values = {name: getattr(data, name) if getattr(data, name) is not None else getattr(current, name)
                      for name in ("title", "description", "category", "priority", "source")}
            if not values["title"].strip():
                raise ValueError("requirement title is required")
            requirement.current_version += 1
            version = RequirementVersion(requirement_id=requirement_id,
                                         version=requirement.current_version, **values)
            session.add(version)
            session.flush()
            for link in session.scalars(select(RequirementScenarioLink).join(
                    RequirementVersion, RequirementScenarioLink.requirement_version_id == RequirementVersion.id
            ).where(RequirementVersion.requirement_id == requirement_id,
                    RequirementScenarioLink.status == "current")):
                link.status = "stale"
            session.add(AuditRecord(entity_type="requirement", entity_id=requirement_id,
                                    action="revise", detail_json={"version": version.version}))
            session.commit()
            return version

    def archive(self, requirement_id: UUID) -> None:
        with self.db.write_session() as session:
            requirement = session.get(Requirement, requirement_id)
            if requirement is None:
                raise KeyError(requirement_id)
            requirement.archived = True
            for link in session.scalars(select(RequirementScenarioLink).join(
                    RequirementVersion, RequirementScenarioLink.requirement_version_id == RequirementVersion.id
            ).where(RequirementVersion.requirement_id == requirement_id,
                    RequirementScenarioLink.status == "current")):
                link.status = "stale"
            session.add(AuditRecord(entity_type="requirement", entity_id=requirement_id, action="archive"))
            session.commit()

    def get_version(self, version_id: UUID) -> RequirementVersion:
        with self.db.session() as session:
            result = session.get(RequirementVersion, version_id)
            if result is None:
                raise KeyError(version_id)
            return result

    def search(self, *, category: str | None = None, priority: str | None = None,
               archived: bool = False, text: str | None = None,
               offset: int = 0, limit: int | None = None) -> list[RequirementVersion]:
        with self.db.session() as session:
            statement = select(RequirementVersion).join(Requirement).where(
                RequirementVersion.version == Requirement.current_version,
                Requirement.archived == archived)
            if category is not None:
                statement = statement.where(RequirementVersion.category == category)
            if priority is not None:
                statement = statement.where(RequirementVersion.priority == priority)
            if text is not None:
                statement = statement.where(RequirementVersion.title.contains(text, autoescape=True)
                                            | Requirement.code.contains(text, autoescape=True))
            return list(session.scalars(statement.order_by(Requirement.code).offset(offset).limit(limit)))


class ScenarioRepository:
    def __init__(self, db: Database, *, registry: ScenarioRegistry = DEFAULT_REGISTRY):
        self.db = db
        self.registry = registry

    def create_version(self, scenario_id: UUID, spec: ScenarioSpec, bundle: NativeBundle) -> ScenarioVersion:
        manifest = verify_bundle(bundle.directory)
        if bundle.scene_id != manifest.scene_id or manifest.scene_id != spec.fingerprint():
            raise ValueError("bundle does not match scenario specification")
        self.registry.get(spec.template_id, spec.template_version)
        latest_type = self.registry.get(spec.template_id)
        manifest_hash = _sha256_file(Path(bundle.directory) / MANIFEST_FILE)
        with self.db.write_session() as session:
            scenario = session.get(Scenario, scenario_id)
            if scenario is None:
                scenario = Scenario(id=scenario_id, current_version=0, template_id=spec.template_id)
                session.add(scenario)
            elif scenario.template_id != spec.template_id:
                raise ValueError("scenario template type cannot change")
            template = session.scalar(select(ScenarioTemplate).where(ScenarioTemplate.template_id == spec.template_id))
            metadata = {"json_schema": latest_type.json_schema, "form_fields": latest_type.form_fields}
            if template is None:
                session.add(ScenarioTemplate(template_id=spec.template_id,
                                             current_version=latest_type.template_version,
                                             metadata_json=metadata))
            else:
                template.current_version = latest_type.template_version
                template.metadata_json = metadata
            scenario.current_version += 1
            version = ScenarioVersion(scenario_id=scenario_id, version=scenario.current_version,
                                      template_id=spec.template_id, template_version=spec.template_version,
                                      spec_json=spec.model_dump_json(), fingerprint=spec.fingerprint(),
                                      bundle_path=str(bundle.directory), manifest_sha256=manifest_hash)
            session.add(version)
            session.flush()
            for link in session.scalars(select(RequirementScenarioLink).join(
                    ScenarioVersion, RequirementScenarioLink.scenario_version_id == ScenarioVersion.id
            ).where(ScenarioVersion.scenario_id == scenario_id,
                    RequirementScenarioLink.status == "current")):
                link.status = "stale"
            session.add(AuditRecord(entity_type="scenario", entity_id=scenario_id,
                                    action="create_version", detail_json={"version": version.version}))
            session.commit()
            return version

    @contextmanager
    def verified_bundle_snapshot(self, scenario_version_id: UUID, *, scratch_root: Path | None = None):
        """Yield a private, verified copy of an archived scene for run or export."""
        with self.db.session() as session:
            scene = session.get(ScenarioVersion, scenario_version_id)
            if scene is None:
                raise KeyError(scenario_version_id)
        with snapshot_bundle(Path(scene.bundle_path), scratch_root=scratch_root) as snapshot:
            if snapshot.manifest_sha256 != scene.manifest_sha256:
                raise EvidenceIntegrityError("archived manifest has changed")
            if snapshot.manifest.scene_id != scene.fingerprint:
                raise EvidenceIntegrityError("archived bundle belongs to another scene")
            yield snapshot

    def link(self, requirement_version_id: UUID, scenario_version_id: UUID) -> RequirementScenarioLink:
        with self.db.write_session() as session:
            requirement = session.get(RequirementVersion, requirement_version_id)
            scene = session.get(ScenarioVersion, scenario_version_id)
            if requirement is None or scene is None:
                raise KeyError("requirement or scenario version not found")
            req_head = session.get(Requirement, requirement.requirement_id)
            scene_head = session.get(Scenario, scene.scenario_id)
            if (req_head.archived or requirement.version != req_head.current_version
                    or scene.version != scene_head.current_version):
                raise ValueError("only current versions can be linked")
            existing = session.scalar(select(RequirementScenarioLink).where(
                RequirementScenarioLink.requirement_version_id == requirement_version_id,
                RequirementScenarioLink.scenario_version_id == scenario_version_id))
            if existing is not None:
                return existing
            link = RequirementScenarioLink(requirement_version_id=requirement_version_id,
                                           scenario_version_id=scenario_version_id, status="current")
            session.add(link)
            session.commit()
            return link

    def get_link(self, link_id: UUID) -> RequirementScenarioLink:
        with self.db.session() as session:
            result = session.get(RequirementScenarioLink, link_id)
            if result is None:
                raise KeyError(link_id)
            return result

    def trace_requirement(self, requirement_id: UUID) -> TraceResult:
        with self.db.session() as session:
            head = session.get(Requirement, requirement_id)
            if head is None:
                raise KeyError(requirement_id)
            requirement = session.scalar(select(RequirementVersion).where(
                RequirementVersion.requirement_id == requirement_id,
                RequirementVersion.version == head.current_version))
            links = list(session.scalars(select(RequirementScenarioLink).join(
                RequirementVersion, RequirementScenarioLink.requirement_version_id == RequirementVersion.id
            ).where(RequirementVersion.requirement_id == requirement_id).order_by(RequirementScenarioLink.created_at)))
            scenes = [session.get(ScenarioVersion, link.scenario_version_id) for link in links]
            ids = [scene.id for scene in scenes]
            runs = list(session.scalars(select(SimulationRun).where(
                SimulationRun.scenario_version_id.in_(ids)).order_by(SimulationRun.created_at))) if ids else []
            labels = _latest_labels(session, [run.id for run in runs])
            return TraceResult(requirement, links, scenes, runs, labels)

    def trace_scenario(self, scenario_id: UUID) -> ScenarioTraceResult:
        with self.db.session() as session:
            head = session.get(Scenario, scenario_id)
            if head is None:
                raise KeyError(scenario_id)
            scene = session.scalar(select(ScenarioVersion).where(
                ScenarioVersion.scenario_id == scenario_id,
                ScenarioVersion.version == head.current_version))
            links = list(session.scalars(select(RequirementScenarioLink).join(
                ScenarioVersion, RequirementScenarioLink.scenario_version_id == ScenarioVersion.id
            ).where(ScenarioVersion.scenario_id == scenario_id).order_by(RequirementScenarioLink.created_at)))
            requirements = [session.get(RequirementVersion, link.requirement_version_id) for link in links]
            versions = list(session.scalars(select(ScenarioVersion.id).where(ScenarioVersion.scenario_id == scenario_id)))
            runs = list(session.scalars(select(SimulationRun).where(SimulationRun.scenario_version_id.in_(versions))))
            return ScenarioTraceResult(scene, links, requirements, runs)

    def search(self, *, template_id: str | None = None, requirement_id: UUID | None = None,
               offset: int = 0, limit: int | None = None) -> list[ScenarioVersion]:
        with self.db.session() as session:
            statement = select(ScenarioVersion).join(Scenario).where(ScenarioVersion.version == Scenario.current_version)
            if template_id is not None:
                statement = statement.where(ScenarioVersion.template_id == template_id)
            if requirement_id is not None:
                statement = statement.join(RequirementScenarioLink,
                    RequirementScenarioLink.scenario_version_id == ScenarioVersion.id).join(
                    RequirementVersion, RequirementScenarioLink.requirement_version_id == RequirementVersion.id
                ).where(RequirementVersion.requirement_id == requirement_id)
            return list(session.scalars(statement.distinct().order_by(
                ScenarioVersion.created_at, ScenarioVersion.id).offset(offset).limit(limit)))


def _latest_labels(session, run_ids: list[UUID]) -> list[SafetyLabel]:
    if not run_ids:
        return []
    all_labels = list(session.scalars(select(SafetyLabel).where(SafetyLabel.run_id.in_(run_ids)).order_by(
        SafetyLabel.run_id, SafetyLabel.revision)))
    latest = {label.run_id: label for label in all_labels}
    return [latest[run_id] for run_id in run_ids if run_id in latest]


class RunRepository:
    AUTO_THRESHOLD_S = 1.5
    AUTO_ALGORITHM_VERSION = "ttc-collision-1"

    def __init__(self, db: Database):
        self.db = db

    def save(self, outcome: RunOutcome, scenario_version_id: UUID, *,
             job_id: UUID | None = None) -> SimulationRun:
        with self.db.write_session() as session:
            job = None if job_id is None else session.get(RunJob, job_id)
            if job_id is not None and (
                job is None or job.status != "running" or job.scenario_version_id != scenario_version_id
            ):
                raise ValueError("run does not match an active job")
            if job is not None and job.stop_requested and outcome.status == "completed":
                raise RunStopRequested
            scene = session.get(ScenarioVersion, scenario_version_id)
            if scene is None:
                raise KeyError(scenario_version_id)
            if outcome.scene_id != scene.fingerprint:
                raise ValueError("run scene does not match scenario version")
            if outcome.bundle_manifest_sha256 != scene.manifest_sha256:
                raise EvidenceIntegrityError("run bundle manifest differs from archived version")
            _verify_archived_bundle(scene)
            try:
                actual_trajectory_hash = _sha256_file(Path(outcome.trajectory_path))
            except OSError as exc:
                raise EvidenceIntegrityError("trajectory file is missing") from exc
            if outcome.trajectory_sha256 != actual_trajectory_hash:
                raise EvidenceIntegrityError("trajectory differs from runner output")
            run = SimulationRun(scenario_version_id=scenario_version_id, status=outcome.status,
                trajectory_path=str(outcome.trajectory_path), trajectory_sha256=outcome.trajectory_sha256,
                source=outcome.source, public_clip_id=outcome.public_clip_id,
                seed=outcome.seed,
                policy_version=outcome.policy_version, metrics_version=outcome.metrics_version,
                metadrive_version=outcome.metadrive_version, metadrive_sha=outcome.metadrive_sha,
                collision=outcome.collision, out_of_road=outcome.out_of_road,
                completed=outcome.completed, min_ttc=outcome.min_ttc, valid=outcome.valid,
                validity_reason=outcome.validity_reason, event_occurred=outcome.event_occurred,
                termination_reason=outcome.termination_reason, steps=outcome.steps)
            if job is not None:
                run.id = job.id
                job.status = outcome.status
                job.sim_time_s = outcome.steps / 10
                job.finished_at = now()
            session.add(run)
            session.flush()
            for name, value in (("min_ttc", outcome.min_ttc), ("collision", float(outcome.collision)),
                                ("out_of_road", float(outcome.out_of_road)), ("completed", float(outcome.completed))):
                session.add(Metric(run_id=run.id, name=name, value=value,
                                   algorithm_version=outcome.metrics_version))
            auto = ("unknown" if not outcome.valid else
                    "unsafe" if outcome.collision or outcome.min_ttc < self.AUTO_THRESHOLD_S else "safe")
            session.add(SafetyLabel(run_id=run.id, revision=1, auto_value=auto,
                auto_threshold_s=self.AUTO_THRESHOLD_S, auto_algorithm_version=self.AUTO_ALGORITHM_VERSION,
                value=auto))
            session.add(AuditRecord(entity_type="run", entity_id=run.id, action="save"))
            session.commit()
            return run

    def get(self, run_id: UUID) -> SimulationRun:
        with self.db.session() as session:
            result = session.get(SimulationRun, run_id)
            if result is None:
                raise KeyError(run_id)
            return result

    def read_verified_trajectory(self, run_id: UUID) -> bytes:
        """Return exactly the trajectory bytes whose digest was archived."""
        run = self.get(run_id)
        path = Path(run.trajectory_path)
        if run.trajectory_sha256 is None or path.is_symlink():
            raise EvidenceIntegrityError("trajectory digest is unavailable or path is unsafe")
        try:
            contents = path.read_bytes()
        except OSError as exc:
            raise EvidenceIntegrityError("trajectory file is missing") from exc
        if hashlib.sha256(contents).hexdigest() != run.trajectory_sha256:
            raise EvidenceIntegrityError("trajectory has changed")
        return contents

    def get_label(self, run_id: UUID) -> SafetyLabel:
        with self.db.session() as session:
            result = session.scalar(select(SafetyLabel).where(SafetyLabel.run_id == run_id).order_by(
                SafetyLabel.revision.desc()).limit(1))
            if result is None:
                raise KeyError(run_id)
            return result

    def label_history(self, run_id: UUID) -> list[SafetyLabel]:
        with self.db.session() as session:
            return list(session.scalars(select(SafetyLabel).where(SafetyLabel.run_id == run_id).order_by(SafetyLabel.revision)))

    def set_safety_label(self, run_id: UUID, label: SafetyLabelInput) -> SafetyLabel:
        if label.value not in {"safe", "unsafe"} or not label.operator.strip() or not label.reason.strip():
            raise ValueError("manual label needs safe/unsafe value, operator and reason")
        with self.db.write_session() as session:
            previous = session.scalar(select(SafetyLabel).where(SafetyLabel.run_id == run_id).order_by(
                SafetyLabel.revision.desc()).limit(1))
            if previous is None:
                raise KeyError(run_id)
            new = SafetyLabel(run_id=run_id, revision=previous.revision + 1,
                auto_value=previous.auto_value, auto_threshold_s=previous.auto_threshold_s,
                auto_algorithm_version=previous.auto_algorithm_version, value=label.value,
                manual_operator=label.operator.strip(), manual_reason=label.reason.strip())
            session.add(new)
            session.add(AuditRecord(entity_type="safety_label", entity_id=run_id,
                                    action="manual_decision", operator=label.operator,
                                    detail_json={"value": label.value, "reason": label.reason}))
            session.commit()
            return new

    def search(self, *, requirement_id: UUID | None = None, scenario_id: UUID | None = None,
               label: str | None = None, min_ttc: float | None = None,
               max_ttc: float | None = None, collision: bool | None = None,
               out_of_road: bool | None = None) -> list[SimulationRun]:
        with self.db.session() as session:
            statement = select(SimulationRun)
            if scenario_id is not None or requirement_id is not None:
                statement = statement.join(ScenarioVersion)
            if scenario_id is not None:
                statement = statement.where(ScenarioVersion.scenario_id == scenario_id)
            if requirement_id is not None:
                statement = statement.join(RequirementScenarioLink,
                    RequirementScenarioLink.scenario_version_id == ScenarioVersion.id).join(
                    RequirementVersion, RequirementScenarioLink.requirement_version_id == RequirementVersion.id
                ).where(RequirementVersion.requirement_id == requirement_id)
            if min_ttc is not None:
                statement = statement.where(SimulationRun.min_ttc >= min_ttc)
            if max_ttc is not None:
                statement = statement.where(SimulationRun.min_ttc <= max_ttc)
            if collision is not None:
                statement = statement.where(SimulationRun.collision == collision)
            if out_of_road is not None:
                statement = statement.where(SimulationRun.out_of_road == out_of_road)
            rows = list(session.scalars(statement.distinct().order_by(SimulationRun.created_at)))
            if label is not None:
                selected = {item.run_id for item in _latest_labels(session, [row.id for row in rows]) if item.value == label}
                rows = [row for row in rows if row.id in selected]
            return rows
