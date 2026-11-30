"""Version and evidence contracts at the SQLite boundary."""

from dataclasses import replace
from pathlib import Path
import hashlib
import json
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event, text
from sqlalchemy.exc import InvalidRequestError

from safety_platform.domain.spec import ScenarioSpec
from safety_platform.domain.registry import ScenarioRegistry
from safety_platform.domain.templates import BuiltinScenarioType
from safety_platform.sim.bundle import NativeBundle
from safety_platform.sim.runner import RunOutcome
from safety_platform.storage.db import Database
from safety_platform.storage.models import RequirementCreate, RequirementUpdate, SafetyLabelInput, ScenarioTemplate
from safety_platform.storage.repository import RequirementRepository, RunRepository, ScenarioRepository
from tests.factories import spec_data


@pytest.fixture
def repos(tmp_path):
    db = Database(tmp_path / "evidence.sqlite3")
    db.create_schema()
    return db, RequirementRepository(db), ScenarioRepository(db), RunRepository(db)


def bundle_at(path: Path, spec: ScenarioSpec) -> NativeBundle:
    path.mkdir()
    names = ("sd_scene.pkl", "dataset_summary.pkl", "dataset_mapping.pkl", "manifest.json", "scenario_spec.json")
    for name in names[:3]:
        (path / name).write_bytes(b"fixture native data")
    (path / "scenario_spec.json").write_text(spec.model_dump_json())
    from safety_platform.sim.probe import _metadrive_identity
    version, sha = _metadrive_identity()
    files = {name: hashlib.sha256((path / name).read_bytes()).hexdigest() for name in (*names[:3], names[4])}
    (path / "manifest.json").write_text(json.dumps({
        "scene_id": spec.fingerprint(), "scene_file": names[0], "template_id": spec.template_id,
        "template_version": spec.template_version, "generator_version": "1.0",
        "metadrive_version": version, "metadrive_sha": sha, "seed": spec.seed,
        "reactive_traffic": False, "files": files,
    }))
    return NativeBundle(path, spec.fingerprint(), *(path / name for name in names))


def outcome_at(path: Path, spec: ScenarioSpec, manifest_sha256: str | None = None, *, ttc: float = 0.8) -> RunOutcome:
    path.write_text('{"steps": []}')
    return RunOutcome("completed", path, False, False, True, ttc, True, None, True,
                      "horizon", 100, 0, 0.0, 42, "rule-1", "ttc-1", "0.4.3", "abc",
                      spec.fingerprint(), manifest_sha256, hashlib.sha256(path.read_bytes()).hexdigest())


def test_revision_preserves_old_evidence_and_marks_link_stale(repos, tmp_path):
    db, requirements, scenarios, runs = repos
    old_version = requirements.create(RequirementCreate(code="R-001", title="Avoid cut-in", category="safety",
                                                          priority="high", source="task book"))
    spec = ScenarioSpec.model_validate(spec_data())
    scenario_id = uuid4()
    old_scene_version = scenarios.create_version(scenario_id, spec, bundle_at(tmp_path / "b1", spec))
    link = scenarios.link(old_version.id, old_scene_version.id)
    old_run = runs.save(outcome_at(tmp_path / "track.json", spec, old_scene_version.manifest_sha256), old_scene_version.id)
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
    run = runs.save(outcome_at(tmp_path / "track.json", spec, scene.manifest_sha256), scene.id)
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
    run = runs.save(outcome_at(tmp_path / "track.json", spec, scene.manifest_sha256), scene.id)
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
    run = runs.save(outcome_at(tmp_path / "track.json", spec, scene.manifest_sha256), scene.id)
    assert [row.id for row in runs.search(requirement_id=requirement.requirement_id,
                                           scenario_id=scene.scenario_id, label="unsafe", max_ttc=1.0)] == [run.id]
    assert runs.search(requirement_id=requirement.requirement_id, min_ttc=2.0) == []


def test_combined_run_query_filters_collision_and_out_of_road(repos, tmp_path):
    _, requirements, scenarios, runs = repos
    requirement = requirements.create(RequirementCreate(code="R-3B", title="Incident search"))
    spec = ScenarioSpec.model_validate(spec_data())
    scene = scenarios.create_version(uuid4(), spec, bundle_at(tmp_path / "b", spec))
    scenarios.link(requirement.id, scene.id)
    incident = runs.save(replace(outcome_at(tmp_path / "incident.json", spec, scene.manifest_sha256),
                                 collision=True, out_of_road=True), scene.id)
    normal = runs.save(outcome_at(tmp_path / "normal.json", spec, scene.manifest_sha256, ttc=4.0), scene.id)
    common = {"requirement_id": requirement.requirement_id, "scenario_id": scene.scenario_id}
    assert [row.id for row in runs.search(**common, collision=True, out_of_road=True, max_ttc=1.0)] == [incident.id]
    assert [row.id for row in runs.search(**common, collision=False, out_of_road=False, min_ttc=2.0)] == [normal.id]
    assert runs.search(**common, collision=True, out_of_road=False) == []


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
    run = runs.save(outcome_at(tmp_path / "track.json", spec, scene.manifest_sha256), scene.id)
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


