#!/usr/bin/env bash
# Task 10: launch a fresh local stack and replay real native scenes.
set -euo pipefail

cd "$(dirname "$0")/.."
export UV_CACHE_DIR="$PWD/.cache/uv"
export MPLCONFIGDIR="$PWD/.cache/matplotlib"
EVIDENCE_DIR="${SAFETY_V1_EVIDENCE_DIR:-$(mktemp -d "${TMPDIR:-/tmp}/metadrive-v1.XXXXXX")}"
if [[ -e "$EVIDENCE_DIR" ]] && [[ -n "$(find "$EVIDENCE_DIR" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
  echo "Evidence directory must be empty: $EVIDENCE_DIR" >&2
  exit 1
fi
mkdir -p "$EVIDENCE_DIR"
export SAFETY_PLATFORM_VAR="$EVIDENCE_DIR/data"
export SAFETY_PLATFORM_DB="$SAFETY_PLATFORM_VAR/safety_platform.sqlite3"
export SAFETY_V1_EVIDENCE_DIR="$EVIDENCE_DIR"
API_PORT="${SAFETY_V1_API_PORT:-18780}"
WEB_PORT="${SAFETY_V1_WEB_PORT:-18781}"
export SAFETY_V1_API_PORT="$API_PORT"
export SAFETY_V1_WEB_PORT="$WEB_PORT"
echo "Evidence directory: $EVIDENCE_DIR"

python3 - <<'PY'
import os
import socket
import sys

ports = (int(os.environ["SAFETY_V1_API_PORT"]), int(os.environ["SAFETY_V1_WEB_PORT"]))
if ports[0] == ports[1]:
    sys.exit("API and Web ports must differ")
for port in ports:
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError as exc:
            sys.exit(f"Local port {port} is unavailable: {exc}")
PY

mkdir -p "$UV_CACHE_DIR" "$MPLCONFIGDIR"
uv sync --dev --locked
npm --prefix web ci

api_pid= worker_pid= web_pid=
cleanup() {
  for pid in "$web_pid" "$worker_pid" "$api_pid"; do
    if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; fi
  done
  wait 2>/dev/null || true
}
trap cleanup EXIT

uv run --locked safety-platform serve --port "$API_PORT" >"$EVIDENCE_DIR/api.log" 2>&1 & api_pid=$!
uv run --locked safety-platform worker >"$EVIDENCE_DIR/worker.log" 2>&1 & worker_pid=$!
SAFETY_API_ORIGIN="http://127.0.0.1:$API_PORT" npm --prefix web run dev -- --port "$WEB_PORT" --strictPort >"$EVIDENCE_DIR/web.log" 2>&1 & web_pid=$!

for _ in {1..80}; do
  if curl -fsS "http://127.0.0.1:$API_PORT/api/templates" >/dev/null 2>&1 \
    && curl -fsS "http://127.0.0.1:$WEB_PORT/" >/dev/null 2>&1; then break; fi
  if ! kill -0 "$api_pid" 2>/dev/null || ! kill -0 "$worker_pid" 2>/dev/null || ! kill -0 "$web_pid" 2>/dev/null; then
    echo "One service exited; inspect $EVIDENCE_DIR/*.log" >&2; exit 1
  fi
  sleep 0.5
done
curl -fsS "http://127.0.0.1:$API_PORT/api/templates" >/dev/null
curl -fsS "http://127.0.0.1:$WEB_PORT/" >/dev/null
for pid in "$api_pid" "$worker_pid" "$web_pid"; do
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "A launched service exited; inspect $EVIDENCE_DIR/*.log" >&2
    exit 1
  fi
done

uv run --locked python - <<'PY'
import io
import json
import os
import subprocess
import urllib.request
from pathlib import Path
from zipfile import ZipFile

from PIL import Image
from websockets.exceptions import ConnectionClosedOK
from websockets.sync.client import connect

root = Path(os.environ["SAFETY_V1_EVIDENCE_DIR"])
origin = f"http://127.0.0.1:{os.environ['SAFETY_V1_API_PORT']}"
socket_origin = f"ws://127.0.0.1:{os.environ['SAFETY_V1_API_PORT']}"

def api(method, path, data=None):
    request = urllib.request.Request(
        origin + path, data=None if data is None else json.dumps(data).encode(), method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read() if "export" in path else json.load(response)

results = []
for template_id in ("cut_in", "front_brake", "lane_change"):
    spec = {
        "template_id": template_id, "template_version": "1.0", "seed": 42,
        "map_spec": {"lane_count": 2, "lane_width_m": 3.5, "duration_s": 10.0},
        "ego_spec": {"lane_index": 0, "speed_mps": 12.0},
        "actor_specs": [{"actor_id": "lead", "lane_index": 0 if template_id == "front_brake" else 1,
                         "speed_mps": 10.0, "longitudinal_gap_m": 25.0}],
        "event_spec": {"start_s": 2.0, "duration_s": 3.0},
    }
    if template_id == "front_brake":
        spec["event_spec"]["deceleration_mps2"] = 3.0
    else:
        spec["event_spec"]["target_lane_index"] = 0 if template_id == "cut_in" else 1
    requirement = api("POST", "/api/requirements", {"code": f"V1-{template_id}", "title": f"{template_id} smoke"})
    scene = api("POST", "/api/scenarios", spec)
    api("POST", "/api/scenarios/links", {"requirement_version_id": requirement["id"],
                                           "scenario_version_id": scene["id"]})
    bundle_bytes = api("GET", f"/api/scenarios/{scene['scenario_id']}/versions/{scene['id']}/export")
    bundle_dir = root / "bundles" / template_id
    bundle_dir.mkdir(parents=True)
    with ZipFile(io.BytesIO(bundle_bytes)) as archive:
        archive.extractall(bundle_dir)
    replay = subprocess.run(["safety-platform", "run-bundle", str(bundle_dir)], capture_output=True,
                            text=True, timeout=45, check=True)
    replay_result = json.loads(replay.stdout)
    assert replay_result["status"] == "completed" and replay_result["valid"]

    queued = api("POST", "/api/runs", {"scenario_version_id": scene["id"], "visualize": True})
    frames = []
    with connect(f"{socket_origin}/api/runs/{queued['id']}/frames", open_timeout=15) as stream:
        try:
            while True:
                frame = stream.recv(timeout=35)
                if isinstance(frame, bytes):
                    assert Image.open(io.BytesIO(frame)).size == (640, 360)
                    frames.append(frame)
        except ConnectionClosedOK:
            pass
    assert len(frames) >= 2 and frames[0] != frames[-1]
    (root / f"{template_id}-first.jpg").write_bytes(frames[0])
    (root / f"{template_id}-last.jpg").write_bytes(frames[-1])
    detail = api("GET", f"/api/runs/{queued['id']}")
    assert detail["status"] == "completed" and detail["valid"] and detail["event_occurred"]
    assert detail["min_ttc"] == replay_result["min_ttc"]
    assert detail["label"]["value"] in ("safe", "unsafe") and detail["trajectory_sha256"]
    req_trace = api("GET", f"/api/trace/requirements/{requirement['requirement_id']}")
    scene_trace = api("GET", f"/api/trace/scenarios/{scene['scenario_id']}")
    assert req_trace["links"][0]["verification_status"] == "verified"
    assert req_trace["runs"][0]["run_id"] == scene_trace["runs"][0]["run_id"] == queued["id"]
    results.append({"template_id": template_id, "requirement_id": requirement["requirement_id"],
                    "scenario_version_id": scene["id"], "run_id": queued["id"],
                    "frames": len(frames), "min_ttc": detail["min_ttc"],
                    "collision": detail["collision"], "label": detail["label"]["value"],
                    "metadrive_sha": detail["metadrive_sha"]})

(root / "evidence.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
print(f"V1 smoke passed: {len(results)} templates; evidence: {root}")
PY
