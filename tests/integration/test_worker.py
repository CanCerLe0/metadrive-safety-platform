from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient

from safety_platform.api.app import create_app
from safety_platform.jobs.worker import Worker
from tests.factories import spec_data


def test_stop_and_recover_run(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    platform = app.state.platform
    with TestClient(app) as client:
        scene = client.post("/api/scenarios", json=spec_data()).json()

        def enqueue():
            result = client.post("/api/runs", json={"scenario_version_id": scene["id"]})
            assert result.status_code == 202
            return f"/api/runs/{result.json()['id']}"

        queued = enqueue()
        assert client.post(f"{queued}/stop").json()["status"] == "stopped"
        assert not Worker(platform).run_once()

        active = enqueue()
        started, proceed = Event(), Event()
        from safety_platform.jobs import worker
        original = worker.run_bundle

        def blocked(*args, **kwargs):
            started.set()
            assert proceed.wait(10)
            return original(*args, **kwargs)

        monkeypatch.setattr(worker, "run_bundle", blocked)
        with ThreadPoolExecutor() as pool:
            execution = pool.submit(Worker(platform).run_once)
            assert started.wait(10)
            try:
                assert not Worker(platform).run_once()
                assert client.get(active).json()["status"] == "running"
                assert client.post(f"{active}/stop").json()["stop_requested"]
            finally:
                proceed.set()
            assert execution.result(timeout=20)
        assert client.get(active).json()["status"] == "stopped"

        interrupted = enqueue()

        def crash(*args, **kwargs):
            raise SystemExit(9)

        monkeypatch.setattr(worker, "run_bundle", crash)
        with pytest.raises(SystemExit, match="9"):
            Worker(platform).run_once()
        assert client.get(interrupted).json()["status"] == "running"
        assert not Worker(platform).run_once()
        assert client.get(interrupted).json()["status"] == "failed"


def test_stop_requested_between_replay_and_evidence_commit(tmp_path, monkeypatch):
    from safety_platform.jobs import worker

    app = create_app(tmp_path)
    platform = app.state.platform
    replay = worker.run_bundle
    with TestClient(app) as client:
        scene = client.post("/api/scenarios", json=spec_data()).json()
        run = client.post("/api/runs", json={"scenario_version_id": scene["id"]}).json()
        path = f"/api/runs/{run['id']}"

        def stop_before_save(*args, **kwargs):
            outcome = replay(*args, **kwargs)
            assert outcome.status == "completed"
            assert client.post(f"{path}/stop").json()["stop_requested"]
            return outcome

        monkeypatch.setattr(worker, "run_bundle", stop_before_save)
        assert Worker(platform).run_once()
        detail = client.get(path).json()
        assert detail["status"] == "stopped" and detail["min_ttc"] is None
        assert not (tmp_path / "runs" / run["id"]).exists()
