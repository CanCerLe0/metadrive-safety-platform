"""Pre-run features and leakage-safe groups for archived ScenarioEnv runs."""

from __future__ import annotations

from dataclasses import dataclass
from random import Random
from typing import Mapping, Sequence
from uuid import UUID

from safety_platform.domain.spec import ScenarioSpec


@dataclass(frozen=True)
class RecordedRun:
    run_id: UUID
    scenario_id: UUID
    scenario_version_id: UUID
    spec: ScenarioSpec
    status: str
    valid: bool
    min_ttc: float
    collision: bool
    source: str
    public_clip_id: str | None
    policy_version: str
    metadrive_version: str
    metadrive_sha: str
    metrics_version: str
    manifest_sha256: str
    trajectory_sha256: str
    trajectory_path: str


@dataclass(frozen=True)
class TrainingRow:
    run_id: UUID
    scenario_id: UUID
    scenario_version_id: UUID
    spec: ScenarioSpec
    features: Mapping[str, float | int | str]
    min_ttc: float
    collision: bool
    seed: int
    source: str
    public_clip_id: str | None
    policy_version: str
    metadrive_version: str
    metadrive_sha: str
    metrics_version: str
    manifest_sha256: str
    trajectory_sha256: str
    trajectory_path: str
    group_id: str = ""


@dataclass(frozen=True)
class TrainValTest:
    train: tuple[TrainingRow, ...]
    val: tuple[TrainingRow, ...]
    test: tuple[TrainingRow, ...]


def pre_run_features(spec: ScenarioSpec) -> dict[str, float | int | str]:
    """Only data fixed before the simulator starts; seed is audit metadata."""
    result: dict[str, float | int | str] = {
        "template_id": spec.template_id, "template_version": spec.template_version,
        "lane_count": spec.map_spec.lane_count,
        "lane_width_m": spec.map_spec.lane_width_m,
        "duration_s": spec.map_spec.duration_s,
        "ego_lane_index": spec.ego_spec.lane_index,
        "ego_speed_mps": spec.ego_spec.speed_mps,
        "actor_count": len(spec.actor_specs),
        "event_start_s": spec.event_spec.start_s,
        "event_duration_s": spec.event_spec.duration_s,
    }
    if spec.event_spec.target_lane_index is not None:
        result["target_lane_index"] = spec.event_spec.target_lane_index
    if spec.event_spec.deceleration_mps2 is not None:
        result["deceleration_mps2"] = spec.event_spec.deceleration_mps2
    for index, actor in enumerate(spec.actor_specs):
        result[f"actor_{index}_lane_index"] = actor.lane_index
        result[f"actor_{index}_speed_mps"] = actor.speed_mps
        result[f"actor_{index}_gap_m"] = actor.longitudinal_gap_m
    return result


def parameter_pattern(spec: ScenarioSpec) -> str:
    """Structural mode; new actor layouts and event types need their own samples."""
    event = spec.event_spec
    return (f"{spec.template_id}@{spec.template_version}:actors={len(spec.actor_specs)}:"
            f"lanes={spec.map_spec.lane_count}:target={event.target_lane_index is not None}:"
            f"brake={event.deceleration_mps2 is not None}")


