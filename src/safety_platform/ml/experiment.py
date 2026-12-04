"""Equal-budget guided/random acquisition over an immutable frozen cohort."""

from __future__ import annotations

from dataclasses import dataclass
from collections import Counter
from random import Random
from typing import Callable

from safety_platform.domain.spec import ScenarioSpec
from safety_platform.ml.dataset import (TrainingRow, _near_duplicate, _parameter_region,
                                        group_split, parameter_pattern)
from safety_platform.ml.model import ModelArtifact, TrainConfig, predict_risk, train_risk_model
from safety_platform.ml.select import _coordinates, _diversity, select_candidates


@dataclass(frozen=True)
class ExperimentOutcome:
    run_id: str | None
    valid: bool
    min_ttc: float | None
    collision: bool
    training_row: TrainingRow | None


@dataclass(frozen=True)
class ExperimentConfig:
    initial_model: ModelArtifact
    initial_rows: tuple[TrainingRow, ...]
    frozen_rows: tuple[TrainingRow, ...]
    guided_pool: tuple[ScenarioSpec, ...]
    random_pool: tuple[ScenarioSpec, ...]
    rounds: int
    per_template: int
    seed: int
    simulate: Callable[[ScenarioSpec, str, int], ExperimentOutcome]
    train_config: TrainConfig | None = None
    on_model: Callable[[str, int, ModelArtifact], dict[str, str]] | None = None
    coverage_holdout_ids: frozenset[str] = frozenset()
    initial_model_artifact: dict[str, str] | None = None
    smoke: bool = False


@dataclass(frozen=True)
class RoundReport:
    round: int
    model_version: str
    selected_fingerprints: tuple[str, ...]
    run_ids: tuple[str | None, ...]
    simulations: int
    valid_count: int
    valid_rate: float
    discoveries: int
    collisions: int
    simulations_per_discovery: float | None
    diversity: float
    trained_model_version: str | None
    validation_mae: float | None
    training_sample_count: int | None
    validation_low_ttc_recall: float | None


@dataclass(frozen=True)
class ExperimentReport:
    guided: tuple[RoundReport, ...]
    random: tuple[RoundReport, ...]
    initial_run_ids: tuple[str, ...]
    frozen_scenario_ids: tuple[str, ...]
    seed: int
    rounds: int
    per_template: int
    policy_version: str
    metadrive_version: str
    metadrive_sha: str
    metrics_version: str
    frozen_mae: dict[str, float | None]
    final_model_version: dict[str, str]
    model_artifacts: dict[str, tuple[dict[str, str], ...]]
    coverage_holdout_scenario_ids: tuple[str, ...]
    initial_model_artifact: dict[str, str] | None
    smoke: bool


def _frozen_mae(model: ModelArtifact, frozen: tuple[TrainingRow, ...]) -> float | None:
    if not frozen:
        return None
    errors = []
    for row in frozen:
        prediction = predict_risk(model, row.spec)
        if prediction.status != "ready" or prediction.mean_ttc_s is None:
            return None
        errors.append(abs(prediction.mean_ttc_s - row.min_ttc))
    return sum(errors) / len(errors)


def _random_candidates(pool: tuple[ScenarioSpec, ...], seen: set[str],
                       per_template: int, rng: Random) -> list[ScenarioSpec]:
    names = sorted({spec.template_id for spec in pool})
    result = []
    for name in names:
        choices = sorted((spec for spec in pool if spec.template_id == name
                          and spec.fingerprint() not in seen), key=lambda item: item.fingerprint())
        if len(choices) < per_template:
            raise ValueError("random control candidate pool exhausted")
        result.extend(rng.sample(choices, per_template))
    return result


def _internal_holdout_ids(rows: tuple[TrainingRow, ...], templates: tuple[str, ...]) -> frozenset[str]:
    selected = []
    for name in templates:
        choices = [row for row in rows if row.spec.template_id == name]
        if not choices:
            raise ValueError(f"no initial training rows for {name}")
        chosen = max(choices, key=lambda row: (row.spec.actor_specs[0].longitudinal_gap_m,
                                                row.spec.fingerprint()))
        selected.append(str(chosen.scenario_id))
    return frozenset(selected)


