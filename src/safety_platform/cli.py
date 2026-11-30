"""Local worker entry point and trusted native bundle replay."""

import argparse
import json
import logging
import shutil
import signal
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from safety_platform.domain.registry import UnknownScenarioTypeError, validate_spec
from safety_platform.jobs.worker import Worker
from safety_platform.platform import Platform
from safety_platform.sim.bundle import SPEC_FILE, NativeBundle, snapshot_bundle
from safety_platform.sim.policy import PolicyConfig
from safety_platform.sim.runner import run_bundle


def main() -> int:
    parser = argparse.ArgumentParser(prog="safety-platform")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("worker", help="consume the local SQLite run queue")
    serve = commands.add_parser("serve", help="start the HTTP and WebSocket API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    replay = commands.add_parser("run-bundle", help="replay a verified native bundle from a trusted source")
    replay.add_argument("trusted_path", type=Path)
    archive = commands.add_parser("import-bundle", help="register a verified native bundle from a trusted source")
    archive.add_argument("trusted_path", type=Path)
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn

        uvicorn.run("safety_platform.api.app:create_app", factory=True, host=args.host, port=args.port)
        return 0

    platform = Platform.open()
    try:
        if args.command == "worker":
            logging.basicConfig(level=logging.INFO)
            platform.initialize()
            worker = Worker(platform)
            signal.signal(signal.SIGINT, lambda *_: worker.shutdown.set())
            signal.signal(signal.SIGTERM, lambda *_: worker.shutdown.set())
            if not worker.run():
                parser.exit(1, "A worker already owns this database.\n")
            return 0

        with snapshot_bundle(args.trusted_path) as snapshot:
            if args.command == "import-bundle":
                spec = validate_spec(json.loads((snapshot.directory / SPEC_FILE).read_text(encoding="utf-8")),
                                     registry=platform.scenarios.registry)
                platform.initialize()
                scenario_id = uuid4()
                with platform.new_bundle_directory(scenario_id) as directory:
                    shutil.copytree(snapshot.directory, directory)
                    bundle = NativeBundle.from_manifest(directory, snapshot.manifest)
                    version = platform.scenarios.create_version(scenario_id, spec, bundle)
                print(json.dumps({"scenario_id": str(scenario_id), "scenario_version_id": str(version.id)}))
                return 0
            outcome = run_bundle(snapshot.directory, PolicyConfig(), snapshot.manifest.seed,
                                 output_dir=platform.var_dir / "runs" / str(uuid4()))
        print(json.dumps(asdict(outcome), default=str))
        return 0
    except (ValueError, OSError, UnknownScenarioTypeError) as exc:
        parser.exit(1, f"{exc}\n")
    finally:
        platform.db.engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
