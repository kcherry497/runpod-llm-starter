"""Shared console state and asynchronous worker ownership."""
from __future__ import annotations

import json
from collections import deque
from typing import Callable

from PySide6.QtCore import QObject, QProcess, QSettings, QTimer, Signal

from .. import creds
from . import format
from .workerclient import WorkerClient

WORKER_STATES = ("stopped", "starting", "running", "failed")
BACKENDS = ("cred-broker", "keyring", "env")
_DEPLOY_KEYS = ("url", "model", "pod_id", "hostname", "price_per_hr")


def _error(value: object) -> dict:
    if not isinstance(value, dict):
        return {"message": "The worker returned an invalid error response.", "kind": "worker"}
    try:
        result = json.loads(format.scrub(json.dumps(value)))
    except (ValueError, TypeError, OverflowError, RecursionError):
        return {"message": "The worker returned an unreadable error response.", "kind": "worker"}
    if not isinstance(result.get("message"), str) or not result["message"]:
        result["message"] = "The worker could not complete the request."
    if not isinstance(result.get("kind"), str):
        result["kind"] = "worker"
    return result


class AppContext(QObject):
    """Own the worker, settings, pod cache and active deployments."""

    worker_state_changed = Signal(str)
    hello = Signal(dict)
    pods_updated = Signal(list)
    pods_error = Signal(dict)
    deploys_changed = Signal()
    deploy_finished = Signal(dict)
    notify = Signal(str, str)
    theme_changed = Signal(str)

    def __init__(self, settings: QSettings, *, command_factory: Callable[[str], list[str]] | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.client: WorkerClient | None = None
        self.worker_info: dict = {}
        self.last_pods: list | None = None
        self.active_deploys: set[int] = set()
        self._state = "stopped"
        self._command_factory = command_factory if command_factory is not None else self._worker_command
        self._stderr: deque[str] = deque(maxlen=20)
        self._requests: dict[WorkerClient, set[Callable[[dict], None]]] = {}
        self._retired: set[WorkerClient] = set()
        self.pods_timer = QTimer(self)
        self.pods_timer.setInterval(60_000)
        self.pods_timer.timeout.connect(self.refresh_pods)
        self._startup_timer = QTimer(self)
        self._startup_timer.setSingleShot(True)
        self._startup_timer.setInterval(20_000)
        self._startup_timer.timeout.connect(self._startup_timeout)

    @property
    def backend(self) -> str:
        """Return the configured backend or the available local default."""
        name = self.settings.value("worker/backend")
        return name if name in BACKENDS else "cred-broker" if creds.broker_installed(self.broker_path) else "keyring"

    @property
    def broker_path(self) -> str | None:
        """The cred-broker the user pointed the console at (its cred.ts or a wrapper), if any."""
        value = self.settings.value("creds/broker_path")
        return value if isinstance(value, str) and value else None

    def set_broker_path(self, path: str | None) -> None:
        """Remember (or forget, with None) an existing cred-broker to use instead of searching for one."""
        if path:
            self.settings.setValue("creds/broker_path", path)
        else:
            self.settings.remove("creds/broker_path")

    def _worker_command(self, backend: str) -> list[str]:
        return creds.worker_command(backend, broker_path=self.broker_path)

    def set_backend(self, name: str) -> None:
        """Persist a supported credential backend."""
        if name not in BACKENDS:
            raise ValueError("Choose cred-broker, keyring or env as the worker backend.")
        self.settings.setValue("worker/backend", name)

    @property
    def worker_state(self) -> str:
        """Return the current worker lifecycle state."""
        return self._state

    def is_running(self) -> bool:
        """Report whether the current worker has sent its hello."""
        return self._state == "running"

    def _set_state(self, state: str) -> bool:
        if self._state == state:
            return False
        self._state = state
        if state != "running":
            self.pods_timer.stop()
        if state != "starting":
            self._startup_timer.stop()
        self.worker_state_changed.emit(state)
        return True

    def _problem(self, client: WorkerClient | None, message: str, state: str = "failed") -> None:
        if client is not self.client or self._state in ("failed", "stopped"):
            return
        self._set_state(state)
        detail = format.scrub(message)
        tail = self.stderr_tail()
        if tail:
            detail += "\n" + tail
        self.notify.emit("danger", detail[:400])

    def _append_stderr(self, client: WorkerClient, text: str) -> None:
        if client is self.client:
            self._stderr.extend(format.scrub(text).splitlines())

    def _started(self, client: WorkerClient, data: dict) -> None:
        if client is not self.client or self._state != "starting":
            return
        if (not isinstance(data, dict)
                or not all(isinstance(data.get(key), str) for key in ("version", "image"))
                or not all(isinstance(data.get(key), bool) for key in ("runpod", "tailscale"))):
            self._problem(client, "The worker sent an invalid startup response. Restart it from Credentials.")
            if client.process is not None:
                client.process.kill()
            return
        self.worker_info = {key: format.scrub(data[key]) if isinstance(data[key], str) else data[key]
                            for key in ("version", "image", "runpod", "tailscale")}
        self.settings.setValue("worker/autostart", True)
        self._set_state("running")
        self.pods_timer.start()
        self.hello.emit(self.worker_info)
        self.refresh_pods()

    def _finished(self, client: WorkerClient, code: int, status: QProcess.ExitStatus) -> None:
        if client is self.client and self._state in ("starting", "running"):
            failed = code != 0 or status == QProcess.ExitStatus.CrashExit
            message = f"The worker exited with code {code}. Open Credentials to restart it."
            self._problem(client, message, "failed" if failed else "stopped")

    def _startup_timeout(self) -> None:
        client = self.client
        if client is not None and self._state == "starting":
            self._problem(client, "The worker did not respond within 20 seconds. Open Credentials to retry.")
            if client.process is not None:
                client.process.kill()

    def _retire(self, client: WorkerClient) -> None:
        # Retiring is asynchronous; allow shutdown cleanup (a deploy terminating its pod) 60 s.
        for fail in tuple(self._requests.get(client, ())):
            fail({"message": "The worker was restarted before this request finished.", "kind": "worker"})
        process = client.process
        if process is None or process.state() == QProcess.ProcessState.NotRunning:
            client.deleteLater()
            return
        self._retired.add(client)
        timer = QTimer(self)
        timer.setSingleShot(True)

        def cleanup(*_args: object) -> None:
            timer.stop()
            timer.deleteLater()
            self._retired.discard(client)
            client.deleteLater()

        def kill() -> None:
            if process.state() != QProcess.ProcessState.NotRunning:
                process.kill()

        process.finished.connect(cleanup)
        timer.timeout.connect(kill)
        process.write(b'{"id": 0, "method": "shutdown"}\n')
        timer.start(60_000)

    def start_worker(self, backend: str | None = None, *, force: bool = False) -> bool:
        """Start a fresh worker, retiring the previous process without waiting."""
        if self.active_deploys and not force:
            return False
        old, self.client = self.client, None
        self._startup_timer.stop()
        self.pods_timer.stop()
        if old is not None:
            self._retire(old)
        self._stderr.clear()
        self._set_state("starting")
        try:
            name = backend if backend is not None else self.backend
            if name not in BACKENDS:
                raise ValueError("Choose cred-broker, keyring or env as the worker backend.")
            command = self._command_factory(name)
            if (not isinstance(command, list) or not command
                    or not all(isinstance(part, str) and part for part in command)):
                raise ValueError("The worker launch command is empty or invalid.")
            client = WorkerClient(command, self)
            self.client = client
            client.started.connect(lambda data: self._started(client, data))
            client.failed.connect(lambda message: self._problem(client, message))
            client.stderr.connect(lambda text: self._append_stderr(client, text))
            # WorkerClient.start's internal stop sees a fresh client with no process.
            client.start()
            if client.process is not None:
                client.process.finished.connect(lambda code, status: self._finished(client, code, status))
            if self._state == "starting":
                self._startup_timer.start()
            return True
        except Exception as error:
            self._problem(self.client, format.scrub(f"Could not start the worker: {type(error).__name__}: {error}"))
            return False

    def call(self, method: str, params: dict | None = None, *, on_ok: Callable | None = None,
             on_error: Callable | None = None, on_event: Callable | None = None) -> int:
        """Send a request and deliver a contextual error if it cannot complete."""
        client = self.client
        if client is None:
            error = {"message": "The worker is not running. Open Credentials and start it.", "kind": "worker"}
            if on_error is not None:
                on_error(error)
            else:
                self.notify.emit("danger", error["message"])
            return -1
        timer = QTimer(self)
        timer.setSingleShot(True)
        completed = False

        def finish() -> bool:
            nonlocal completed
            if completed:
                return False
            completed = True
            timer.stop()
            timer.deleteLater()
            pending = self._requests.get(client)
            if pending is not None:
                pending.discard(failed)
                if not pending:
                    self._requests.pop(client, None)
            return True

        def failed(value: object) -> None:
            if finish():
                error = _error(value)
                if on_error is not None:
                    on_error(error)
                else:
                    self.notify.emit("danger", error["message"])

        def succeeded(value: object) -> None:
            if client is not self.client:
                failed({"message": "The worker was restarted before this request finished.", "kind": "worker"})
            elif finish() and on_ok is not None:
                on_ok(value)

        def event(value: object) -> None:
            if completed or client is not self.client:
                return
            if not isinstance(value, dict):
                failed({"message": "The worker sent an invalid progress update.", "kind": "worker"})
            elif on_event is not None:
                on_event(value)

        def timed_out() -> None:
            failed({"message": f"The worker took too long to complete {format.scrub(method)}. "
                    "Check My Pods before retrying any action that starts billing.",
                    "kind": "unknown_outcome" if method == "deploy" else "worker"})

        self._requests.setdefault(client, set()).add(failed)
        timer.timeout.connect(timed_out)
        # Deploy's existing pod/tailnet/model waits total up to 85 minutes plus cleanup.
        timer.start(7_200_000 if method == "deploy" else 120_000)
        try:
            return client.call(method, params, on_ok=succeeded, on_error=failed, on_event=event)
        except Exception as error:
            failed({"message": f"Could not send the worker request: {type(error).__name__}: {error}", "kind": "worker"})
            return -1

    def refresh_pods(self) -> None:
        """Refresh the pod cache, rejecting malformed worker results."""
        client = self.client

        def failed(value: dict) -> None:
            if client is self.client:
                self.pods_error.emit(value)

        def received(value: object) -> None:
            if client is not self.client:
                return
            if not isinstance(value, list) or not all(isinstance(pod, dict) for pod in value):
                failed({"message": "The worker returned an invalid pod list. Try refreshing My Pods.", "kind": "worker"})
                return
            self.last_pods = value
            self.pods_updated.emit(value)

        self.call("list_pods", on_ok=received, on_error=failed)

    def spend_per_hr(self) -> float | None:
        """Return cached hourly spend, or None before the first pod result."""
        return None if self.last_pods is None else format.spend_per_hr(self.last_pods)

    def deploy(self, params: dict, *, on_ok: Callable, on_error: Callable, on_event: Callable) -> int:
        """Track a deployment until either its success or error callback."""
        request_id: int | None = None
        completed = False

        def finish() -> None:
            nonlocal completed
            completed = True
            if request_id in self.active_deploys:
                self.active_deploys.remove(request_id)
                self.deploys_changed.emit()

        def failed(value: dict) -> None:
            finish()
            on_error(value)

        def received(value: object) -> None:
            if (not isinstance(value, dict)
                    or not all(isinstance(value.get(key), str) and value[key].strip()
                               for key in ("url", "model", "pod_id", "hostname"))):
                failed({"message": "The worker returned an invalid deploy result. Check My Pods before retrying.",
                        "kind": "unknown_outcome"})
                return
            finish()
            self.remember_deploy(value)
            self.refresh_pods()
            on_ok(value)

        request_id = self.call("deploy", params, on_ok=received, on_error=failed, on_event=on_event)
        if request_id >= 0 and not completed:
            self.active_deploys.add(request_id)
            self.deploys_changed.emit()
        return request_id

    def cancel_deploy(self, deploy_id: int, *, on_ok: Callable | None = None,
                      on_error: Callable | None = None) -> int:
        """Ask the worker to cancel a deployment and clean up."""
        return self.call("cancel", {"deploy_id": deploy_id}, on_ok=on_ok, on_error=on_error)

    def last_deploy(self) -> dict:
        """Read only the five supported fields of the last deployment."""
        stored = self.settings.value("deploy/last")
        if not isinstance(stored, str):
            return {}
        try:
            result = json.loads(format.scrub(stored))
        except (ValueError, TypeError, RecursionError):
            return {}
        return {key: result[key] for key in _DEPLOY_KEYS if key in result} if isinstance(result, dict) else {}

    def remember_deploy(self, result: dict) -> None:
        """Persist endpoint metadata and announce a completed deployment."""
        if not isinstance(result, dict):
            self.notify.emit("danger", "The worker returned an invalid deploy result; it was not saved.")
            return
        try:
            stored = json.dumps({key: result.get(key) for key in _DEPLOY_KEYS})
        except (ValueError, TypeError, OverflowError, RecursionError):
            self.notify.emit("danger", "The deployment completed, but its endpoint metadata could not be saved.")
        else:
            self.settings.setValue("deploy/last", format.scrub(stored))
        self.deploy_finished.emit(result)

    def shutdown_worker(self) -> None:
        """Stop worker processes at app exit; each stop can wait up to four seconds."""
        self._startup_timer.stop()
        self.pods_timer.stop()
        client, self.client = self.client, None
        if client is not None:
            client.stop()
            client.deleteLater()
        for retired in tuple(self._retired):
            retired.stop()
        self._retired.clear()
        self._set_state("stopped")

    def stderr_tail(self) -> str:
        """Return up to twenty scrubbed lines from the current worker."""
        return "\n".join(self._stderr)