def _covered_split(rows: tuple[TrainingRow, ...], holdout_ids: frozenset[str], seed: int,
                   patterns: tuple[str, ...]):
    for offset in range(100):
        split = group_split(rows, set(holdout_ids), seed + offset)
        if all(
            len({row.group_id for row in split.train if parameter_pattern(row.spec) == pattern}) >= 2
            and any(parameter_pattern(row.spec) == pattern for row in split.val)
            and any(parameter_pattern(row.spec) == pattern for row in split.test)
            for pattern in patterns
        ):
            return split
    raise ValueError("initial cohort cannot support independent train, validation and internal holdout groups")


def _frozen_conflict(spec: ScenarioSpec, frozen: tuple[TrainingRow, ...]) -> bool:
    return any(_near_duplicate(spec, row.spec) or _parameter_region(spec) == _parameter_region(row.spec)
               for row in frozen)


def validate_frozen_isolation(initial: tuple[TrainingRow, ...], frozen: tuple[TrainingRow, ...],
                              seed: int) -> None:
    frozen_ids = {str(row.scenario_id) for row in frozen}
    split = group_split((*initial, *frozen), frozen_ids, seed)
    if any(str(row.scenario_id) not in frozen_ids for row in split.test):
        raise ValueError("initial and frozen groups overlap by lineage, parameter region or public clip")


def prepare_acquisition_model(initial_rows: tuple[TrainingRow, ...], config: TrainConfig,
                              templates: tuple[str, ...]) -> tuple[ModelArtifact, frozenset[str]]:
    """Train the selection model using only the shared initial cohort.

    The internal holdout proves structural coverage; the frozen cohort is
    entirely absent until final evaluation.
    """
    if not templates or any(name not in {row.spec.template_id for row in initial_rows}
                            for name in templates):
        raise ValueError("initial cohort does not cover required templates")
    holdout = _internal_holdout_ids(initial_rows, templates)
    patterns = tuple(sorted({parameter_pattern(row.spec) for row in initial_rows
                             if row.spec.template_id in templates}))
    split = _covered_split(initial_rows, holdout, config.seed, patterns)
    model = train_risk_model(split, config)
    if {name for name in templates} - set(model.metrics["covered_templates"]):
        raise ValueError("initial cohort cannot cover all required templates")
    return model, holdout