def _parameter_region(spec: ScenarioSpec) -> tuple:
    # Coarse cells place near-identical parameter variants together. The seed
    # is included in the cell identity, never in model input.
    return (
        parameter_pattern(spec),
        int(spec.ego_spec.speed_mps // 2),
        tuple((int(actor.speed_mps // 2), int(actor.longitudinal_gap_m // 10), actor.lane_index)
              for actor in spec.actor_specs),
        int(spec.event_spec.start_s), int(spec.event_spec.duration_s),
        None if spec.event_spec.deceleration_mps2 is None else int(spec.event_spec.deceleration_mps2),
    )


def _near_duplicate(left: ScenarioSpec, right: ScenarioSpec) -> bool:
    if parameter_pattern(left) != parameter_pattern(right) or left.seed != right.seed:
        return False
    if (left.map_spec.lane_width_m != right.map_spec.lane_width_m
            or left.map_spec.duration_s != right.map_spec.duration_s
            or left.ego_spec.lane_index != right.ego_spec.lane_index):
        return False
    if abs(left.ego_spec.speed_mps - right.ego_spec.speed_mps) > 0.5:
        return False
    if (abs(left.event_spec.start_s - right.event_spec.start_s) > 0.25
            or abs(left.event_spec.duration_s - right.event_spec.duration_s) > 0.25):
        return False
    if left.event_spec.target_lane_index != right.event_spec.target_lane_index:
        return False
    if left.event_spec.deceleration_mps2 is not None and (
        abs(left.event_spec.deceleration_mps2 - right.event_spec.deceleration_mps2) > 0.5
    ):
        return False
    return all(
        a.lane_index == b.lane_index and abs(a.speed_mps - b.speed_mps) <= 0.5
        and abs(a.longitudinal_gap_m - b.longitudinal_gap_m) <= 2.0
        for a, b in zip(left.actor_specs, right.actor_specs)
    )


def build_training_rows(runs: Sequence[RecordedRun]) -> list[TrainingRow]:
    rows = []
    for run in runs:
        if run.status != "completed" or not run.valid:
            continue
        if not 0 <= run.min_ttc <= 10:
            continue
        if not run.manifest_sha256 or not run.trajectory_sha256 or not run.trajectory_path:
            continue
        rows.append(TrainingRow(
            run_id=run.run_id, scenario_id=run.scenario_id,
            scenario_version_id=run.scenario_version_id, spec=run.spec,
            features=pre_run_features(run.spec), min_ttc=run.min_ttc,
            collision=run.collision, seed=run.spec.seed, source=run.source,
            public_clip_id=run.public_clip_id, policy_version=run.policy_version,
            metadrive_version=run.metadrive_version,
            metadrive_sha=run.metadrive_sha, metrics_version=run.metrics_version,
            manifest_sha256=run.manifest_sha256, trajectory_sha256=run.trajectory_sha256,
            trajectory_path=run.trajectory_path,
        ))
    return rows


def group_split(rows: Sequence[TrainingRow], frozen_scenario_ids: set[str], seed: int) -> TrainValTest:
    """Union scenario lineages, public clips, and seed-matched parameter cells."""
    if not rows:
        raise ValueError("no valid training runs")
    frozen = {str(item) for item in frozen_scenario_ids}
    observed = {str(row.scenario_id) for row in rows}
    if not frozen <= observed:
        raise ValueError("frozen scenario IDs must have valid runs")
    parents = list(range(len(rows)))

    def root(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(a: int, b: int) -> None:
        parents[root(b)] = root(a)

    seen: dict[tuple, int] = {}
    near_candidates: dict[tuple[str, int], list[int]] = {}
    for index, row in enumerate(rows):
        keys = [("scenario", str(row.scenario_id)),
                ("region_seed", _parameter_region(row.spec), row.seed)]
        if row.public_clip_id is not None:
            keys.append(("public_clip", row.public_clip_id))
        for key in keys:
            if key in seen:
                union(index, seen[key])
            else:
                seen[key] = index
        near_key = (parameter_pattern(row.spec), row.seed)
        for prior in near_candidates.get(near_key, []):
            if _near_duplicate(row.spec, rows[prior].spec):
                union(index, prior)
        near_candidates.setdefault(near_key, []).append(index)

    groups: dict[int, list[int]] = {}
    for index in range(len(rows)):
        groups.setdefault(root(index), []).append(index)
    group_names = {member: min(str(rows[index].run_id) for index in indices)
                   for indices in groups.values() for member in indices}
    frozen_roots = {root(index) for index, row in enumerate(rows) if str(row.scenario_id) in frozen}
    available = sorted(set(groups) - frozen_roots, key=lambda item: group_names[groups[item][0]])
    Random(seed).shuffle(available)
    if len(available) < 2:
        raise ValueError("at least two non-frozen groups are required for train and validation")
    val_count = max(1, round(len(available) * 0.2))
    val_roots = set(available[:val_count])
    from dataclasses import replace
    train, val, test = [], [], []
    for index, row in enumerate(rows):
        group = root(index)
        destination = test if group in frozen_roots else val if group in val_roots else train
        destination.append(replace(row, group_id=group_names[index]))
    return TrainValTest(tuple(train), tuple(val), tuple(test))
