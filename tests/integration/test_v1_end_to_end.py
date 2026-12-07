"""Independent first-release acceptance through public APIs and real ScenarioEnv runs."""

import io
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from safety_platform.api.app import create_app
from safety_platform.domain.registry import ScenarioRegistry
from safety_platform.domain.spec import ScenarioSpec
from safety_platform.domain.templates import BuiltinScenarioType
from safety_platform.jobs.worker import Worker
from safety_platform.sim.base_map import create_base_scene
from safety_platform.sim.policy import PolicyConfig
from safety_platform.sim.runner import run_bundle
from safety_platform.sim.trajectories import add_vehicle_track
from tests.factories import spec_data


class FourthType(BuiltinScenarioType):
    def validate(self, raw):
        spec = ScenarioSpec.model_validate(raw)
        assert spec.template_id == self.template_id
        return spec

    def build_native(self, spec, out_dir):
        scene = create_base_scene(spec)
        add_vehicle_track(scene, spec.actor_specs[0], spec, mode="steady")
        return scene

    def check_event(self, trajectory):
        return len(trajectory["position"]) >= 90


@pytest.mark.parametrize("template_id", ["cut_in", "test_fourth"])
def test_v1_native_visual_evidence_and_bidirectional_trace(tmp_path: Path, template_id: str):
    registry = ScenarioRegistry()
    registry.register(FourthType("test_fourth"))
    if template_id != "test_fourth":
        from safety_platform.domain.registry import DEFAULT_REGISTRY

        registry.register(DEFAULT_REGISTRY.get(template_id))
    app = create_app(tmp_path, registry=registry)
    with TestClient(app) as client:
        catalog = client.get("/api/templates").json()
        template = next(row for row in catalog if row["template_id"] == template_id)
        assert template["form_fields"] and template["json_schema"]
        requirement = client.post("/api/requirements", json={
            "code": f"V1-{template_id}", "title": "首版贯通验收", "source": "Task 10",
        }).json()
        spec = spec_data(template_id)
        scene_response = client.post("/api/scenarios", json=spec)
        assert scene_response.status_code == 201
        scene = scene_response.json()
        assert scene["spec"]["template_id"] == template_id
        assert client.post("/api/scenarios/links", json={
            "requirement_version_id": requirement["id"], "scenario_version_id": scene["id"],
        }).status_code == 201

        exported = client.get(f"/api/scenarios/{scene['scenario_id']}/versions/{scene['id']}/export")
        assert exported.status_code == 200
        bundle = tmp_path / "independent-bundle"
        with ZipFile(io.BytesIO(exported.content)) as archive:
            archive.extractall(bundle)
        if template_id == "test_fourth":
            # The test-only type is intentionally unavailable to the public CLI.
            independent = run_bundle(bundle, PolicyConfig(), spec["seed"], registry=registry)
            assert independent.status == "completed" and independent.valid
        else:
            replay = subprocess.run(
                [sys.executable, "-m", "safety_platform.cli", "run-bundle", str(bundle)],
                capture_output=True, text=True, timeout=40,
                env={**os.environ, "SAFETY_PLATFORM_VAR": str(tmp_path / "independent-var")},
            )
            assert replay.returncode == 0, replay.stderr[-2000:]
            assert json.loads(replay.stdout)["status"] == "completed"

        queued = client.post("/api/runs", json={
            "scenario_version_id": scene["id"], "visualize": True,
        }).json()
        run_url = f"/api/runs/{queued['id']}"
        with client.websocket_connect(f"{run_url}/frames") as stream, ThreadPoolExecutor() as pool:
            work = pool.submit(Worker(app.state.platform).run_once)
            first = stream.receive_bytes()
            second = stream.receive_bytes()
            assert first != second
            assert Image.open(io.BytesIO(first)).size == (640, 360)
            assert work.result(timeout=30)
        detail = client.get(run_url).json()
        assert detail["status"] == "completed" and detail["valid"] is True
        assert detail["event_occurred"] is True
        assert detail["min_ttc"] is not None and detail["collision"] is not None
        assert detail["trajectory_sha256"] and detail["label"]["value"] in {"safe", "unsafe"}
        assert client.get(f"{run_url}/trajectory").json()["steps"]
        req_trace = client.get(f"/api/trace/requirements/{requirement['requirement_id']}").json()
        scene_trace = client.get(f"/api/trace/scenarios/{scene['scenario_id']}").json()
        assert req_trace["links"][0]["verification_status"] == "verified"
        assert req_trace["runs"][0]["run_id"] == queued["id"]
        assert scene_trace["requirements"][0]["requirement_id"] == requirement["requirement_id"]
        assert scene_trace["runs"][0]["run_id"] == queued["id"]
