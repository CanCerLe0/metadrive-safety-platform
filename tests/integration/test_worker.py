from concurrent.futures import ThreadPoolExecutor
import os
import signal
import subprocess
import sys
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


def test_cli_sigint_during_panda_task_step_finishes_job(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        scene = client.post("/api/scenarios", json=spec_data()).json()
        job = client.post("/api/runs", json={"scenario_version_id": scene["id"]}).json()

        script = """
import signal
import sys
from direct.task.TaskManagerGlobal import taskMgr
from safety_platform.cli import main

original_yield = taskMgr.doYield
sent = False

def interrupt_during_yield(*args):
    global sent
    if not sent:
        sent = True
        signal.raise_signal(signal.SIGINT)
    return original_yield(*args)

taskMgr.doYield = interrupt_during_yield
sys.argv = ["safety-platform", "worker"]
raise SystemExit(main())
"""
        environment = os.environ.copy()
        environment["SAFETY_PLATFORM_VAR"] = str(tmp_path)
        environment.pop("SAFETY_PLATFORM_DB", None)
        result = subprocess.run(
            [sys.executable, "-c", script], env=environment, capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stderr[-3000:]
        detail = client.get(f"/api/runs/{job['id']}").json()
        assert detail["status"] == "stopped"
        assert detail["termination_reason"] == "stop_requested"


def test_headless_run_reports_simulation_time_while_running(tmp_path, monkeypatch):
    from safety_platform.sim import runner

    app = create_app(tmp_path)
    with TestClient(app) as client:
        scene = client.post("/api/scenarios", json=spec_data()).json()
        job = client.post("/api/runs", json={"scenario_version_id": scene["id"]}).json()
        reached, release = Event(), Event()
        original_step = runner.ScenarioEnv.step
        step_count = 0

        def pause_after_thirty_steps(env, action):
            nonlocal step_count
            result = original_step(env, action)
            step_count += 1
            if step_count == 30:
                reached.set()
                assert release.wait(10)
            return result

        monkeypatch.setattr(runner.ScenarioEnv, "step", pause_after_thirty_steps)
        with ThreadPoolExecutor() as pool:
            execution = pool.submit(Worker(app.state.platform).run_once)
            try:
                assert reached.wait(10)
                detail = client.get(f"/api/runs/{job['id']}").json()
                assert detail["status"] == "running"
                assert 2.5 <= detail["sim_time_s"] <= 3.0
            finally:
                release.set()
            assert execution.result(timeout=20)


def test_recovery_retries_removing_output_after_second_interruption(tmp_path):
    from uuid import uuid4

    app = create_app(tmp_path)
    platform = app.state.platform
    with TestClient(app) as client:
        scene = client.post("/api/scenarios", json=spec_data()).json()
        job = client.post("/api/runs", json={"scenario_version_id": scene["id"]}).json()
        claimed = platform.jobs.claim()
        assert str(claimed.id) == job["id"]

        interrupted_output = tmp_path / "runs" / job["id"]
        interrupted_output.mkdir(parents=True)
        (interrupted_output / "trajectory.json").write_text("partial")
        # Model a second crash after the database marked the run failed
        # but before Worker._recover deleted its unarchived output.
        assert platform.jobs.recover() == [claimed.id]

        standalone_output = tmp_path / "runs" / str(uuid4())
        standalone_output.mkdir()
        (standalone_output / "trajectory.json").write_text("trusted CLI output")

        stopped = client.post("/api/runs", json={"scenario_version_id": scene["id"]}).json()
        assert client.post(f"/api/runs/{stopped['id']}/stop").json()["status"] == "stopped"
        stopped_output = tmp_path / "runs" / stopped["id"]
        stopped_output.mkdir()
        (stopped_output / "trajectory.json").write_text("partial")

        assert not Worker(platform).run_once()
        assert client.get(f"/api/runs/{job['id']}").json()["status"] == "failed"
        assert not interrupted_output.exists()
        assert not stopped_output.exists()
        assert standalone_output.is_dir()

        completed = client.post("/api/runs", json={"scenario_version_id": scene["id"]}).json()
        assert Worker(platform).run_once()
        evidence = tmp_path / "runs" / completed["id"] / "trajectory.json"
        assert evidence.is_file()
        assert not Worker(platform).run_once()
        assert evidence.is_file()


def test_sigkill_reaps_both_worker_snapshots_on_restart(tmp_path):
    from uuid import UUID

    app = create_app(tmp_path)
    platform = app.state.platform
    with TestClient(app) as client:
        scene = client.post("/api/scenarios", json=spec_data()).json()
        job = client.post("/api/runs", json={"scenario_version_id": scene["id"]}).json()

    script = """
import os
import signal
import sys
from pathlib import Path
from safety_platform.api.app import create_app
from safety_platform.jobs.worker import Worker
from safety_platform.sim import runner

runner._run_snapshot = lambda *args, **kwargs: os.kill(os.getpid(), signal.SIGKILL)
app = create_app(Path(sys.argv[1]))
app.state.platform.initialize()
Worker(app.state.platform).run_once()
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)], capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == -signal.SIGKILL
    root = tmp_path / "snapshots"
    assert len(list(root.glob("safety-bundle-*"))) == 2

    assert not Worker(platform).run_once()
    assert not list(root.glob("safety-bundle-*"))
    assert platform.jobs.get(UUID(job["id"])).status == "failed"
