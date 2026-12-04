from collections import Counter

import pytest

from safety_platform.domain.registry import DEFAULT_REGISTRY
from safety_platform.domain.spec import ScenarioSpec
from safety_platform.ml.model import RiskPrediction
from safety_platform.ml.select import _coordinates, _diversity, select_candidates
from tests.factories import spec_data


class ConstantModel:
    version = "test-model"


def prediction(model, spec):
    return RiskPrediction("ready", model.version, (2.0,) * 5, 2.0, 0.0)


def test_selection_deterministic_diverse_and_budgeted(monkeypatch):
    monkeypatch.setattr("safety_platform.ml.select.predict_risk", prediction)
    pool = [spec for template in ("cut_in", "front_brake", "lane_change")
            for spec in DEFAULT_REGISTRY.get(template).sample(90, 100)]
    seen = {pool[0].fingerprint(), pool[90].fingerprint(), pool[180].fingerprint()}
    selected = select_candidates(ConstantModel(), pool, seen, 150)
    assert selected == select_candidates(ConstantModel(), pool, seen, 150)
    assert len({spec.fingerprint() for spec in selected}) == 150
    assert not {spec.fingerprint() for spec in selected} & seen
    assert Counter(spec.template_id for spec in selected) == {
        "cut_in": 50, "front_brake": 50, "lane_change": 50,
    }


def test_selection_rejects_uncovered_and_insufficient_pool(monkeypatch):
    monkeypatch.setattr("safety_platform.ml.select.predict_risk", lambda model, spec:
        RiskPrediction("needs_sampling_and_retraining", model.version, (), None, None))
    pool = DEFAULT_REGISTRY.get("cut_in").sample(2, 4)
    with pytest.raises(ValueError, match="covered|coverage"):
        select_candidates(ConstantModel(), pool, set(), 1)


def test_selection_keeps_precommitted_template_quotas_when_coverage_drops(monkeypatch):
    monkeypatch.setattr("safety_platform.ml.select.predict_risk", lambda model, spec:
        prediction(model, spec) if spec.template_id != "lane_change" else
        RiskPrediction("needs_sampling_and_retraining", model.version, (), None, None))
    pool = [spec for name in ("cut_in", "front_brake", "lane_change")
            for spec in DEFAULT_REGISTRY.get(name).sample(3, 12)]
    with pytest.raises(ValueError, match="coverage|covered"):
        select_candidates(ConstantModel(), pool, set(), 3,
                          required_templates=("cut_in", "front_brake", "lane_change"))


@pytest.mark.parametrize(("risk_mean", "uncertainty_std", "selected_seed"), [
    (3.5, 3.0, 1),   # Risk: 0.5 × 0.65 = 0.325; uncertainty: 0.3 × 1 = 0.3.
    (5.5, 2.4, 2),   # Risk: 0.5 × 0.45 = 0.225; uncertainty: 0.3 × 0.8 = 0.24.
])
def test_selection_uses_documented_risk_and_uncertainty_weights(
        monkeypatch, risk_mean, uncertainty_std, selected_seed):
    candidates = [ScenarioSpec.model_validate(spec_data(seed=seed)) for seed in (1, 2)]
    predictions = {1: (risk_mean, 0.0), 2: (10.0, uncertainty_std)}
    monkeypatch.setattr("safety_platform.ml.select.predict_risk", lambda model, spec:
        RiskPrediction("ready", model.version, (), *predictions[spec.seed]))
    assert select_candidates(ConstantModel(), candidates, set(), 1) == [candidates[selected_seed - 1]]


def test_selection_excludes_seed_from_distance_and_rewards_novel_geometry(monkeypatch):
    seen = ScenarioSpec.model_validate(spec_data(seed=1,
        actor_specs__0__longitudinal_gap_m=15))
    near = seen.model_copy(update={"seed": 2})
    far = ScenarioSpec.model_validate(spec_data(seed=3,
        actor_specs__0__longitudinal_gap_m=80))
    assert _coordinates(seen) == _coordinates(near)
    assert _diversity(_coordinates(near), [_coordinates(seen)]) == 0
    predictions = {2: (7.0, 0.0), 3: (8.0, 0.0)}
    monkeypatch.setattr("safety_platform.ml.select.predict_risk", lambda model, spec:
        RiskPrediction("ready", model.version, (), *predictions[spec.seed]))
    assert select_candidates(ConstantModel(), [seen, near, far],
                             {seen.fingerprint()}, 1) == [far]


def test_selection_recomputes_diversity_after_each_greedy_pick(monkeypatch):
    monkeypatch.setattr("safety_platform.ml.select.predict_risk", prediction)
    specs = {name: ScenarioSpec.model_validate(spec_data(seed=seed,
        actor_specs__0__longitudinal_gap_m=gap)) for name, seed, gap in (
            ("seen", 1, 15), ("far", 2, 80), ("near_far", 3, 73.5), ("middle", 4, 47.5))}
    selected = select_candidates(ConstantModel(), list(specs.values()),
                                 {specs["seen"].fingerprint()}, 2)
    assert selected == [specs["far"], specs["middle"]]
