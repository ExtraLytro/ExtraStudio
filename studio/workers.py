"""Background execution for the UI.

run_task(fn, ...) runs fn(progress=cb, ...) on the global thread pool and reports
progress (0..1 floats or text), result and errors back on the GUI thread.

CameraSession owns the single camera connection on its own thread; every
camera operation is queued onto it so commands never interleave.
"""
from __future__ import annotations
import logging

from PySide6.QtCore import QObject, QRunnable, QThread, QThreadPool, Signal, Slot


from extralytro.client import DownloadStopped

log = logging.getLogger("extralytro.studio")
CLOSE_WAIT = 12.0       # s for the running camera job to end: one slow read, or its timeout and a reconnect


class _Signals(QObject):
    progress = Signal(object)
    done = Signal(object)
    error = Signal(str)


class Task(QRunnable):
    def __init__(self, fn, *a, **k):
        super().__init__()
        self.fn, self.a, self.k = fn, a, k
        self.signals = _Signals()
        self.setAutoDelete(True)

    @Slot()
    def run(self):
        def progress(p):
            try:
                self.signals.progress.emit(p)
            except RuntimeError:                     # app closed: stop the job
                raise _Cancelled from None

        try:
            res = self.fn(*self.a, progress=progress, **self.k)
            self.signals.done.emit(res)
        except _Cancelled:
            return
        except RuntimeError as e:
            if "Signal source has been deleted" in str(e):
                return                               # app closed mid-job
            self._report(e)
        except Exception as e:                       # noqa: BLE001
            self._report(e)

    def _report(self, e):
        log.error("background job failed", exc_info=e)
        try:
            self.signals.error.emit(f"{type(e).__name__}: {e}")
        except RuntimeError:
            pass


class _Cancelled(BaseException):
    """Not an Exception, so the GPU->CPU fallback (which catches Exception)
    doesn't restart a job the user closed the app on."""


_alive = set()


def run_task(fn, *a, on_done=None, on_error=None, on_progress=None, **k):
    t = Task(fn, *a, **k)
    sig = t.signals
    _alive.add(sig)
    if on_done:
        sig.done.connect(on_done)
    if on_error:
        sig.error.connect(on_error)
    if on_progress:
        sig.progress.connect(on_progress)
    sig.done.connect(lambda *_: _alive.discard(sig))
    sig.error.connect(lambda *_: _alive.discard(sig))
    QThreadPool.globalInstance().start(t)
    return t


class _CamWorker(QObject):
    result = Signal(int, object)
    failed = Signal(int, str)
    progress = Signal(int, object)

    def __init__(self):
        super().__init__()
        self.cam = None
        self.closing = False

    @Slot(int, object, object, object)
    def do(self, job_id, fn, a, k):
        if self.closing:
            return
        try:
            res = fn(self.cam, *a, progress=lambda p: self.progress.emit(job_id, p), **k)
            self.result.emit(job_id, res)
        except DownloadStopped:
            log.info("camera job stopped: Studio is closing")
        except Exception as e:                        # noqa: BLE001
            log.exception("camera job failed")
            self.failed.emit(job_id, f"{type(e).__name__}: {e}")


class CameraSession(QObject):
    """Queue of camera jobs executed in order on one thread."""
    _submit = Signal(int, object, object, object)
    connectedChanged = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.thread = QThread()
        self.thread.setObjectName("camera")
        self.worker = _CamWorker()
        self.worker.moveToThread(self.thread)
        self._submit.connect(self.worker.do)
        self.worker.result.connect(self._on_result)
        self.worker.failed.connect(self._on_failed)
        self.worker.progress.connect(self._on_progress)
        self.thread.start()
        self._next = 0
        self._cb = {}

    @property
    def cam(self):
        return self.worker.cam

    def submit(self, fn, *a, on_done=None, on_error=None, on_progress=None, **k):
        self._next += 1
        self._cb[self._next] = (on_done, on_error, on_progress)
        self._submit.emit(self._next, fn, a, k)
        return self._next

    def _on_result(self, jid, res):
        cb = self._cb.pop(jid, (None, None, None))
        if cb[0]:
            cb[0](res)

    def _on_failed(self, jid, msg):
        cb = self._cb.pop(jid, (None, None, None))
        if cb[1]:
            cb[1](msg)

    def _on_progress(self, jid, p):
        cb = self._cb.get(jid)
        if cb and cb[2]:
            cb[2](p)

    def shutdown(self, before_close=None):
        """Stop the camera thread, then (on this thread, now that nothing else
        touches the client) run `before_close(cam)` and close the connection.
        Queued jobs can be dropped when the thread's loop exits, so final steps
        are not queued. A running download ends at its next read; destroying the
        thread while it still ran used to crash Studio."""
        cam = self.worker.cam
        self.worker.closing = True
        if hasattr(cam, "stopping"):
            cam.stopping.set()
        self.thread.quit()
        if not self.thread.wait(int(CLOSE_WAIT * 1000)) and cam is not None:
            log.warning("a camera job is still running; closing its connection")
            try:
                cam.close()
            except Exception:                 # noqa: BLE001
                pass
            self.thread.wait(int(CLOSE_WAIT * 1000))
            before_close = None               # no connection left to send it on
        if cam is not None:
            try:
                if before_close:
                    before_close(cam)
            except Exception:                 # noqa: BLE001
                pass
            try:
                cam.close()
            except Exception:                 # noqa: BLE001
                pass
            self.worker.cam = None
