import io
import pickle
from zipfile import ZipFile

from fastapi.testclient import TestClient

from safety_platform.api.app import create_app
from safety_platform.domain.registry import ScenarioRegistry
from safety_platform.domain.spec import ScenarioSpec
from safety_platform.domain.templates import BuiltinScenarioType
from safety_platform.jobs.worker import Worker
from safety_platform.sim.base_map import create_base_scene
from safety_platform.sim.trajectories import add_vehicle_track
from metadrive.scenario.scenario_description import ScenarioDescription as SD
from tests.factories import spec_data


def test_requirement_to_run_trace_api(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        req = client.post("/api/requirements", json={"code": "SR-1", "title": "Safe cut-in"}).json()
        scene = client.post("/api/scenarios", json=spec_data()).json()
        link = client.post("/api/scenarios/links", json={
            "requirement_version_id": req["id"], "scenario_version_id": scene["id"],
        })
        assert link.status_code == 201
        response = client.post("/api/runs", json={"scenario_version_id": scene["id"]})
        assert response.status_code == 202
        run = response.json()
        assert run["status"] == "queued" and run["min_ttc"] is None
        assert Worker(app.state.platform).run_once()
        path = f"/api/runs/{run['id']}"
        detail = client.get(path).json()
        assert detail["status"] == "completed" and detail["sim_time_s"] > 0
        assert detail["scenario_id"] == scene["scenario_id"]
        assert detail["scenario_version"] == scene["version"]
        assert client.get(f"{path}/trajectory").json()["steps"]
        trace = client.get(f"/api/trace/requirements/{req['requirement_id']}").json()
        assert trace["runs"][0]["run_id"] == run["id"]
        assert trace["runs"][0]["min_ttc"] == detail["min_ttc"]
        assert trace["labels"][0]["run_id"] == run["id"]
        label = client.post("/api/labels", json={
            "run_id": run["id"], "value": "unsafe", "operator": "reviewer", "reason": "Review",
        }).json()
        assert label["revision"] == 2 and label["manual_reason"] == "Review"
        assert client.get("/api/runs", params={"limit": 1, "label": "unsafe"}).json()["items"][0]["id"] == run["id"]
        filtered = client.get("/api/runs", params={
            "requirement_id": req["requirement_id"], "scenario_id": scene["scenario_id"],
            "scenario_version_id": scene["id"], "status": "completed",
        }).json()["items"]
        assert [item["id"] for item in filtered] == [run["id"]]
        assert client.get("/api/runs", params={"offset": 1, "limit": 1}).json()["items"] == []
        assert client.patch(f"/api/requirements/{req['requirement_id']}", json={"title": "Updated"}).json()["version"] == 2
        assert client.get(f"/api/trace/scenarios/{scene['scenario_id']}").json()["links"][0]["status"] == "stale"
        assert client.delete(f"/api/requirements/{req['requirement_id']}").status_code == 204
        assert client.get("/api/requirements").json()["items"] == []
        (tmp_path / "runs" / run["id"] / "trajectory.json").write_bytes(b"[]")
        damaged = client.get(f"{path}/trajectory")
        assert damaged.status_code == 409 and damaged.json()["error"]["code"] == "evidence_integrity"


def test_trace_verification_requires_a_new_run_and_an_intact_trajectory(tmp_path):
    app = create_app(tmp_path)
    worker = Worker(app.state.platform)
    with TestClient(app) as client:
        req = client.post("/api/requirements", json={"code": "RETEST-1", "title": "Initial requirement"}).json()
        scene = client.post("/api/scenarios", json=spec_data()).json()
        paths = (f"/api/trace/requirements/{req['requirement_id']}",
                 f"/api/trace/scenarios/{scene['scenario_id']}")

        def link(version):
            response = client.post("/api/scenarios/links", json={
                "requirement_version_id": version["id"], "scenario_version_id": scene["id"],
            })
            assert response.status_code == 201
            return response.json()["id"]

        def enqueue():
            response = client.post("/api/runs", json={"scenario_version_id": scene["id"]})
            assert response.status_code == 202
            return response.json()["run_id"]

        def assert_statuses(expected):
            for path in paths:
                response = client.get(path)
                assert response.status_code == 200
                assert {row["id"]: row.get("verification_status")
                        for row in response.json()["links"]} == expected

        old_link = link(req)
        enqueue()
        assert worker.run_once()
        assert_statuses({old_link: "verified"})

        revised = client.patch(f"/api/requirements/{req['requirement_id']}", json={"title": "Revised"}).json()
        enqueue()  # A run queued before the new link is not a retest of that link.
        new_link = link(revised)
        assert worker.run_once()
        assert_statuses({old_link: "pending", new_link: "pending"})

        retest = enqueue()
        assert worker.run_once()
        assert_statuses({old_link: "pending", new_link: "verified"})

        trajectory = tmp_path / "runs" / retest / "trajectory.json"
        intact = trajectory.read_bytes()
        trajectory.write_bytes(b"[]")
        assert_statuses({old_link: "pending", new_link: "unavailable"})
        trajectory.unlink()
        assert_statuses({old_link: "pending", new_link: "unavailable"})
        trajectory.write_bytes(intact)
        assert_statuses({old_link: "pending", new_link: "verified"})


def test_no_public_pickle_import(tmp_path, monkeypatch):
    with TestClient(create_app(tmp_path)) as client:
        scene = client.post("/api/scenarios", json=spec_data()).json()
        response = client.get(f"/api/scenarios/{scene['scenario_id']}/versions/{scene['id']}/export")
        assert response.status_code == 200
        native = response.content
        with ZipFile(io.BytesIO(native)) as archive:
            assert {"manifest.json", "scenario_spec.json"} <= set(archive.namelist())
            assert b"safety-platform run-bundle" in archive.comment

        def forbidden(*args, **kwargs):
            raise AssertionError("upload must never deserialize a pickle")

        monkeypatch.setattr(pickle, "load", forbidden)
        monkeypatch.setattr(pickle, "loads", forbidden)
        import_url = "/api/scenarios/import"
        headers = {"Content-Type": "application/zip"}
        invalid = client.post(import_url, content=b"\x80\x04N.", headers=headers)
        assert invalid.status_code == 422 and invalid.json()["error"]["code"] == "invalid_bundle"
        with ZipFile(io.BytesIO(native)) as archive:
            unsafe = io.BytesIO()
            with ZipFile(unsafe, "w") as output:
                for name in archive.namelist():
                    output.writestr(name, archive.read(name))
                output.writestr("../outside", b"unsafe")
        assert client.post(import_url, content=unsafe.getvalue(), headers=headers).status_code == 422
        assert client.post(import_url, content=b"x" * (8 * 1024 * 1024 + 1), headers=headers).status_code == 413
        # Replace the opaque native payload. Import must generate fresh native bytes.
        with ZipFile(io.BytesIO(native)) as archive:
            repacked = io.BytesIO()
            with ZipFile(repacked, "w") as output:
                for name in archive.namelist():
                    output.writestr(name, b"never load" if name.endswith(".pkl") else archive.read(name))
        imported = client.post(import_url, content=repacked.getvalue(), headers=headers)
        assert imported.status_code == 201
        assert imported.json()["id"] != scene["id"]
        assert imported.json()["fingerprint"] == scene["fingerprint"]


def test_registered_fourth_type_through_api(tmp_path):
    class FourthType(BuiltinScenarioType):
        def validate(self, raw):
            return ScenarioSpec.model_validate(raw)

        def build_native(self, spec, out_dir):
            scene = create_base_scene(spec)
            add_vehicle_track(scene, spec.actor_specs[0], spec, mode="steady")
            return scene

        def check_event(self, trajectory):
            return len(trajectory["position"]) >= 100

    registry = ScenarioRegistry()
    registry.register(FourthType("test_fourth"))
    app = create_app(tmp_path, registry=registry)
    with TestClient(app) as client:
        template, = client.get("/api/templates").json()
        assert template["template_id"] == "test_fourth"
        assert template["json_schema"] and template["form_fields"]
        assert client.post("/api/scenarios", json=spec_data()).status_code == 422
        response = client.post("/api/scenarios", json=spec_data("test_fourth"))
        assert response.status_code == 201
        scene = response.json()
        version_path = f"/api/scenarios/{scene['scenario_id']}/versions"
        new = client.post(version_path, json=spec_data("test_fourth", seed=43)).json()
        assert new["version"] == 2
        assert [item["id"] for item in client.get(version_path).json()["items"]] == [new["id"], scene["id"]]
        listed = client.get("/api/scenarios", params={"template_id": "test_fourth"}).json()["items"]
        assert listed[0]["id"] == new["id"]
        run_id = client.post("/api/runs", json={"scenario_version_id": scene["id"]}).json()["id"]
        assert Worker(app.state.platform).run_once()
        assert client.get(f"/api/runs/{run_id}").json()["valid"] is True
        download = client.get(f"{version_path}/{scene['id']}/export")
        imported = client.post("/api/scenarios/import", content=download.content,
                               headers={"Content-Type": "application/zip"})
        assert imported.json()["template_id"] == "test_fourth"


def test_exported_scene_with_unicode_filename_can_be_reimported(tmp_path):
    class LocalizedType(BuiltinScenarioType):
        def validate(self, raw):
            return ScenarioSpec.model_validate(raw)

        def build_native(self, spec, out_dir):
            scene = create_base_scene(spec)
            add_vehicle_track(scene, spec.actor_specs[0], spec, mode="steady")
            scene[SD.ID] = "交叉路口测试"
            scene[SD.METADATA]["scenario_id"] = scene[SD.ID]
            return scene

        def check_event(self, trajectory):
            return len(trajectory["position"]) >= 100

    registry = ScenarioRegistry()
    registry.register(LocalizedType("test_localized"))
    with TestClient(create_app(tmp_path, registry=registry)) as client:
        created = client.post("/api/scenarios", json=spec_data("test_localized"))
        assert created.status_code == 201
        scene = created.json()
        exported = client.get(
            f"/api/scenarios/{scene['scenario_id']}/versions/{scene['id']}/export"
        )
        assert exported.status_code == 200
        with ZipFile(io.BytesIO(exported.content)) as archive:
            assert any("交叉路口测试" in name for name in archive.namelist())
        imported = client.post("/api/scenarios/import", content=exported.content,
                               headers={"Content-Type": "application/zip"})
        assert imported.status_code == 201
        assert imported.json()["fingerprint"] == scene["fingerprint"]
