from collections import Counter

import pytest

from safety_platform.domain.registry import DEFAULT_REGISTRY
from safety_platform.ml.model import RiskPrediction
from safety_platform.ml.select import select_candidates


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
