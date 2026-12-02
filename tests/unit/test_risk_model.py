from uuid import uuid4

import pytest

from safety_platform.domain.spec import ScenarioSpec
from dataclasses import replace

from safety_platform.ml.dataset import TrainValTest, build_training_rows, group_split
from safety_platform.ml.model import TrainConfig, predict_risk, train_risk_model
from safety_platform.ml.registry import load_artifact, save_artifact
from tests.factories import spec_data
from tests.unit.test_dataset import record


def trained_model():
    records = [record(seed=i + 10, gap=20.0 + 5 * i, speed=10.0 + i % 4,
                      ttc=max(0.0, 9.0 - i / 2)) for i in range(14)]
    split = group_split(build_training_rows(records), {str(records[-1].scenario_id)}, seed=19)
    return train_risk_model(split, TrainConfig(seed=19, max_iter_candidates=(20, 40)))


def test_synthetic_training_roundtrip(tmp_path):
    model = trained_model()
    spec = ScenarioSpec.model_validate(spec_data(seed=100, actor_specs__0__longitudinal_gap_m=35.0))
    before = predict_risk(model, spec)
    path, digest = save_artifact(model, tmp_path / "risk.joblib")
    after = predict_risk(load_artifact(path, digest), spec)
    assert before.status == "ready"
    assert len(before.model_ttc_s) == 5
    assert abs(before.mean_ttc_s - after.mean_ttc_s) < 1e-9
    assert before.model_version == after.model_version
    assert model.metrics["validation_mae"] >= 0
    assert "test_mae" not in model.metrics


def test_uncovered_type_requires_retraining():
    model = trained_model()
    spec = ScenarioSpec.model_validate(spec_data("lane_change"))
    prediction = predict_risk(model, spec)
    assert prediction.status == "needs_sampling_and_retraining"
    assert prediction.mean_ttc_s is None


def test_uncovered_parameter_pattern_requires_retraining():
    model = trained_model()
    raw = spec_data()
    raw["actor_specs"].append(dict(raw["actor_specs"][0], actor_id="second", longitudinal_gap_m=50.0))
    prediction = predict_risk(model, ScenarioSpec.model_validate(raw))
    assert prediction.status == "needs_sampling_and_retraining"


def test_modified_artifact_rejected(tmp_path):
    model = trained_model()
    path, digest = save_artifact(model, tmp_path / "risk.joblib")
    path.write_bytes(path.read_bytes() + b"damage")
    with pytest.raises(ValueError, match="hash"):
        load_artifact(path, digest)


def test_validation_only_category_cannot_receive_risk_score():
    a = replace(build_training_rows([record(template="cut_in")])[0], group_id="a")
    b = replace(build_training_rows([record(template="cut_in", seed=2)])[0], group_id="b")
    c = replace(build_training_rows([record(template="lane_change", seed=3)])[0], group_id="c")
    model = train_risk_model(TrainValTest((a, b), (c,), ()),
                             TrainConfig(seed=1, max_iter_candidates=(20,)))
    assert "template_id=lane_change" in model.feature_names
    assert predict_risk(model, c.spec).status == "needs_sampling_and_retraining"


def test_category_with_independent_train_val_and_frozen_groups_is_covered():
    records = [record(template="lane_change", seed=10 + index, gap=gap)
               for index, gap in enumerate((25.0, 35.0, 45.0, 55.0, 65.0))]
    split = group_split(build_training_rows(records), {str(records[-1].scenario_id)}, seed=9)
    model = train_risk_model(split, TrainConfig(seed=9, max_iter_candidates=(20,)))
    assert predict_risk(model, records[0].spec).status == "ready"


def test_legacy_coverage_rule_cannot_score_a_category():
    model = trained_model()
    model.coverage_rule_version = "legacy"
    spec = ScenarioSpec.model_validate(spec_data())
    assert predict_risk(model, spec).status == "needs_sampling_and_retraining"
    del model.coverage_rule_version  # Pre-migration joblib artifacts have no such field.
    assert predict_risk(model, spec).status == "needs_sampling_and_retraining"
