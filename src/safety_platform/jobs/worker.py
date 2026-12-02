"""Single local MetaDrive worker with crash recovery and ephemeral frame storage."""

import fcntl
import logging
import shutil
from contextlib import contextmanager
from threading import Event
from time import monotonic
from uuid import UUID

from safety_platform.platform import Platform
from safety_platform.sim.bundle import BundleIntegrityError
from safety_platform.sim.frames import LatestFrameSink, frame_expired
from safety_platform.sim.policy import PolicyConfig
from safety_platform.sim.runner import run_bundle
from safety_platform.sim.snapshot_store import reap_snapshots
from safety_platform.storage.repository import EvidenceIntegrityError, RunStopRequested

logger = logging.getLogger(__name__)


class Worker:
    def __init__(self, platform: Platform):
        self.platform = platform
        self.shutdown = Event()

    @contextmanager
    def _exclusive(self):
        # The kernel releases this lock on exit, including SIGKILL. Keep the
        # file in place so another worker always locks the same inode.
        path = self.platform.db.path
        with path.with_name(f"{path.name}.worker.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            yield True

    def _cleanup_frames(self, *, startup: bool = False) -> None:
        root = self.platform.var_dir / "run-frames"
        if not root.is_dir():
            return
        for directory in root.iterdir():
            if not directory.is_dir() or directory.is_symlink():
                continue
            try:
                run_id = UUID(directory.name)
            except ValueError:
                continue
            job = self.platform.jobs.get(run_id)
            if (job is None or not job.visualize or job.status == "queued" or job.error == "worker_interrupted"
                    or frame_expired(job.finished_at)):
                shutil.rmtree(directory)
            elif startup:
                for temporary in directory.glob(".latest.jpg.*.tmp"):
                    temporary.unlink(missing_ok=True)

    def _recover(self) -> None:
        reap_snapshots(self.platform.snapshot_root)
        self.platform.jobs.recover()
        self.platform.models.recover()
        self.platform.experiments.recover()
        for run_id in self.platform.jobs.unarchived_terminal_output_ids():
            output_dir = self.platform.var_dir / "runs" / str(run_id)
            if output_dir.is_symlink():
                output_dir.unlink()
            elif output_dir.is_dir():
                shutil.rmtree(output_dir)
        self._cleanup_frames(startup=True)

    def _execute_next(self) -> bool:
        job = self.platform.jobs.claim()
        if job is None:
            model_job = self.platform.models.claim()
            if model_job is None:
                experiment_job = self.platform.experiments.claim()
                if experiment_job is None:
                    return False
                try:
                    self.platform.experiments.execute(experiment_job)
                except Exception:
                    logger.exception("Experiment %s failed", experiment_job.id)
                    self.platform.experiments.fail(experiment_job.id, "experiment_failed")
                return True
            try:
                self.platform.models.train(model_job)
            except Exception:
                logger.exception("Model training %s failed", model_job.id)
                self.platform.models.fail(model_job.id, "training_failed")
            return True
        output_dir = self.platform.var_dir / "runs" / str(job.id)
        next_cleanup = monotonic() + 5

        def should_stop() -> bool:
            nonlocal next_cleanup
            current = monotonic()
            if current >= next_cleanup:
                self._cleanup_frames()
                next_cleanup = current + 5
            return self.shutdown.is_set() or self.platform.jobs.get(job.id).stop_requested

        try:
            with self.platform.scenarios.verified_bundle_snapshot(
                job.scenario_version_id, scratch_root=self.platform.snapshot_root,
            ) as snapshot:
                outcome = run_bundle(
                    snapshot.directory, PolicyConfig(), snapshot.manifest.seed,
                    stop_requested=should_stop,
                    frame_sink=LatestFrameSink(self.platform.frame_path(job.id)) if job.visualize else None,
                    registry=self.platform.scenarios.registry, output_dir=output_dir,
                    progress_sink=lambda time_s: self.platform.jobs.update_progress(job.id, time_s),
                    scratch_root=self.platform.snapshot_root,
                )
            self.platform.runs.save(outcome, job.scenario_version_id, job_id=job.id)
            return True
        except RunStopRequested:
            self.platform.jobs.finish_without_evidence(job.id, "stopped")
        except Exception as exc:
            logger.exception("Run %s failed", job.id)
            reason = "evidence_integrity" if isinstance(exc, (BundleIntegrityError, EvidenceIntegrityError)) else "simulation_failed"
            self.platform.jobs.finish_without_evidence(job.id, "failed", reason)
        if output_dir.is_dir():
            shutil.rmtree(output_dir)
        return True

    def run_once(self) -> bool:
        with self._exclusive() as acquired:
            if not acquired:
                return False
            self._recover()
            return not self.shutdown.is_set() and self._execute_next()

    def run(self, poll_s: float = 0.5) -> bool:
        with self._exclusive() as acquired:
            if not acquired:
                return False
            self._recover()
            while not self.shutdown.is_set():
                self._cleanup_frames()
                if not self._execute_next():
                    self.shutdown.wait(poll_s)
            return True
