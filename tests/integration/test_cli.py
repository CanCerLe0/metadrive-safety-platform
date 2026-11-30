import io
import os
import subprocess
import sys
from zipfile import ZipFile

from fastapi.testclient import TestClient

from safety_platform.api.app import create_app
from tests.factories import spec_data


def test_trusted_bundle_replay_does_not_open_service_database(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        scene = client.post("/api/scenarios", json=spec_data()).json()
        response = client.get(
            f"/api/scenarios/{scene['scenario_id']}/versions/{scene['id']}/export"
        )
        assert response.status_code == 200
        bundle = tmp_path / "trusted-bundle"
        with ZipFile(io.BytesIO(response.content)) as archive:
            archive.extractall(bundle)

    occupied = tmp_path / "occupied"
    occupied.write_text("this is a file")
    environment = os.environ.copy()
    environment["SAFETY_PLATFORM_VAR"] = str(tmp_path)
    environment["SAFETY_PLATFORM_DB"] = str(occupied / "service.sqlite3")
    result = subprocess.run(
        [sys.executable, "-m", "safety_platform.cli", "run-bundle", str(bundle)],
        env=environment, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr[-3000:]
    assert '"status": "completed"' in result.stdout
