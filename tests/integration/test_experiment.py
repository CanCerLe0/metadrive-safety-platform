from dataclasses import replace
from collections import Counter
from uuid import uuid4
import pytest
from contextlib import contextmanager

from safety_platform.domain.registry import DEFAULT_REGISTRY
from safety_platform.ml.dataset import _near_duplicate, build_training_rows
from safety_platform.ml.experiment import (ExperimentConfig, ExperimentOutcome,
                                           prepare_acquisition_model, run_experiment)
from safety_platform.ml.model import RiskPrediction, TrainConfig
from tests.unit.test_dataset import record
from fastapi.testclient import TestClient
from safety_platform.api.app import create_app
from safety_platform.jobs.worker import Worker
from safety_platform.storage.models import ModelTrainingJob
from safety_platform.storage.repository import EvidenceIntegrityError
from tests.factories import spec_data


class Model:
    version = "initial"
    policy_version = "policy"
    metadrive_version = "sim"
    metadrive_sha = "sim-sha"
    metrics_version = "metrics"


def test_frozen_test_never_enters_training_or_acquisition(monkeypatch):
    monkeypatch.setattr("safety_platform.ml.select.predict_risk", lambda model, spec:
        RiskPrediction("ready", model.version, (2.0,) * 5, 2.0, 0.0))
    monkeypatch.setattr("safety_platform.ml.experiment.predict_risk", lambda model, spec:
        RiskPrediction("ready", model.version, (2.0,) * 5, 2.0, 0.0))
    initial = tuple(build_training_rows([record(seed=i + 10, gap=20 + 5 * i) for i in range(4)]))
    frozen = tuple(build_training_rows([record(seed=99, gap=70)]))
    frozen_spec = frozen[0].spec
    near_frozen = frozen_spec.model_copy(update={'seed': 100001})
    pool = [near_frozen] + DEFAULT_REGISTRY.get("cut_in").sample(5, 74)
    training_ids = set()
    selected_ids = set()

    def retrain(split, config):
        training_ids.update(str(row.scenario_id) for row in (*split.train, *split.val))
        assert not {str(row.scenario_id) for row in (*split.train, *split.val)} & {
            str(row.scenario_id) for row in split.test}
        return Model()

    monkeypatch.setattr("safety_platform.ml.experiment.train_risk_model", retrain)

    def simulate(spec, arm, round_number):
        selected_ids.add(spec.fingerprint())
        row = replace(initial[0], run_id=uuid4(), scenario_id=uuid4(),
                      scenario_version_id=uuid4(), spec=spec, seed=spec.seed)
        return ExperimentOutcome(str(row.run_id), True, 1.0, False, row)

    config = ExperimentConfig(Model(), initial, frozen, tuple(pool[:3]), tuple(pool[3:5]),
                              rounds=1, per_template=1, seed=4, simulate=simulate,
                              train_config=TrainConfig())
    report = run_experiment(config)
    frozen_ids = {frozen_spec.fingerprint(), str(frozen[0].scenario_id)}
    assert not selected_ids & frozen_ids
    assert not any(_near_duplicate(spec, frozen_spec) for spec in pool
                   if spec.fingerprint() in selected_ids)
    assert not training_ids & frozen_ids
    assert report.guided[0].simulations == report.random[0].simulations == 1
    assert report.guided[0].valid_count == report.random[0].valid_count == 1


def test_experiment_counts_failed_runs_against_equal_budget(monkeypatch):
    monkeypatch.setattr("safety_platform.ml.select.predict_risk", lambda model, spec:
        RiskPrediction("ready", model.version, (4.0,) * 5, 4.0, 0.0))
    initial = tuple(build_training_rows([record(seed=i + 1, gap=20 + 5 * i) for i in range(3)]))
    frozen = tuple(build_training_rows([record(seed=99, gap=70)]))
    samples = DEFAULT_REGISTRY.get("cut_in").sample(6, 55)
    report = run_experiment(ExperimentConfig(Model(), initial, frozen, tuple(samples[:3]),
        tuple(samples[3:]), rounds=2, per_template=1, seed=3,
        simulate=lambda spec, arm, round_number: ExperimentOutcome(None, False, None, False, None)))
    assert sum(item.simulations for item in report.guided) == 2
    assert sum(item.simulations for item in report.random) == 2
    assert all(item.valid_count == item.discoveries == 0 for item in report.guided + report.random)
    assert report.smoke is False


