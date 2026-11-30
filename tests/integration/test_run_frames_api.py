import io
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from starlette.websockets import WebSocketDisconnect

from safety_platform.api.app import create_app
from safety_platform.jobs.worker import Worker
from safety_platform.storage.models import RunJob
from tests.factories import spec_data


def test_frames_are_run_scoped_and_retained_for_reconnect(tmp_path):
    app = create_app(tmp_path)
    platform = app.state.platform
    with TestClient(app) as client:
        scene = client.post("/api/scenarios", json=spec_data()).json()
        data = {"scenario_version_id": scene["id"]}
        visual = client.post("/api/runs", json={**data, "visualize": True}).json()
        run = f"/api/runs/{visual['id']}"
        headless = client.post("/api/runs", json=data).json()
        assert client.post("/api/runs", json={**data, "visualize": True}).status_code == 409
        for invalid in (headless["id"], str(uuid4()), "invalid"):
            with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect(f"/api/runs/{invalid}/frames"):
                pass
            assert exc.value.code == 1008
        worker = Worker(platform)
        orphan = tmp_path / "run-frames" / str(uuid4())
        orphan.mkdir(parents=True)
        (orphan / "latest.jpg").write_bytes(b"orphan")
        with client.websocket_connect(f"{run}/frames") as stream, ThreadPoolExecutor() as pool:
            execution = pool.submit(worker.run_once)
            first = stream.receive_bytes()
            assert Image.open(io.BytesIO(first)).size == (640, 360)
            assert stream.receive_bytes() != first
        assert execution.result(timeout=20)
        assert not orphan.exists()
        detail = client.get(run).json()
        assert detail["status"] == "completed" and detail["sim_time_s"] > 0
        latest_path = tmp_path / "run-frames" / visual["id"] / "latest.jpg"
        with client.websocket_connect(f"{run}/frames") as stream:
            assert stream.receive_bytes() == latest_path.read_bytes()
            with pytest.raises(WebSocketDisconnect) as exc:
                stream.receive_bytes()
            assert exc.value.code == 1000
            assert exc.value.reason == "terminal_frame"
        with platform.db.write_session() as session:
            job = session.get(RunJob, UUID(visual["id"]))
            job.finished_at = datetime.now(timezone.utc) - timedelta(minutes=2)
            session.commit()
        assert latest_path.exists()
        with client.websocket_connect(f"{run}/frames") as stream, pytest.raises(WebSocketDisconnect) as expired:
            stream.receive_bytes()
        assert expired.value.reason == ""
        assert worker.run_once()  # The unrelated headless run was still queued.
        assert not latest_path.exists()
        with client.websocket_connect(f"{run}/frames") as stream, pytest.raises(WebSocketDisconnect):
            stream.receive_bytes()
