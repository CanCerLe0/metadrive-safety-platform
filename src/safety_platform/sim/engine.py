"""Process-local access to the headless MetaDrive engine."""

from contextlib import contextmanager
from threading import Lock, current_thread, main_thread

from direct.task.TaskManagerGlobal import taskMgr

_engine_lock = Lock()


@contextmanager
def headless_engine():
    """Serialize engine access and let background threads tick Panda3D safely."""
    with _engine_lock:
        if current_thread() is main_thread():
            yield
            return

        # Panda3D's TaskManager.step temporarily installs a SIGINT handler.
        # Only the main thread may handle signals. Keep its normal poll/yield
        # sequence in the HTTP build thread and leave signals to the process.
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
