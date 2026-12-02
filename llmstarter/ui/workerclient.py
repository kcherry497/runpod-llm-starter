"""Async client for the credential-holding worker (llmstarter.worker), over QProcess JSON lines.

Usage from a page:
    client.call("list_pods", {}, on_ok=self.fill_table, on_error=self.show_error)
    deploy_id = client.call("deploy", params, on_ok=..., on_error=..., on_event=self.on_progress)
    client.call("cancel", {"deploy_id": deploy_id})
Callbacks run on the GUI thread. on_error receives {"message", "kind", ...}.
"""
from __future__ import annotations

import json
from typing import Callable, Optional

from PySide6.QtCore import QObject, QProcess, Signal


class WorkerClient(QObject):
    started = Signal(dict)          # the worker's hello: {"version", "image", "runpod", "tailscale"}
    failed = Signal(str)            # the worker could not start or died
    stderr = Signal(str)

    def __init__(self, command: list[str], parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.command = command
        self.process: Optional[QProcess] = None
        self._buffer = b""
        self._next_id = 1
        self._pending: dict[int, tuple] = {}
        self._deploys: set[int] = set()
        self.ready = False

    def start(self) -> None:
        self.stop()
        self.process = QProcess(self)
        self.process.setProgram(self.command[0])
        self.process.setArguments(self.command[1:])
        self.process.readyReadStandardOutput.connect(self._read_stdout)
        self.process.readyReadStandardError.connect(self._read_stderr)
        self.process.errorOccurred.connect(lambda e: self.failed.emit(f"worker failed to start ({e.name})"))
        self.process.finished.connect(self._finished)
        self.process.start()

    def stop(self) -> None:
        if self.process is not None and self.process.state() != QProcess.NotRunning:
            self.process.write(b'{"id": 0, "method": "shutdown"}\n')
            # A deploy in flight terminates its pod on shutdown; give that time (RunPod calls can
            # take up to 30 s) instead of killing the worker mid-cleanup.
            if not self.process.waitForFinished(45000 if self._deploys else 3000):
                self.process.kill()
                self.process.waitForFinished(1000)
        self.process = None
        self.ready = False

    def call(self, method: str, params: Optional[dict] = None, *, on_ok: Optional[Callable] = None,
             on_error: Optional[Callable] = None, on_event: Optional[Callable] = None) -> int:
        request_id = self._next_id
        self._next_id += 1
        self._pending[request_id] = (on_ok, on_error, on_event)
        if method == "deploy":
            self._deploys.add(request_id)
        if self.process is None or self.process.state() != QProcess.Running:
            self._pending.pop(request_id)
            if on_error:
                on_error({"message": "the worker is not running (set up credentials first)", "kind": "worker"})
            return request_id
        line = json.dumps({"id": request_id, "method": method, "params": params or {}}) + "\n"
        self.process.write(line.encode("utf-8"))
        return request_id

    # ----- plumbing ------------------------------------------------------------------------

    def _read_stdout(self) -> None:
        self._buffer += bytes(self.process.readAllStandardOutput())
        while b"\n" in self._buffer:
            raw, self._buffer = self._buffer.split(b"\n", 1)
            if raw.strip():
                self._dispatch(raw)

    def _read_stderr(self) -> None:
        text = bytes(self.process.readAllStandardError()).decode("utf-8", "replace").strip()
        if text:
            self.stderr.emit(text)

    def _dispatch(self, raw: bytes) -> None:
        try:
            message = json.loads(raw)
        except ValueError:
            self.stderr.emit("worker: " + raw.decode("utf-8", "replace")[:200])
            return
        if message.get("event") == "hello":
            self.ready = True
            self.started.emit(message.get("data") or {})
            return
        callbacks = self._pending.get(message.get("id"))
        if callbacks is None:
            return
        on_ok, on_error, on_event = callbacks
        if "event" in message:
            if on_event:
                on_event(message.get("data") or {})
            return
        self._pending.pop(message["id"], None)
        self._deploys.discard(message["id"])
        if message.get("ok"):
            if on_ok:
                on_ok(message.get("result"))
        elif on_error:
            on_error(message.get("error") or {"message": "unknown error", "kind": "error"})

    def _finished(self, code: int, status) -> None:
        self.ready = False
        pending, self._pending = self._pending, {}
        self._deploys.clear()
        for _, on_error, _ in pending.values():
            if on_error:
                on_error({"message": f"the worker exited (code {code})", "kind": "worker"})
        if code != 0:
            self.failed.emit(f"the worker exited with code {code}")
