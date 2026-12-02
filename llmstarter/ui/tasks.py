"""Run blocking helpers in the Qt pool and relay their results safely."""
from __future__ import annotations

from typing import Callable, Generic, TypeVar

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot

from .format import scrub

T = TypeVar("T")
_running: set[_Task] = set()


class _Relay(QObject):
    done = Signal(object)
    error = Signal(str)

    def __init__(self, on_done: Callable, on_error: Callable[[str], None], parent: QObject) -> None:
        super().__init__(parent)
        self._on_done = on_done
        self._on_error = on_error
        self.task: _Task | None = None
        self.done.connect(self._done, Qt.ConnectionType.QueuedConnection)
        self.error.connect(self._error, Qt.ConnectionType.QueuedConnection)

    def _release(self) -> None:
        if self.task is not None:
            _running.discard(self.task)
            self.task = None
        try:
            self.deleteLater()
        except RuntimeError:
            # A callback may have destroyed its own parent and this relay.
            return

    @Slot(object)
    def _done(self, value: object) -> None:
        try:
            self._on_done(value)
        except Exception as error:
            self._on_error(scrub(f"{type(error).__name__}: {error}"))
        finally:
            self._release()

    @Slot(str)
    def _error(self, message: str) -> None:
        try:
            self._on_error(message)
        finally:
            self._release()


class _Task(QRunnable, Generic[T]):
    def __init__(self, fn: Callable[[], T], relay: _Relay) -> None:
        super().__init__()
        self._fn = fn
        self._relay = relay
        self._cancelled = False

    def _abandon(self) -> None:
        self._cancelled = True
        _running.discard(self)

    def run(self) -> None:
        try:
            try:
                value = self._fn()
            except Exception as error:
                if not self._cancelled:
                    self._relay.error.emit(scrub(f"{type(error).__name__}: {error}"))
            else:
                if not self._cancelled:
                    self._relay.done.emit(value)
        except RuntimeError:
            # Parent destruction can delete the relay between checking and emitting.
            self._abandon()


def run_in_thread(fn: Callable[[], T], on_done: Callable[[T], None],
                  on_error: Callable[[str], None], *, parent: QObject) -> None:
    """Run a helper; callers must bound any I/O inside fn with its own timeout."""
    try:
        relay = _Relay(on_done, on_error, parent)
    except RuntimeError:
        # A deleted parent has no UI left to receive this work.
        return
    task = _Task(fn, relay)
    relay.task = task
    relay.destroyed.connect(task._abandon)
    _running.add(task)
    QThreadPool.globalInstance().start(task)