def test_digest_migration_roundtrip_preserves_referenced_runs_and_guards(repos, tmp_path):
    db, _, scenarios, runs = repos
    spec = ScenarioSpec.model_validate(spec_data())
    scene = scenarios.create_version(uuid4(), spec, bundle_at(tmp_path / "b", spec))
    run = runs.save(outcome_at(tmp_path / "track.json", spec, scene.manifest_sha256), scene.id)
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.attributes["database_path"] = db.path
    command.downgrade(config, "9d18b478823b")
    with db.engine.begin() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM metrics WHERE run_id=:id"), {"id": run.id.hex}) == 4
        assert connection.scalar(text("SELECT COUNT(*) FROM safety_labels WHERE run_id=:id"), {"id": run.id.hex}) == 1
        with pytest.raises(Exception, match="immutable"):
            connection.execute(text("UPDATE simulation_runs SET min_ttc=10 WHERE id=:id"), {"id": run.id.hex})
    command.upgrade(config, "head")
    with pytest.raises(ValueError, match="digest is unavailable"):
        runs.read_verified_trajectory(run.id)


def test_create_schema_uses_same_migration_guards(repos):
    db, requirements, _, _ = repos
    version = requirements.create(RequirementCreate(code="R-5", title="Original"))
    with db.engine.begin() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM alembic_version")) == 1
        with pytest.raises(Exception, match="immutable"):
            connection.execute(text("UPDATE requirement_versions SET title='rewritten' WHERE id=:id"),
                               {"id": version.id.hex})


def test_create_version_rejects_incomplete_bundle(repos, tmp_path):
    _, _, scenarios, _ = repos
    spec = ScenarioSpec.model_validate(spec_data())
    bundle = bundle_at(tmp_path / "b", spec)
    bundle.mapping_path.unlink()
    with pytest.raises(ValueError):
        scenarios.create_version(uuid4(), spec, bundle)


def test_archived_scene_detects_rehashed_native_bundle(repos, tmp_path):
    _, _, scenarios, _ = repos
    spec = ScenarioSpec.model_validate(spec_data())
    bundle = bundle_at(tmp_path / "b", spec)
    scene = scenarios.create_version(uuid4(), spec, bundle)
    with scenarios.verified_bundle_snapshot(scene.id) as snapshot:
        assert snapshot.directory != bundle.directory
        assert snapshot.manifest_sha256 == scene.manifest_sha256
    bundle.scene_path.write_bytes(b"replacement native data")
    manifest = json.loads(bundle.manifest_path.read_text())
    manifest["files"][bundle.scene_path.name] = hashlib.sha256(bundle.scene_path.read_bytes()).hexdigest()
    bundle.manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="archived manifest"):
        with scenarios.verified_bundle_snapshot(scene.id):
            pass


def test_scene_version_hashes_manifest_inside_verified_directory(repos, tmp_path):
    _, _, scenarios, _ = repos
    spec = ScenarioSpec.model_validate(spec_data())
    actual = bundle_at(tmp_path / "actual", spec)
    other = bundle_at(tmp_path / "other", spec)
    other.manifest_path.write_text(other.manifest_path.read_text() + "\n")
    scene = scenarios.create_version(uuid4(), spec, replace(actual, manifest_path=other.manifest_path))
    assert scene.manifest_sha256 == hashlib.sha256(actual.manifest_path.read_bytes()).hexdigest()


def test_run_cannot_be_attributed_to_another_scene(repos, tmp_path):
    _, _, scenarios, runs = repos
    original = ScenarioSpec.model_validate(spec_data())
    other = ScenarioSpec.model_validate(spec_data(seed=43))
    scenarios.create_version(uuid4(), original, bundle_at(tmp_path / "b1", original))
    wrong_scene = scenarios.create_version(uuid4(), other, bundle_at(tmp_path / "b2", other))
    with pytest.raises(ValueError, match="scene"):
        runs.save(outcome_at(tmp_path / "track.json", original), wrong_scene.id)


def test_run_rejects_a_different_native_bundle_with_same_spec(repos, tmp_path):
    _, _, scenarios, runs = repos
    spec = ScenarioSpec.model_validate(spec_data())
    saved = bundle_at(tmp_path / "saved", spec)
    scene = scenarios.create_version(uuid4(), spec, saved)
    alternate = bundle_at(tmp_path / "alternate", spec)
    alternate.scene_path.write_bytes(b"different native replay")
    manifest = json.loads(alternate.manifest_path.read_text())
    manifest["files"][alternate.scene_path.name] = hashlib.sha256(alternate.scene_path.read_bytes()).hexdigest()
    alternate.manifest_path.write_text(json.dumps(manifest))
    outcome = SimpleNamespace(**outcome_at(tmp_path / "track.json", spec).__dict__)
    outcome.bundle_manifest_sha256 = hashlib.sha256(alternate.manifest_path.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="bundle manifest"):
        runs.save(outcome, scene.id)


