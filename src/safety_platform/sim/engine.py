"""Process-local access to the headless MetaDrive engine."""

from contextlib import contextmanager
from threading import Lock

from direct.task.TaskManagerGlobal import taskMgr

_engine_lock = Lock()


@contextmanager
def headless_engine():
    """Serialize engine access without Panda3D replacing the process SIGINT handler."""
    with _engine_lock:
        # Panda3D's TaskManager.step temporarily installs its own SIGINT
        # handler on the main thread and cannot do so on background threads.
        # Its handler raises KeyboardInterrupt after polling, bypassing the
        # worker's cooperative shutdown handler.
        previous_step = taskMgr.step

        def step():
            started = taskMgr.globalClock.getRealTime()
            taskMgr.mgr.poll()
            taskMgr.doYield(started, taskMgr.mgr.getNextWakeTime())

        taskMgr.step = step
        try:
            yield
        finally:
            taskMgr.step = previous_step