def test_three_template_three_round_orchestration_preserves_equal_budgets(monkeypatch):
    monkeypatch.setattr("safety_platform.ml.select.predict_risk", lambda model, spec:
        RiskPrediction("ready", model.version, (4.0,) * 5, 4.0, 0.0))
    names = ("cut_in", "front_brake", "lane_change")
    initial = tuple(build_training_rows([
        record(template=name, seed=100 * index + offset, gap=gap)
        for index, name in enumerate(names, 1)
        for offset, gap in enumerate((20.0, 30.0, 40.0, 50.0))]))
    frozen = tuple(build_training_rows([
        record(template=name, seed=1000 + index, gap=70.0)
        for index, name in enumerate(names)]))
    candidates = {
        name: [DEFAULT_REGISTRY.get(name).validate(
            spec_data(name, seed=2000 + index * 20 + offset,
                      actor_specs__0__longitudinal_gap_m=20.0 + 2 * offset))
               for offset in range(12)]
        for index, name in enumerate(names)
    }
    guided_pool = tuple(spec for name in names for spec in candidates[name][:6])
    random_pool = tuple(spec for name in names for spec in candidates[name][6:])
    report = run_experiment(ExperimentConfig(
        Model(), initial, frozen, guided_pool, random_pool, rounds=3, per_template=2, seed=4,
        simulate=lambda spec, arm, round_number: ExperimentOutcome(None, False, None, False, None)))
    template_by_fingerprint = {spec.fingerprint(): spec.template_id
                               for spec in (*guided_pool, *random_pool)}
    assert len(report.guided) == len(report.random) == 3
    for arm in (report.guided, report.random):
        assert sum(item.simulations for item in arm) == 18
        assert len({fingerprint for item in arm
                    for fingerprint in item.selected_fingerprints}) == 18
        assert all(item.simulations == 6 and item.valid_count == 0 for item in arm)
        assert all(Counter(template_by_fingerprint[fingerprint]
                           for fingerprint in item.selected_fingerprints) == dict.fromkeys(names, 2)
                   for item in arm)
    assert {fingerprint for item in report.guided for fingerprint in item.selected_fingerprints}.isdisjoint(
        {fingerprint for item in report.random for fingerprint in item.selected_fingerprints})


def test_experiment_rejects_simulation_evidence_from_another_scenario(monkeypatch):
    monkeypatch.setattr("safety_platform.ml.select.predict_risk", lambda model, spec:
        RiskPrediction("ready", model.version, (4.0,) * 5, 4.0, 0.0))
    initial = tuple(build_training_rows([record(seed=i + 1, gap=20 + 5 * i) for i in range(3)]))
    frozen = tuple(build_training_rows([record(seed=99, gap=70)]))
    samples = DEFAULT_REGISTRY.get("cut_in").sample(4, 55)
    with pytest.raises(ValueError, match="mismatched|frozen"):
        run_experiment(ExperimentConfig(Model(), initial, frozen, tuple(samples[:2]),
            tuple(samples[2:]), rounds=1, per_template=1, seed=3,
            simulate=lambda spec, arm, round_number: ExperimentOutcome(
                str(initial[0].run_id), True, 1.0, False, initial[0])))


def test_experiment_rejects_near_duplicate_initial_and_frozen_groups(monkeypatch):
    monkeypatch.setattr("safety_platform.ml.select.predict_risk", lambda model, spec:
        RiskPrediction("ready", model.version, (4.0,) * 5, 4.0, 0.0))
    initial = tuple(build_training_rows([record(seed=i + 1, gap=20 + 5 * i) for i in range(3)]))
    frozen = (replace(initial[0], run_id=uuid4(), scenario_id=uuid4(),
                      spec=initial[0].spec.model_copy(update={'seed': 987}), seed=987),)
    samples = DEFAULT_REGISTRY.get("cut_in").sample(4, 55)
    with pytest.raises(ValueError, match="near-duplicate"):
        run_experiment(ExperimentConfig(Model(), initial, frozen, tuple(samples[:2]),
            tuple(samples[2:]), rounds=1, per_template=1, seed=3,
            simulate=lambda spec, arm, round_number: ExperimentOutcome(None, False, None, False, None)))


def test_experiment_rejects_same_parameter_region_across_frozen_boundary(monkeypatch):
    monkeypatch.setattr("safety_platform.ml.select.predict_risk", lambda model, spec:
        RiskPrediction("ready", model.version, (4.0,) * 5, 4.0, 0.0))
    initial = tuple(build_training_rows([record(seed=i + 1, gap=20 + 20 * i) for i in range(3)]))
    frozen_spec = initial[0].spec.model_copy(update={
        'seed': 987,
        'actor_specs': (initial[0].spec.actor_specs[0].model_copy(
            update={'longitudinal_gap_m': 28.0}),),
    })
    frozen = (replace(initial[0], run_id=uuid4(), scenario_id=uuid4(),
                      spec=frozen_spec, seed=987),)
    samples = DEFAULT_REGISTRY.get("cut_in").sample(4, 55)
    with pytest.raises(ValueError, match="frozen|overlap"):
        run_experiment(ExperimentConfig(Model(), initial, frozen, tuple(samples[:2]),
            tuple(samples[2:]), rounds=1, per_template=1, seed=3,
            simulate=lambda spec, arm, round_number: ExperimentOutcome(None, False, None, False, None)))


