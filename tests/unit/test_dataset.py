from uuid import uuid4

import pytest

from safety_platform.domain.spec import ScenarioSpec
from safety_platform.ml.dataset import RecordedRun, build_training_rows, group_split
from tests.factories import spec_data


def record(*, scenario_id=None, seed=1, gap=25.0, speed=12.0, ttc=4.0,
           template="cut_in", valid=True, status="completed", clip=None):
    raw = spec_data(template, seed=seed, actor_specs__0__longitudinal_gap_m=gap,
                    ego_spec__speed_mps=speed)
    return RecordedRun(
        run_id=uuid4(), scenario_id=scenario_id or uuid4(), scenario_version_id=uuid4(),
        spec=ScenarioSpec.model_validate(raw), status=status, valid=valid,
        min_ttc=ttc, collision=False, source="public_replay" if clip else "generated",
        public_clip_id=clip, policy_version="rule-1", metadrive_sha="locked-sha",
        metadrive_version="0.4.3",
        metrics_version="1.0", manifest_sha256="a" * 64,
        trajectory_sha256="b" * 64, trajectory_path="/recorded/trajectory.json",
    )


def test_group_split_has_no_overlap():
    family = uuid4()
    runs = [
        record(scenario_id=family, seed=1, gap=25.0),
        record(scenario_id=family, seed=2, gap=45.0),
        record(seed=1, gap=25.2),
        record(seed=3, gap=58.0),
        record(seed=4, gap=72.0),
        record(seed=5, gap=35.0, template="front_brake"),
    ]
    rows = build_training_rows(runs)
    split = group_split(rows, {str(family)}, seed=123)
    train_groups = {row.group_id for row in split.train}
    val_groups = {row.group_id for row in split.val}
    test_groups = {row.group_id for row in split.test}
    assert train_groups.isdisjoint(test_groups)
    assert val_groups.isdisjoint(test_groups)
    assert train_groups.isdisjoint(val_groups)
    assert {str(row.run_id) for row in split.test} >= {str(runs[0].run_id), str(runs[1].run_id), str(runs[2].run_id)}
    assert split == group_split(rows, {str(family)}, seed=123)


def test_no_post_run_feature_leakage():
    rows = build_training_rows([record(seed=7, ttc=0.0)])
    feature_names = set(rows[0].features)
    assert not {"seed", "trajectory", "collision", "min_ttc"} & feature_names
    assert rows[0].min_ttc == 0.0
    assert rows[0].seed == 7
    assert rows[0].trajectory_sha256 == "b" * 64


def test_only_valid_native_runs_become_training_rows():
    rows = build_training_rows([record(), record(valid=False), record(status="stopped")])
    assert len(rows) == 1
    assert rows[0].source == "generated"
    assert rows[0].policy_version == "rule-1"
    assert rows[0].metadrive_sha == "locked-sha"
    assert rows[0].metadrive_version == "0.4.3"
    assert rows[0].manifest_sha256 == "a" * 64


def test_frozen_scenario_must_exist():
    with pytest.raises(ValueError, match="frozen"):
        group_split(build_training_rows([record()]), {str(uuid4())}, seed=1)


def test_near_duplicate_across_region_boundary_stays_in_frozen_group():
    frozen = record(seed=2, gap=29.9)
    near = record(seed=2, gap=30.1)
    other = [record(seed=i, gap=gap) for i, gap in ((3, 45.0), (4, 58.0), (5, 72.0))]
    split = group_split(build_training_rows([frozen, near, *other]),
                        {str(frozen.scenario_id)}, seed=1)
    assert near.run_id in {row.run_id for row in split.test}


def test_same_parameters_with_different_seeds_stay_in_frozen_group():
    frozen = record(seed=21, gap=29.9)
    near = record(seed=22, gap=30.1)
    others = [record(seed=30 + index, gap=45.0 + 10 * index)
              for index in range(3)]
    split = group_split(build_training_rows([frozen, near, *others]),
                        {str(frozen.scenario_id)}, seed=7)
    assert near.run_id in {row.run_id for row in split.test}
    assert {row.group_id for row in split.test}.isdisjoint(
        {row.group_id for row in (*split.train, *split.val)}
    )
