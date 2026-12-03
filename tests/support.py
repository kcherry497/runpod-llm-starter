"""Shared test setup: offscreen Qt, isolated settings, event-loop helpers, fixtures.

Import this module before anything from PySide6 or llmstarter.ui. It never touches a real keyring or
credential: the keyring backend is the null backend, credential environment variables are removed from
this test process, and settings live in a throwaway temp directory. Tests never find or run the user's
cred-broker; tests needing one build a fake with `test_backend.fake_broker` and pass its path.
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional

_TMP = tempfile.mkdtemp(prefix="llmstarter-tests-")
atexit.register(shutil.rmtree, _TMP, True)

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TMP, "config")
os.environ.pop("QT_SCALE_FACTOR", None)
for _name in ("RUNPOD_API_KEY", "TS_API_KEY", "TS_OAUTH_CLIENT_ID", "TS_OAUTH_CLIENT_SECRET", "DOCKER_TOKEN"):
    os.environ.pop(_name, None)
os.environ.pop("CRED_CMD", None)
os.environ.pop("CRED_MANIFEST", None)
os.environ["CRED_BROKER_DIR"] = os.path.join(_TMP, "no-cred-broker")
os.environ["PATH"] = os.pathsep.join(
    d for d in os.environ.get("PATH", "").split(os.pathsep)
    if not (os.path.isfile(os.path.join(d or ".", "cred")) and os.access(os.path.join(d or ".", "cred"), os.X_OK)))

REPO = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from PySide6.QtCore import QElapsedTimer, QEventLoop, QSettings, QtMsgType, qInstallMessageHandler  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


def _qt_messages(kind: QtMsgType, context: object, message: str) -> None:
    """Drop the offscreen plugin's harmless "propagateSizeHints" notice; forward everything else."""
    if "propagateSizeHints" not in message:
        sys.stderr.write(message + "\n")


qInstallMessageHandler(_qt_messages)

_settings_counter = 0


def tmp_dir() -> str:
    """The per-run scratch directory (deleted at exit)."""
    return _TMP


def app(theme_name: str = "dark") -> QApplication:
    """The single QApplication for the test process, with the console theme applied."""
    instance = QApplication.instance()
    if instance is None:
        instance = QApplication(["llmstarter-tests"])
    from llmstarter.ui import theme
    if theme.current() != theme_name or not instance.styleSheet():
        theme.apply(instance, theme_name)
    return instance


def temp_settings() -> QSettings:
    """A fresh INI-backed QSettings in the scratch directory (never the user's real settings)."""
    global _settings_counter
    _settings_counter += 1
    return QSettings(os.path.join(_TMP, f"settings-{_settings_counter}.ini"), QSettings.Format.IniFormat)


def pump(ms: int = 50) -> None:
    """Process pending events for about `ms` milliseconds."""
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < ms:
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        time.sleep(0.005)


def wait_until(predicate: Callable[[], bool], timeout_ms: int = 8000) -> bool:
    """Pump the event loop until `predicate()` is true; False on timeout."""
    timer = QElapsedTimer()
    timer.start()
    while not predicate():
        if timer.elapsed() > timeout_ms:
            return False
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        time.sleep(0.005)
    return True


def make_context(command_factory: Optional[Callable[[str], list]] = None):
    """An AppContext on temp settings; no worker is started."""
    from llmstarter.ui.context import AppContext
    return AppContext(temp_settings(), command_factory=command_factory)


def fake_worker_command(*extra: str) -> list:
    """argv for the protocol-speaking fake worker in tests/fake_worker.py."""
    return [sys.executable, str(TESTS / "fake_worker.py"), *extra]


# ----- fixtures (shapes mirror runpodkit/tailscalekit + llmstarter.worker output) ---------------

