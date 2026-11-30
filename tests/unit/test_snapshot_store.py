from pathlib import Path
import subprocess
import sys

from safety_platform.sim.snapshot_store import managed_snapshot_directory, reap_snapshots


def test_reap_removes_abandoned_snapshots_and_preserves_active_ones(tmp_path: Path) -> None:
    root = tmp_path / "snapshots"
    abandoned = root / "safety-bundle-abandoned"
    abandoned.mkdir(parents=True)
    (abandoned / ".active.lock").touch()
    (abandoned / "partial").write_text("partial")
    incomplete = root / "safety-bundle-incomplete"
    incomplete.mkdir()
    unrelated = root / "unrelated"
    unrelated.mkdir()

    with managed_snapshot_directory(root) as active:
        (active / "data").write_text("in use")
        reap_snapshots(root)
        assert not abandoned.exists()
        assert not incomplete.exists()
        assert (active / "data").read_text() == "in use"
        assert unrelated.is_dir()
    assert not active.exists()


def test_reap_never_follows_snapshot_symlink(tmp_path: Path) -> None:
    root = tmp_path / "snapshots"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "evidence").write_text("keep")
    (root / "safety-bundle-link").symlink_to(outside, target_is_directory=True)
    abandoned = root / "safety-bundle-with-link"
    abandoned.mkdir()
    (abandoned / ".active.lock").symlink_to(outside / "evidence")

    reap_snapshots(root)

    assert (outside / "evidence").read_text() == "keep"
    assert not abandoned.exists()


def test_reap_preserves_snapshot_held_by_another_process(tmp_path: Path) -> None:
    root = tmp_path / "snapshots"
    script = """
import sys
from pathlib import Path
from safety_platform.sim.snapshot_store import managed_snapshot_directory
with managed_snapshot_directory(Path(sys.argv[1])) as directory:
    print(directory, flush=True)
    sys.stdin.readline()
"""
    with subprocess.Popen(
        [sys.executable, "-c", script, str(root)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as child:
        assert child.stdout is not None and child.stdin is not None
        active = Path(child.stdout.readline().strip())
        try:
            assert active.is_dir()
            reap_snapshots(root)
            assert active.is_dir()
        finally:
            child.stdin.write("\n")
            child.stdin.flush()
            assert child.wait(timeout=5) == 0
    assert not active.exists()
