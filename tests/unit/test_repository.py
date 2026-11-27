"""Version and evidence contracts at the SQLite boundary."""

from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import InvalidRequestError

from safety_platform.domain.spec import ScenarioSpec
from safety_platform.sim.bundle import NativeBundle
from safety_platform.sim.runner import RunOutcome
from safety_platform.storage.db import Database
from safety_platform.storage.models import RequirementCreate, RequirementUpdate, SafetyLabelInput
from safety_platform.storage.repository import RequirementRepository, RunRepository, ScenarioRepository
from tests.factories import spec_data


@pytest.fixture
def repos(tmp_path):
    db = Database(tmp_path / "evidence.sqlite3")
    db.create_schema()
    return db, RequirementRepository(db), ScenarioRepository(db), RunRepository(db)


def bundle_at(path: Path, spec: ScenarioSpec) -> NativeBundle:
    path.mkdir()
    (path / "manifest.json").write_text('{"files": {}}')
    names = ("sd_scene.pkl", "dataset_summary.pkl", "dataset_mapping.pkl", "manifest.json", "scenario_spec.json")
    return NativeBundle(path, spec.fingerprint(), *(path / name for name in names))


def outcome_at(path: Path, *, ttc: float = 0.8) -> RunOutcome:
    path.write_text('{"steps": []}')
    return RunOutcome("completed", path, False, False, True, ttc, True, None, True,
                      "horizon", 100, 0, 0.0, 42, "rule-1", "ttc-1", "0.4.3", "abc")


def test_revision_preserves_old_evidence_and_marks_link_stale(repos, tmp_path):
    db, requirements, scenarios, runs = repos
    old_version = requirements.create(RequirementCreate(code="R-001", title="Avoid cut-in", category="safety",
                                                          priority="high", source="task book"))
    spec = ScenarioSpec.model_validate(spec_data())
    scenario_id = uuid4()
    old_scene_version = scenarios.create_version(scenario_id, spec, bundle_at(tmp_path / "b1", spec))
    link = scenarios.link(old_version.id, old_scene_version.id)
    old_run = runs.save(outcome_at(tmp_path / "track.json"), old_scene_version.id)
    new_version = requirements.revise(old_version.requirement_id, RequirementUpdate(title="Avoid dangerous cut-in"))
    assert old_version.id != new_version.id
    assert old_version.version == 1 and new_version.version == 2
    assert requirements.get_version(old_version.id).title == "Avoid cut-in"
    assert old_run.scenario_version_id == old_scene_version.id
    assert scenarios.get_link(link.id).status == "stale"
    changed = ScenarioSpec.model_validate(spec_data(actor_specs__0__longitudinal_gap_m=30.0))
    newer_scene = scenarios.create_version(scenario_id, changed, bundle_at(tmp_path / "b2", changed))
    assert newer_scene.id != old_scene_version.id and newer_scene.version == 2
    assert runs.get(old_run.id).scenario_version_id == old_scene_version.id
    trace = scenarios.trace_requirement(old_version.requirement_id)
    assert trace.links[0].status == "stale"
    assert trace.runs[0].id == old_run.id
    assert trace.runs[0].min_ttc == 0.8


def test_manual_label_keeps_auto_label_and_reason(repos, tmp_path):
    _, _, scenarios, runs = repos
    spec = ScenarioSpec.model_validate(spec_data())
    scene = scenarios.create_version(uuid4(), spec, bundle_at(tmp_path / "b", spec))
    run = runs.save(outcome_at(tmp_path / "track.json"), scene.id)
    original_auto_value = runs.get_label(run.id).auto_value
    assert original_auto_value == "unsafe"
    label = runs.set_safety_label(run.id, SafetyLabelInput(value="safe", operator="reviewer", reason="Reviewed trajectory"))
    assert label.auto_value == original_auto_value
    assert label.value == "safe"
    assert label.manual_reason == "Reviewed trajectory"
    assert label.manual_operator == "reviewer"
    assert label.auto_threshold_s == 1.5 and label.auto_algorithm_version
    assert len(runs.label_history(run.id)) == 2