POD_STARTER_RUNNING = {
    "id": "pod-run-1", "name": "llm-qwen3-8b-ab12", "image": "docker.io/kcherry/llm-starter-ollama:0.1.0",
    "cost": 0.27, "gpu": {"count": 1, "id": "NVIDIA RTX A5000"}, "status": "RUNNING",
    "runtime": {"uptime": 5400}, "startedAt": "2026-11-28T17:11:01.963Z",
    "actions": ["stop", "restart", "terminate"], "state": "RUNNING", "starter": True,
}
POD_STARTER_EXITED = {
    "id": "pod-exit-2", "name": "llm-llama3-2-3b-cd34", "image": "docker.io/kcherry/llm-starter-ollama:0.1.0",
    "cost": 0.27, "gpu": {"count": 1, "id": "NVIDIA GeForce RTX 3090"}, "status": "EXITED",
    "runtime": None, "actions": ["start", "terminate"], "state": "EXITED", "starter": True,
}
POD_OTHER_RUNNING = {
    "id": "pod-other-3", "name": "training-box", "image": "runpod/pytorch:2.2.0",
    "cost": 0.88, "gpu": {"count": 2, "id": "NVIDIA A40"}, "status": "RUNNING",
    "runtime": {"uptime": 200000}, "actions": ["stop", "restart", "terminate"], "state": "RUNNING",
    "starter": False,
}
FIXTURE_PODS = [POD_STARTER_RUNNING, POD_STARTER_EXITED, POD_OTHER_RUNNING]

FIXTURE_GPUS = [
    {"id": "NVIDIA RTX A5000", "displayName": "RTX A5000", "memoryInGb": 24, "price": 0.27, "stockStatus": "Low"},
    {"id": "NVIDIA GeForce RTX 3090", "displayName": "RTX 3090", "memoryInGb": 24, "price": 0.27,
     "stockStatus": "Medium"},
    {"id": "NVIDIA A40", "displayName": "A40", "memoryInGb": 48, "price": 0.35, "stockStatus": "High"},
]


def fixture_plan(tag: str = "qwen3:8b") -> dict:
    """A `plan` result as llmstarter.worker returns it."""
    from llmstarter import catalog
    entry = catalog.estimate(tag)
    return {"model": entry, "gpus": [dict(g) for g in FIXTURE_GPUS], **catalog.disk_plan(entry),
            "price_per_hr": FIXTURE_GPUS[0]["price"]}


READY_RESULT = {
    "pod_id": "abc123xyz", "hostname": "llm-qwen3-8b-ab12", "url": "http://[fd7a:115c:a1e0::5]:11434",
    "model": "qwen3:8b", "gpu": "NVIDIA RTX A5000", "price_per_hr": 0.27, "ip4": "100.64.0.5",
    "ip6": "fd7a:115c:a1e0::5", "tagged": True,
}

READY_EVENTS = [
    {"step": "mint_key", "status": "start", "message": "Minting a single-use Tailscale key…"},
    {"step": "mint_key", "status": "done", "message": "Key minted (single-use, expires in 45 min).", "tagged": True},
    {"step": "create_pod", "status": "start", "message": "Creating the pod (trying NVIDIA RTX A5000)…"},
    {"step": "create_pod", "status": "done", "message": "Pod abc123xyz on NVIDIA RTX A5000.",
     "pod_id": "abc123xyz", "gpu": "NVIDIA RTX A5000", "price_per_hr": 0.27},
    {"step": "wait_pod", "status": "start", "message": "Waiting for the pod to start (pulling the image)…"},
    {"step": "wait_pod", "status": "done", "message": "Pod is running."},
    {"step": "wait_tailnet", "status": "start", "message": "Waiting for llm-qwen3-8b-ab12 to join your tailnet…"},
    {"step": "wait_tailnet", "status": "done", "message": "On the tailnet as llm-qwen3-8b-ab12 (100.64.0.5).",
     "ip4": "100.64.0.5", "ip6": "fd7a:115c:a1e0::5"},
    {"step": "revoke_key", "status": "start", "message": "Revoking the auth key…"},
    {"step": "revoke_key", "status": "done", "message": "Key revoked."},
    {"step": "pull_model", "status": "start", "message": "Downloading qwen3:8b on the pod…"},
    {"step": "pull_model", "status": "done", "message": "qwen3:8b is loaded."},
    {"step": "ready", "status": "done", "message": "Ready: http://[fd7a:115c:a1e0::5]:11434", **READY_RESULT},
]
