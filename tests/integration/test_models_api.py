from fastapi.testclient import TestClient

from safety_platform.api.app import create_app
from safety_platform.jobs.worker import Worker
from tests.factories import spec_data


def test_models_api_queues_and_reports_training(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        scene_ids = []
        for index, gap in enumerate((25.0, 35.0, 45.0, 55.0, 65.0)):
            response = client.post("/api/scenarios", json=spec_data(
                seed=42 + index, actor_specs__0__longitudinal_gap_m=gap,
            ))
            assert response.status_code == 201
            scene = response.json()
            scene_ids.append(scene["scenario_id"])
            run = client.post("/api/runs", json={"scenario_version_id": scene["id"]})
            assert run.status_code == 202
            assert Worker(app.state.platform).run_once()
            assert client.get(f"/api/runs/{run.json()['id']}").json()["valid"] is True

        queued = client.post("/api/models/train", json={
            "frozen_scenario_ids": [scene_ids[-1]], "seed": 11,
            "max_iter_candidates": [20],
        })
        assert queued.status_code == 202
        model_id = queued.json()["id"]
        assert queued.json()["status"] == "queued"
        assert Worker(app.state.platform).run_once()
        detail = client.get(f"/api/models/{model_id}")
        assert detail.status_code == 200
        body = detail.json()
        assert body["status"] == "completed"
        assert body["metrics"]["train_count"] > 0
        assert body["metrics"]["test_count"] == 1
        assert "validation_mae" in body["metrics"]
        assert "test_mae" not in body["metrics"]
        assert body["artifact_sha256"]
        assert client.get("/api/models/not-a-uuid").status_code == 422
