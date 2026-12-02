"""Deterministic, coverage-gated acquisition with fixed Task 9 weights."""

from __future__ import annotations

from collections import defaultdict
from math import dist, sqrt
from typing import Sequence

from safety_platform.domain.registry import DEFAULT_REGISTRY
from safety_platform.domain.spec import ScenarioSpec
from safety_platform.ml.model import ModelArtifact, predict_risk


SCORE_WEIGHTS = (0.5, 0.3, 0.2)


def _value(spec: ScenarioSpec, path: str) -> float:
    value = spec.model_dump()
    for key in path.split("."):
        value = value[int(key)] if isinstance(value, (list, tuple)) else value[key]
    return float(value)


def _coordinates(spec: ScenarioSpec) -> tuple[float, ...]:
    template = DEFAULT_REGISTRY.get(spec.template_id, spec.template_version)
    return tuple(max(0.0, min(1.0, (_value(spec, field["path"]) - field["minimum"])
                               / (field["maximum"] - field["minimum"])))
                 for field in template.form_fields
                 if field["editable"] and field["path"] != "seed"
                 and isinstance(field["minimum"], (int, float))
                 and isinstance(field["maximum"], (int, float))
                 and field["maximum"] > field["minimum"])


def _diversity(point: tuple[float, ...], references: list[tuple[float, ...]]) -> float:
    if not references:
        return 1.0
    if not point:
        return 0.0
    return min(1.0, min(dist(point, other) / sqrt(len(point)) for other in references))


def select_candidates(model: ModelArtifact, pool: Sequence[ScenarioSpec], seen_ids: set[str],
                      n: int, *, required_templates: tuple[str, ...] | None = None) -> list[ScenarioSpec]:
    """Select equal template quotas; IDs are scenario fingerprints.

    Entries already seen in ``pool`` establish diversity references. Callers
    should include their previously evaluated specs in the pool when available.
    """
    if n < 0:
        raise ValueError("selection budget must be nonnegative")
    if n == 0:
        return []
    unique = {spec.fingerprint(): spec for spec in pool}
    seen = {fingerprint for fingerprint in unique if fingerprint in seen_ids}
    available: dict[str, list[tuple[str, ScenarioSpec, tuple[float, ...], float]]] = defaultdict(list)
    references: dict[str, list[tuple[float, ...]]] = defaultdict(list)
    for fingerprint, spec in sorted(unique.items()):
        coords = _coordinates(spec)
        if fingerprint in seen:
            references[spec.template_id].append(coords)
            continue
        result = predict_risk(model, spec)
        if result.status != "ready" or result.mean_ttc_s is None or result.std_ttc_s is None:
            continue
        risk = max(0.0, min(1.0, 1 - result.mean_ttc_s / 10))
        uncertainty = max(0.0, min(1.0, result.std_ttc_s / 3))
        available[spec.template_id].append((fingerprint, spec, coords,
                                            SCORE_WEIGHTS[0] * risk + SCORE_WEIGHTS[1] * uncertainty))
    if not available:
        raise ValueError("no candidates have model coverage; sampling and retraining are required")
    templates = sorted(available) if required_templates is None else sorted(set(required_templates))
    if not templates or any(name not in available for name in templates):
        raise ValueError("model coverage is missing a required template")
    if required_templates is not None and set(available) - set(templates):
        raise ValueError("candidate pool contains templates outside fixed quotas")
    quota = {name: n // len(templates) + (index < n % len(templates))
             for index, name in enumerate(templates)}
    if any(len(available[name]) < quota[name] for name in templates):
        raise ValueError("insufficient distinct covered candidates for template quotas")
    selected: list[ScenarioSpec] = []
    for name in templates:
        candidates = available[name]
        for _ in range(quota[name]):
            best = max(candidates, key=lambda item: (
                item[3] + SCORE_WEIGHTS[2] * _diversity(item[2], references[name]),
                item[0],
            ))
            selected.append(best[1])
            references[name].append(best[2])
            candidates.remove(best)
    return selected