def test_archived_trajectory_detects_replacement(repos, tmp_path):
    _, _, scenarios, runs = repos
    spec = ScenarioSpec.model_validate(spec_data())
    scene = scenarios.create_version(uuid4(), spec, bundle_at(tmp_path / "b", spec))
    trajectory = tmp_path / "track.json"
    run = runs.save(outcome_at(trajectory, spec, scene.manifest_sha256), scene.id)
    assert runs.read_verified_trajectory(run.id) == trajectory.read_bytes()
    trajectory.write_text('{"steps": ["rewritten"]}')
    with pytest.raises(ValueError, match="trajectory"):
        runs.read_verified_trajectory(run.id)


def test_run_rejects_trajectory_replaced_before_save(repos, tmp_path):
    _, _, scenarios, runs = repos
    spec = ScenarioSpec.model_validate(spec_data())
    scene = scenarios.create_version(uuid4(), spec, bundle_at(tmp_path / "b", spec))
    trajectory = tmp_path / "track.json"
    outcome = SimpleNamespace(**outcome_at(trajectory, spec, scene.manifest_sha256).__dict__)
    outcome.trajectory_sha256 = hashlib.sha256(trajectory.read_bytes()).hexdigest()
    trajectory.write_text('{"steps": ["forged"]}')
    with pytest.raises(ValueError, match="trajectory"):
        runs.save(outcome, scene.id)


def test_concurrent_revision_cannot_leave_old_link_current(repos, tmp_path):
    db, requirements, scenarios, _ = repos
    version = requirements.create(RequirementCreate(code="R-6", title="Concurrent"))
    spec = ScenarioSpec.model_validate(spec_data())
    scene = scenarios.create_version(uuid4(), spec, bundle_at(tmp_path / "b", spec))
    paused = threading.Event()
    release = threading.Event()
    errors = []
    result = []

    def pause_link(_conn, _cursor, statement, _parameters, _context, _executemany):
        if statement.startswith("INSERT INTO requirement_scenario_links"):
            paused.set()
            release.wait(timeout=5)

    def create_link():
        try:
            result.append(scenarios.link(version.id, scene.id))
        except Exception as exc:
            errors.append(exc)

    def revise():
        try:
            requirements.revise(version.requirement_id, RequirementUpdate(title="New"))
        except Exception as exc:
            errors.append(exc)

    event.listen(db.engine, "before_cursor_execute", pause_link)
    try:
        linker = threading.Thread(target=create_link)
        linker.start()
        assert paused.wait(timeout=5)
        reviser = threading.Thread(target=revise)
        reviser.start()
        time.sleep(0.15)
        release.set()
        linker.join(timeout=5)
        reviser.join(timeout=5)
        assert not linker.is_alive() and not reviser.is_alive() and not errors
        assert scenarios.get_link(result[0].id).status == "stale"
    finally:
        release.set()
        event.remove(db.engine, "before_cursor_execute", pause_link)


def test_requirement_search_deduplicates_scene_after_relink(repos, tmp_path):
    _, requirements, scenarios, _ = repos
    first = requirements.create(RequirementCreate(code="R-7", title="Link"))
    spec = ScenarioSpec.model_validate(spec_data())
    scene = scenarios.create_version(uuid4(), spec, bundle_at(tmp_path / "b", spec))
    scenarios.link(first.id, scene.id)
    second = requirements.revise(first.requirement_id, RequirementUpdate(title="Relink"))
    scenarios.link(second.id, scene.id)
    assert [row.id for row in scenarios.search(requirement_id=first.requirement_id)] == [scene.id]


def test_historical_scene_does_not_regress_template_catalog(repos, tmp_path):
    db, _, _, _ = repos
    registry = ScenarioRegistry()
    registry.register(BuiltinScenarioType("cut_in", "1.0"))
    registry.register(BuiltinScenarioType("cut_in", "2.0"))
    scenarios = ScenarioRepository(db, registry=registry)
    latest = ScenarioSpec.model_validate(spec_data(template_version="2.0"))
    historical = ScenarioSpec.model_validate(spec_data(template_version="1.0"))
    scenarios.create_version(uuid4(), latest, bundle_at(tmp_path / "b2", latest))
    scenarios.create_version(uuid4(), historical, bundle_at(tmp_path / "b1", historical))
    with db.session() as session:
        assert session.query(ScenarioTemplate).filter_by(template_id="cut_in").one().current_version == "2.0"
