"""Five-member grouped bootstrap risk surrogate and validation metrics."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from random import Random
from typing import Any
from uuid import uuid4

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.feature_extraction import DictVectorizer
from sklearn.metrics import mean_absolute_error

from safety_platform.domain.spec import ScenarioSpec
from safety_platform.ml.dataset import TrainValTest, TrainingRow, parameter_pattern, pre_run_features


COVERAGE_RULE_VERSION = "grouped-train2-val1-frozen1-v1"


@dataclass(frozen=True)
class TrainConfig:
    seed: int = 42
    max_iter_candidates: tuple[int, ...] = (20, 50, 100)
    min_samples_leaf: int = 2


@dataclass
class ModelArtifact:
    version: str
    coverage_rule_version: str
    vectorizer: DictVectorizer
    models: tuple[HistGradientBoostingRegressor, ...]
    feature_names: tuple[str, ...]
    covered_patterns: tuple[str, ...]
    policy_version: str
    metadrive_version: str
    metadrive_sha: str
    metrics_version: str
    training_digest: str
    config: TrainConfig
    metrics: dict[str, Any]


@dataclass(frozen=True)
class RiskPrediction:
    status: str
    model_version: str
    model_ttc_s: tuple[float, ...]
    mean_ttc_s: float | None
    std_ttc_s: float | None
    message: str | None = None


def _fit(x: np.ndarray, y: np.ndarray, *, iterations: int, leaf: int, seed: int):
    model = HistGradientBoostingRegressor(max_iter=iterations, min_samples_leaf=leaf,
                                          random_state=seed)
    model.fit(x, y)
    return model


def train_risk_model(split: TrainValTest, config: TrainConfig) -> ModelArtifact:
    if not split.train or not split.val:
        raise ValueError("training and validation groups are required")
    if not config.max_iter_candidates or any(value <= 0 for value in config.max_iter_candidates):
        raise ValueError("max_iter_candidates must contain positive values")
    if config.min_samples_leaf <= 0:
        raise ValueError("min_samples_leaf must be positive")
    active = (*split.train, *split.val)
    for attr in ("policy_version", "metadrive_version", "metadrive_sha", "metrics_version"):
        if len({getattr(row, attr) for row in active}) != 1:
            raise ValueError(f"mixed {attr} in training data")
    if {row.group_id for row in split.train} & {row.group_id for row in split.val}:
        raise ValueError("train and validation groups overlap")
    if {row.group_id for row in active} & {row.group_id for row in split.test}:
        raise ValueError("frozen test groups overlap training data")

    validation_vectorizer = DictVectorizer(sparse=False)
    x_train = validation_vectorizer.fit_transform([dict(row.features) for row in split.train])
    x_val = validation_vectorizer.transform([dict(row.features) for row in split.val])
    y_train = np.asarray([row.min_ttc for row in split.train])
    y_val = np.asarray([row.min_ttc for row in split.val])
    candidates = []
    for iterations in config.max_iter_candidates:
        baseline = _fit(x_train, y_train, iterations=iterations,
                        leaf=config.min_samples_leaf, seed=config.seed)
        prediction = np.clip(baseline.predict(x_val), 0, 10)
        candidates.append((float(mean_absolute_error(y_val, prediction)), iterations, prediction))
    mae, selected_iterations, val_prediction = min(candidates, key=lambda item: (item[0], item[1]))

    # Refit after selection: validation rows now become training data, so their
    # categorical values must also enter the final fixed feature vocabulary.
    vectorizer = DictVectorizer(sparse=False)
    vectorizer.fit([dict(row.features) for row in active])
    rows_by_group: dict[str, list[TrainingRow]] = {}
    for row in active:
        rows_by_group.setdefault(row.group_id, []).append(row)
    names = sorted(rows_by_group)
    def pattern_groups(rows: tuple[TrainingRow, ...]) -> dict[str, set[str]]:
        groups: dict[str, set[str]] = {}
        for row in rows:
            groups.setdefault(parameter_pattern(row.spec), set()).add(row.group_id)
        return groups

    train_patterns = pattern_groups(split.train)
    val_patterns = pattern_groups(split.val)
    test_patterns = pattern_groups(split.test)
    covered = tuple(sorted(
        pattern for pattern, groups in train_patterns.items()
        if len(groups) >= 2 and val_patterns.get(pattern) and test_patterns.get(pattern)
    ))
    candidate_groups = {
        pattern: [name for name in names
                  if any(parameter_pattern(row.spec) == pattern for row in rows_by_group[name])]
        for pattern in covered
    }
    rng = Random(config.seed)
    models = []
    for member in range(5):
        # Every published pattern must appear in every ensemble member.
        sampled_groups = [rng.choice(candidate_groups[pattern]) for pattern in covered]
        sampled_groups += [rng.choice(names) for _ in range(max(0, len(names) - len(sampled_groups)))]
        samples = [row for group in sampled_groups for row in rows_by_group[group]]
        x = vectorizer.transform([dict(row.features) for row in samples])
        y = np.asarray([row.min_ttc for row in samples])
        models.append(_fit(x, y, iterations=selected_iterations,
                           leaf=config.min_samples_leaf, seed=config.seed + member))

    by_template: dict[str, list[float]] = {}
    for row, predicted in zip(split.val, val_prediction):
        by_template.setdefault(row.spec.template_id, []).append(abs(row.min_ttc - float(predicted)))
    actual_low = y_val < 1.5
    low_recall = (float(np.mean(val_prediction[actual_low] < 1.5))
                  if actual_low.any() else None)
    digest = hashlib.sha256(json.dumps(
        [(str(row.run_id), row.manifest_sha256, row.trajectory_sha256, row.min_ttc)
         for row in sorted(active, key=lambda item: str(item.run_id))],
        separators=(",", ":"), sort_keys=True,
    ).encode()).hexdigest()
    return ModelArtifact(
        version=str(uuid4()), coverage_rule_version=COVERAGE_RULE_VERSION,
        vectorizer=vectorizer, models=tuple(models),
        feature_names=tuple(vectorizer.get_feature_names_out()),
        covered_patterns=covered,
        policy_version=active[0].policy_version, metadrive_sha=active[0].metadrive_sha,
        metadrive_version=active[0].metadrive_version,
        metrics_version=active[0].metrics_version, training_digest=digest,
        config=config,
        metrics={"validation_mae": mae, "validation_mae_by_template":
                 {key: float(np.mean(errors)) for key, errors in by_template.items()},
                 "validation_low_ttc_recall": low_recall,
                 "selected_max_iter": selected_iterations,
                 "train_count": len(split.train), "validation_count": len(split.val),
                 "test_count": len(split.test), "train_group_count": len({row.group_id for row in split.train}),
                 "validation_group_count": len({row.group_id for row in split.val}),
                 "frozen_test_group_count": len({row.group_id for row in split.test}),
                 "covered_templates": sorted({pattern.split("@", 1)[0] for pattern in covered})},
    )


def predict_risk(model: ModelArtifact, spec: ScenarioSpec) -> RiskPrediction:
    if (getattr(model, "coverage_rule_version", None) != COVERAGE_RULE_VERSION
            or parameter_pattern(spec) not in model.covered_patterns):
        return RiskPrediction("needs_sampling_and_retraining", model.version, (), None, None,
                              "需要采样并重训")
    x = model.vectorizer.transform([pre_run_features(spec)])
    values = tuple(float(np.clip(estimator.predict(x)[0], 0, 10)) for estimator in model.models)
    return RiskPrediction("ready", model.version, values, float(np.mean(values)),
                          float(np.std(values)))
