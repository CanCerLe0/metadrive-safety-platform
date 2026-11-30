"""Private snapshot directories that survive process crashes for later reaping."""

from __future__ import annotations

import fcntl
import shutil
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkdtemp


PREFIX = "safety-bundle-"
ACTIVE_LOCK = ".active.lock"


@contextmanager
def _locked_root(root: Path):
    root = Path(root)
    if root.is_symlink():
        raise ValueError("snapshot root must not be a symlink")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("snapshot root must be a directory")
    root.chmod(0o700)
    with (root / ".reap.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield root
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


@contextmanager
def managed_snapshot_directory(root: Path):
    """Hold an OS lock for a private snapshot until its contents are removed."""
    with _locked_root(root) as directory_root:
        directory = Path(mkdtemp(prefix=PREFIX, dir=directory_root))
        active_lock = None
        try:
            active_lock = (directory / ACTIVE_LOCK).open("x+b")
            fcntl.flock(active_lock, fcntl.LOCK_EX)
        except BaseException:
            if active_lock is not None:
                active_lock.close()
            shutil.rmtree(directory)
            raise
    try:
        yield directory
    finally:
        try:
            shutil.rmtree(directory)
        finally:
            fcntl.flock(active_lock, fcntl.LOCK_UN)
            active_lock.close()


def reap_snapshots(root: Path) -> None:
    """Remove abandoned snapshots without touching snapshots held by other processes."""
    with _locked_root(root) as directory_root:
        for directory in directory_root.iterdir():
            if not directory.name.startswith(PREFIX):
                continue
            if directory.is_symlink():
                directory.unlink()
                continue
            if not directory.is_dir():
                continue
            lock_path = directory / ACTIVE_LOCK
            if lock_path.is_symlink():
                shutil.rmtree(directory)
                continue
            try:
                lock = lock_path.open("r+b")
            except FileNotFoundError:
                lock = None
            if lock is not None:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    lock.close()
                    continue
            try:
                shutil.rmtree(directory)
            except FileNotFoundError:
                pass
            finally:
                if lock is not None:
                    lock.close()