def test_acquisition_model_uses_an_internal_holdout_without_frozen_rows():
    initial = tuple(build_training_rows([record(seed=i + 1, gap=20 + 10 * i)
                                         for i in range(4)]))
    model, holdout_ids = prepare_acquisition_model(initial, TrainConfig(seed=7,
        max_iter_candidates=(20,)), ("cut_in",))
    assert holdout_ids <= {str(row.scenario_id) for row in initial}
    assert len(holdout_ids) == 1
    assert "cut_in" in model.metrics["covered_templates"]
    assert model.metrics["test_count"] == 1


def test_full_experiment_rejects_unarchived_or_imbalanced_cohort(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        run_ids = [str(uuid4()) for _ in range(500)]
        with app.state.platform.db.write_session() as session:
            model = ModelTrainingJob(status="completed", run_ids_json=run_ids,
                training_run_ids_json=run_ids[:300],
                frozen_scenario_ids_json=[str(uuid4()) for _ in range(200)],
                config_json={"seed": 42}, metrics_json={"covered_templates":
                    ["cut_in", "front_brake", "lane_change"]},
                artifact_path="missing.joblib", artifact_sha256="a" * 64,
                model_version=str(uuid4()))
            session.add(model)
            session.commit()
        response = client.post('/api/experiments', json={'model_id': str(model.id)})
        assert response.status_code == 422, response.text
        assert client.get('/api/experiments').json() == []


def test_experiment_does_not_count_archive_corruption_as_simulation_failure(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    @contextmanager
    def corrupted(*args):
        raise EvidenceIntegrityError('changed archive')
        yield

    monkeypatch.setattr(app.state.platform.experiments, '_new_bundle', corrupted)
    spec = DEFAULT_REGISTRY.get('cut_in').sample(1, 8)[0]
    with pytest.raises(EvidenceIntegrityError, match='changed archive'):
        app.state.platform.experiments._simulate(spec, 'guided', 1)


def test_experiment_api_queues_and_runs_small_real_budget(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        scenes, runs = [], []
        for index, gap in enumerate((20.0, 30.0, 40.0, 50.0, 70.0)):
            scene = client.post('/api/scenarios', json=spec_data(
                seed=100 + index, actor_specs__0__longitudinal_gap_m=gap)).json()
            run = client.post('/api/runs', json={'scenario_version_id': scene['id']}).json()
            assert Worker(app.state.platform).run_once()
            assert client.get(f"/api/runs/{run['run_id']}").json()['valid'] is True
            scenes.append(scene)
            runs.append(run)
        model = client.post('/api/models/train', json={
            'frozen_scenario_ids': [scenes[-1]['scenario_id']],
            'training_run_ids': [item['run_id'] for item in runs[:4]],
            'max_iter_candidates': [20],
        }).json()
        assert Worker(app.state.platform).run_once()
        assert client.get(f"/api/models/{model['id']}").json()['status'] == 'completed'
        queued = client.post('/api/experiments', json={
            'model_id': model['id'], 'rounds': 1, 'per_template': 1,
            'seed': 8, 'smoke': True,
        })
        assert queued.status_code == 202, queued.text
        job_id = queued.json()['id']
        assert queued.json()['status'] == 'queued'
        assert Worker(app.state.platform).run_once()
        detail = client.get(f'/api/experiments/{job_id}')
        assert detail.status_code == 200
        assert detail.json()['status'] == 'completed', detail.text
        report = detail.json()['report']
        assert report['smoke'] is True
        assert report['guided'][0]['simulations'] == report['random'][0]['simulations'] == 1
        for arm in ('guided', 'random'):
            round_report = report[arm][0]
            assert round_report['training_sample_count'] == 4
            assert round_report['validation_mae'] is not None
            assert 'validation_low_ttc_recall' in round_report
        assert set(report['guided'][0]['selected_fingerprints']).isdisjoint(
            report['random'][0]['selected_fingerprints'])
        assert report['frozen_scenario_ids'] == [scenes[-1]['scenario_id']]
        assert report['model_artifacts']['guided'][0]['sha256']
        assert report['model_artifacts']['random'][0]['sha256']
        assert report['initial_model_artifact']['sha256']