def run_experiment(config: ExperimentConfig) -> ExperimentReport:
    if config.rounds < 1 or config.per_template < 1:
        raise ValueError("rounds and per-template budget must be positive")
    initial_ids = {row.spec.fingerprint() for row in config.initial_rows}
    frozen_ids = {row.spec.fingerprint() for row in config.frozen_rows}
    if not config.initial_rows or not config.frozen_rows:
        raise ValueError("initial and frozen cohorts are required")
    frozen_scenario_ids = {str(row.scenario_id) for row in config.frozen_rows}
    if {str(row.scenario_id) for row in config.initial_rows} & frozen_scenario_ids:
        raise ValueError("frozen scenario enters initial training cohort")
    if any(_near_duplicate(left.spec, right.spec)
           for left in config.initial_rows for right in config.frozen_rows):
        raise ValueError("initial and frozen cohorts contain near-duplicate scenarios")
    validate_frozen_isolation(config.initial_rows, config.frozen_rows, config.seed)
    holdout_ids = config.coverage_holdout_ids or _internal_holdout_ids(
        config.initial_rows, tuple(sorted({row.spec.template_id for row in config.initial_rows})))
    if not holdout_ids <= {str(row.scenario_id) for row in config.initial_rows}:
        raise ValueError("internal holdout must be part of the initial cohort")
    blocked = initial_ids | frozen_ids
    def eligible(spec: ScenarioSpec) -> bool:
        return spec.fingerprint() not in blocked and not _frozen_conflict(spec, config.frozen_rows)

    guided_pool = tuple(spec for spec in config.guided_pool if eligible(spec))
    random_pool = tuple(spec for spec in config.random_pool if eligible(spec))
    pools = [set(spec.fingerprint() for spec in pool)
             for pool in (guided_pool, random_pool)]
    if len(pools[0]) != len(guided_pool) or len(pools[1]) != len(random_pool):
        raise ValueError("candidate pools contain duplicate fingerprints")
    if pools[0] & pools[1]:
        raise ValueError("guided and random candidate pools overlap")
    distribution = (Counter(spec.template_id for spec in guided_pool),
                    Counter(spec.template_id for spec in random_pool))
    if distribution[0] != distribution[1]:
        raise ValueError("candidate pools have different template distributions")
    names = set(distribution[0])
    if not names:
        raise ValueError("candidate pools are empty")
    rng = Random(config.seed)
    histories: dict[str, list[RoundReport]] = {"guided": [], "random": []}
    artifacts: dict[str, list[dict[str, str]]] = {"guided": [], "random": []}
    rows = {"guided": list(config.initial_rows), "random": list(config.initial_rows)}
    models = {"guided": config.initial_model, "random": config.initial_model}
    seen = {"guided": set(initial_ids | frozen_ids), "random": set(initial_ids | frozen_ids)}
    selected_coords: dict[str, dict[str, list[tuple[float, ...]]]] = {
        arm: {name: [_coordinates(row.spec) for row in config.initial_rows
                     if row.spec.template_id == name] for name in names}
        for arm in ("guided", "random")
    }
    for round_number in range(1, config.rounds + 1):
        guided = select_candidates(models["guided"],
                                   (*guided_pool, *(row.spec for row in rows["guided"])), seen["guided"],
                                   config.per_template * len(names), required_templates=tuple(sorted(names)))
        random = _random_candidates(random_pool, seen["random"], config.per_template, rng)
        for arm, selection in (("guided", guided), ("random", random)):
            if len(selection) != config.per_template * len(names):
                raise ValueError("experiment arms have unequal budgets")
            version = models[arm].version
            observations = []
            diversity = []
            for spec in selection:
                coords = _coordinates(spec)
                prior = selected_coords[arm].setdefault(spec.template_id, [])
                diversity.append(_diversity(coords, prior))
                prior.append(coords)
                seen[arm].add(spec.fingerprint())
                observation = config.simulate(spec, arm, round_number)
                observations.append(observation)
                if observation.valid and observation.training_row is not None:
                    if (observation.training_row.spec.fingerprint() != spec.fingerprint()
                            or str(observation.training_row.scenario_id) in frozen_scenario_ids):
                        raise ValueError("simulation returned mismatched or frozen training evidence")
                    rows[arm].append(observation.training_row)
            valid = [item for item in observations if item.valid and item.min_ttc is not None]
            discoveries = sum(item.min_ttc < 1.5 or item.collision for item in valid)
            if config.train_config is not None and any(item.training_row is not None and item.valid
                                                       for item in observations):
                split = _covered_split(tuple(rows[arm]), holdout_ids, config.seed,
                                       tuple(getattr(config.initial_model, "covered_patterns", ())))
                models[arm] = train_risk_model(split, config.train_config)
                if config.on_model is not None:
                    artifacts[arm].append(config.on_model(arm, round_number, models[arm]))
            metrics = getattr(models[arm], "metrics", {}) if config.train_config is not None else {}
            sample_count = (metrics["train_count"] + metrics["validation_count"]
                            if {"train_count", "validation_count"} <= metrics.keys() else None)
            histories[arm].append(RoundReport(
                round=round_number, model_version=version,
                selected_fingerprints=tuple(spec.fingerprint() for spec in selection),
                run_ids=tuple(item.run_id for item in observations),
                simulations=len(selection), valid_count=len(valid), valid_rate=len(valid) / len(selection),
                discoveries=discoveries, collisions=sum(item.collision for item in valid),
                simulations_per_discovery=len(selection) / discoveries if discoveries else None,
                diversity=sum(diversity) / len(diversity),
                trained_model_version=models[arm].version if config.train_config is not None else None,
                validation_mae=metrics.get("validation_mae"),
                training_sample_count=sample_count,
                validation_low_ttc_recall=metrics.get("validation_low_ttc_recall"),
            ))
    model = config.initial_model
    return ExperimentReport(tuple(histories["guided"]), tuple(histories["random"]),
        tuple(str(row.run_id) for row in config.initial_rows),
        tuple(sorted({str(row.scenario_id) for row in config.frozen_rows})),
        config.seed, config.rounds, config.per_template, model.policy_version,
        model.metadrive_version, model.metadrive_sha, model.metrics_version,
        {arm: _frozen_mae(models[arm], config.frozen_rows) if config.train_config is not None else None
         for arm in ("guided", "random")},
        {arm: models[arm].version for arm in ("guided", "random")},
        {arm: tuple(artifacts[arm]) for arm in ("guided", "random")},
        tuple(sorted(holdout_ids)), config.initial_model_artifact, config.smoke)
