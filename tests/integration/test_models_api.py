from fastapi.testclient import TestClient
from uuid import UUID

from safety_platform.api.app import create_app
from safety_platform.jobs.worker import Worker
from safety_platform.storage.models import ModelTrainingJob
from tests.factories import spec_data


def test_models_api_queues_and_reports_training(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        scene_ids = []
        run_ids = []
        for index, gap in enumerate((25.0, 35.0, 45.0, 55.0, 65.0)):
            response = client.post("/api/scenarios", json=spec_data(
                seed=42 + index, actor_specs__0__longitudinal_gap_m=gap,
            ))
            assert response.status_code == 201
            scene = response.json()
            scene_ids.append(scene["scenario_id"])
            run = client.post("/api/runs", json={"scenario_version_id": scene["id"]})
            assert run.status_code == 202
            run_ids.append(run.json()["id"])
            assert Worker(app.state.platform).run_once()
            assert client.get(f"/api/runs/{run.json()['id']}").json()["valid"] is True

        queued = client.post("/api/models/train", json={
            "frozen_scenario_ids": [scene_ids[-1]], "seed": 11,
            "training_run_ids": run_ids[:3],  # Shared initial + guided; run 4 is random control.
            "max_iter_candidates": [20],
        })
        assert queued.status_code == 202
        model_id = queued.json()["id"]
        assert queued.json()["status"] == "queued"
        archived = app.state.platform.models.get(UUID(model_id))
        assert set(archived.training_run_ids_json) == set(run_ids[:3])
        assert run_ids[3] not in archived.run_ids_json
        assert set(archived.run_ids_json) == set(run_ids[:3] + run_ids[-1:])
        assert Worker(app.state.platform).run_once()
        detail = client.get(f"/api/models/{model_id}")
        assert detail.status_code == 200
        body = detail.json()
        assert body["status"] == "completed"
        assert body["metrics"]["train_count"] > 0
        assert body["metrics"]["test_count"] == 1
        assert body["metrics"]["train_count"] + body["metrics"]["validation_count"] == 3
        assert "validation_mae" in body["metrics"]
        assert "test_mae" not in body["metrics"]
        assert body["artifact_sha256"]
        assert body["coverage_rule_version"] == "grouped-train2-val1-frozen1-v1"
        assert client.get("/api/models/not-a-uuid").status_code == 422

        legacy = client.post("/api/models/train", json={
            "frozen_scenario_ids": [scene_ids[-1]], "training_run_ids": run_ids[:3],
            "max_iter_candidates": [20],
        }).json()
        with app.state.platform.db.write_session() as session:
            job = session.get(ModelTrainingJob, UUID(legacy["id"]))
            job.training_run_ids_json = []  # Emulate a queued job from before the cohort migration.
            session.commit()
        assert Worker(app.state.platform).run_once()
        assert client.get(f"/api/models/{legacy['id']}").json()["status"] == "failed"