def test_scenario_revision_marks_existing_link_stale_and_reverse_trace(repos, tmp_path):
    _, requirements, scenarios, runs = repos
    requirement = requirements.create(RequirementCreate(code="R-2", title="Brake safety"))
    spec = ScenarioSpec.model_validate(spec_data())
    scenario_id = uuid4()
    first = scenarios.create_version(scenario_id, spec, bundle_at(tmp_path / "b1", spec))
    link = scenarios.link(requirement.id, first.id)
    changed = ScenarioSpec.model_validate(spec_data(event_spec__start_s=3.0))
    scenarios.create_version(scenario_id, changed, bundle_at(tmp_path / "b2", changed))
    assert scenarios.get_link(link.id).status == "stale"
    assert scenarios.trace_scenario(scenario_id).requirements[0].id == requirement.id


def test_completed_run_and_scenario_version_cannot_be_overwritten(repos, tmp_path):
    db, _, scenarios, runs = repos
    spec = ScenarioSpec.model_validate(spec_data())
    scene = scenarios.create_version(uuid4(), spec, bundle_at(tmp_path / "b", spec))
    run = runs.save(outcome_at(tmp_path / "track.json"), scene.id)
    with pytest.raises(InvalidRequestError):
        with db.session() as session:
            session.get(type(scene), scene.id).spec_json = "{}"
            session.commit()
    with pytest.raises(InvalidRequestError):
        with db.session() as session:
            session.get(type(run), run.id).min_ttc = 10.0
            session.commit()


def test_combined_run_query_filters_requirement_scene_label_and_metric(repos, tmp_path):
    _, requirements, scenarios, runs = repos
    requirement = requirements.create(RequirementCreate(code="R-3", title="Collision safety"))
    spec = ScenarioSpec.model_validate(spec_data())
    scene = scenarios.create_version(uuid4(), spec, bundle_at(tmp_path / "b", spec))
    scenarios.link(requirement.id, scene.id)
    run = runs.save(outcome_at(tmp_path / "track.json"), scene.id)
    assert [row.id for row in runs.search(requirement_id=requirement.requirement_id,
                                           scenario_id=scene.scenario_id, label="unsafe", max_ttc=1.0)] == [run.id]
    assert runs.search(requirement_id=requirement.requirement_id, min_ttc=2.0) == []


def test_migration_blocks_direct_evidence_overwrite(tmp_path, monkeypatch):
    path = tmp_path / "migrated.sqlite3"
    monkeypatch.setenv("SAFETY_PLATFORM_DB", str(path))
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    command.upgrade(config, "head")
    db = Database(path)
    requirements = RequirementRepository(db)
    scenarios = ScenarioRepository(db)
    runs = RunRepository(db)
    requirement = requirements.create(RequirementCreate(code="R-4", title="Immutable"))
    spec = ScenarioSpec.model_validate(spec_data())
    scene = scenarios.create_version(uuid4(), spec, bundle_at(tmp_path / "b", spec))
    run = runs.save(outcome_at(tmp_path / "track.json"), scene.id)
    with db.engine.begin() as connection:
        with pytest.raises(Exception, match="immutable"):
            connection.execute(text("UPDATE requirement_versions SET title='changed' WHERE id=:id"),
                               {"id": requirement.id.hex})
        with pytest.raises(Exception, match="immutable"):
            connection.execute(text("UPDATE scenario_versions SET spec_json='{}' WHERE id=:id"),
                               {"id": scene.id.hex})
        with pytest.raises(Exception, match="immutable"):
            connection.execute(text("UPDATE simulation_runs SET min_ttc=10 WHERE id=:id"),
                               {"id": run.id.hex})
