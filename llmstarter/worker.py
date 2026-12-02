"""The credential-holding worker. The GUI never sees a key: it launches this process under
`cred exec` (or the keyring shim), then talks JSON lines over stdin/stdout.

Request:  {"id": 1, "method": "list_pods", "params": {}}
Reply:    {"id": 1, "ok": true, "result": ...}  |  {"id": 1, "ok": false, "error": {"message", "kind"}}
Event:    {"event": "deploy", "id": 7, "data": {"step", "status", "message", ...}}   (deploy progress)
See docs/PROTOCOL.md.
"""
from __future__ import annotations

import json
import os
import signal
import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

from runpodkit import RunPod, RunPodError, pod_state
from tailscalekit import Tailscale, TailscaleError, device_ip, policy_allows_all, public_device, redact

from . import DEFAULT_IMAGE, __version__, catalog
from .deploy import Deployer, DeployError, pick_gpus
from .journal import Journal

_HIDDEN_POD_FIELDS = ("env",)


class Worker:
    def __init__(self, write: Callable[[dict], None], *, rp_factory=RunPod, ts_factory=Tailscale,
                 deployer_factory=Deployer, journal: Optional[Journal] = None) -> None:
        self.write = write
        self.rp_factory, self.ts_factory, self.deployer_factory = rp_factory, ts_factory, deployer_factory
        self._rp = None
        self._ts = None
        self._cancel: dict[int, threading.Event] = {}
        self._active: dict[int, object] = {}       # request id -> Deployer, while a deploy runs
        self.image = os.environ.get("LLMSTARTER_IMAGE") or DEFAULT_IMAGE
        self.journal = journal or Journal()

    # Lazily built so a missing credential becomes a clear per-call error, not a dead worker.
    def rp(self):
        if self._rp is None:
            self._rp = self.rp_factory()
        return self._rp

    def ts(self, required: bool = True):
        if self._ts is None:
            try:
                self._ts = self.ts_factory()
            except TailscaleError:
                if required:
                    raise
                return None
        return self._ts

    # ----- methods ------------------------------------------------------------------------

    def m_ping(self, params: dict) -> dict:
        return {"version": __version__, "image": self.image,
                "runpod": bool(os.environ.get("RUNPOD_API_KEY")),
                "tailscale": bool(os.environ.get("TS_API_KEY") or os.environ.get("TS_OAUTH_CLIENT_SECRET"))}

    def m_check_credentials(self, params: dict) -> dict:
        out = {}
        try:
            self.rp().list_pods()
            out["runpod"] = {"ok": True, "detail": "RunPod API key works"}
        except (RunPodError, ValueError, TypeError) as error:
            out["runpod"] = {"ok": False, "detail": str(error)}
        try:
            count = len(self.ts().list_devices())
            out["tailscale"] = {"ok": True, "detail": f"Tailscale credential works ({count} devices)"}
        except (TailscaleError, ValueError, TypeError) as error:
            out["tailscale"] = {"ok": False, "detail": str(error)}
        return out

    def m_models(self, params: dict) -> list:
        return catalog.MODELS

    def m_gpu_types(self, params: dict) -> list:
        gpus = self.rp().gpu_types(secure_cloud=bool(params.get("secure_cloud", True)))
        minimum = float(params.get("min_vram") or 0)
        return [g for g in gpus if g["memoryInGb"] >= minimum]

    def m_plan(self, params: dict) -> dict:
        entry = catalog.estimate(str(params.get("model", "")))
        gpus = pick_gpus(self.rp().gpu_types(secure_cloud=True), entry["min_vram_gb"])
        return {"model": entry, "gpus": gpus, **catalog.disk_plan(entry),
                "price_per_hr": gpus[0]["price"] if gpus else None}

    def m_policy_check(self, params: dict) -> dict:
        return {"default_allow": policy_allows_all(self.ts().get_policy())}

    def m_deploy(self, params: dict, request_id: int) -> dict:
        cancel = self._cancel.setdefault(request_id, threading.Event())
        tailscale = bool(params.get("tailscale", True))

        def emit(**data):
            try:
                self.write({"event": "deploy", "id": request_id, "data": data})
            except (OSError, ValueError):     # the GUI is gone: stop, but let cleanup finish
                cancel.set()

        deployer = self.deployer_factory(self.rp(), self.ts() if tailscale else self.ts(required=False),
                                         emit, image=params.get("image") or self.image, cancelled=cancel.is_set,
                                         journal=self.journal)
        self._active[request_id] = deployer
        try:
            return deployer.run(str(params["model"]), list(params.get("gpu_ids") or []),
                                volume_gb=int(params.get("volume_gb", 40)),
                                container_disk_gb=int(params.get("container_disk_gb", 20)),
                                tailscale=tailscale, tag=params.get("tag"))
        finally:
            self._active.pop(request_id, None)
            self._cancel.pop(request_id, None)

    def m_cancel(self, params: dict) -> dict:
        event = self._cancel.get(int(params["deploy_id"]))
        if event is None:
            return {"cancelled": False}
        event.set()
        return {"cancelled": True}

    def m_orphans(self, params: dict) -> list:
        """Pods a deploy created but never finished (its process died), that still exist and are
        not terminated. Deploys still running here or in another live console are skipped; entries
        whose pod is gone are closed in the journal."""
        active = {getattr(d, "hostname", None) for d in list(self._active.values())}
        orphans = []
        for entry in self.journal.unfinished():
            hostname, pod_id, pid = entry.get("hostname"), entry.get("pod_id"), entry.get("pid")
            if hostname in active or (pid and pid != os.getpid() and _alive(pid)):
                continue
            pod = self.rp().get_pod(pod_id) if pod_id else (self.rp().find_pod(hostname) if hostname else None)
            state = pod_state(pod) if pod else "NOTFOUND"
            if state in ("TERMINATED", "NOTFOUND"):
                self.journal.finished(pod_id, "gone", hostname=hostname)
                continue
            orphans.append({"pod_id": pod_id or pod.get("id"), "hostname": hostname, "state": state,
                            "cost": (pod or {}).get("cost") or (pod or {}).get("costPerHr"),
                            "created_ts": entry.get("ts")})
        return orphans

    def m_list_pods(self, params: dict) -> list:
        pods = []
        for pod in self.rp().list_pods():
            if pod_state(pod) == "TERMINATED":
                continue
            clean = {k: v for k, v in pod.items() if k not in _HIDDEN_POD_FIELDS}
            clean["state"] = pod_state(pod)
            clean["starter"] = str(pod.get("name", "")).startswith("llm-") and \
                str(pod.get("image", "")).split(":")[0].endswith("llm-starter-ollama")
            pods.append(clean)
        return pods

    def m_pod_action(self, params: dict) -> dict:
        action, pod_id = params.get("action"), params.get("pod_id")
        if action not in ("start", "stop"):
            raise ValueError("action must be start or stop")
        pod = (self.rp().start if action == "start" else self.rp().stop)(pod_id)
        return {"state": pod_state(pod)}

    def m_terminate(self, params: dict) -> dict:
        pod_id, hostname = params.get("pod_id"), params.get("hostname")
        result = {"terminate": self.rp().terminate(pod_id)}
        ts = self.ts(required=False)
        if hostname and ts is not None:
            device = ts.find_device(hostname)
            result["device"] = ts.delete_device(str(device["id"])) if device else "none"
        return result

    def m_list_devices(self, params: dict) -> list:
        prefix = params.get("prefix", "llm-")
        devices = []
        for device in self.ts().list_devices():
            if str(device.get("hostname", "")).startswith(prefix):
                item = public_device(device)
                item["ip4"], item["ip6"] = device_ip(device), device_ip(device, 6)
                devices.append(item)
        return devices

    def m_delete_device(self, params: dict) -> dict:
        ts = self.ts()
        device = ts.find_device(str(params["hostname"]))
        return {"status": ts.delete_device(str(device["id"])) if device else 404}

    # ----- dispatch -----------------------------------------------------------------------

    LONG = {"deploy"}

    def handle(self, request: dict) -> Optional[dict]:
        request_id = request.get("id")
        method = request.get("method")
        params = request.get("params") or {}
        handler = getattr(self, f"m_{method}", None)
        if not isinstance(request_id, int) or handler is None or not isinstance(params, dict):
            return {"id": request_id, "ok": False, "error": {"message": f"bad request: {method!r}", "kind": "error"}}
        try:
            result = handler(params, request_id) if method in self.LONG else handler(params)
            return {"id": request_id, "ok": True, "result": result}
        except DeployError as error:
            return {"id": request_id, "ok": False,
                    "error": {"message": _clean(str(error)), "kind": error.kind, **_jsonable(error.data)}}
        except (RunPodError, TailscaleError, ValueError, TypeError, KeyError) as error:
            kind = "auth" if getattr(error, "status", None) in (401, 403) else "error"
            return {"id": request_id, "ok": False, "error": {"message": _clean(str(error)), "kind": kind}}
        except Exception as error:     # never kill the worker on one bad call
            return {"id": request_id, "ok": False,
                    "error": {"message": _clean(f"{type(error).__name__}: {error}"), "kind": "error",
                              "trace": _clean(traceback.format_exc()[-600:])}}


def _alive(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, ValueError, OverflowError):
        return False
    return True


def _clean(text: str) -> str:
    return redact(text, os.environ.get("RUNPOD_API_KEY"), os.environ.get("TS_API_KEY"),
                  os.environ.get("TS_OAUTH_CLIENT_SECRET"))


def _jsonable(data: dict) -> dict:
    return json.loads(json.dumps(data, default=str))


def main() -> int:
    lock = threading.Lock()
    out = sys.stdout
    stop = threading.Event()

    def write(message: dict) -> None:
        line = _clean(json.dumps(message, default=str))
        with lock:
            out.write(line + "\n")
            out.flush()

    worker = Worker(write)

    # A closing terminal/session sends SIGHUP or SIGTERM: cancel in-flight deploys so they tear down
    # what they created instead of leaving a billing pod. (SIGKILL can't be caught; the journal and
    # the `orphans` method cover that case.)
    def on_signal(signum, frame):
        stop.set()
        for event in list(worker._cancel.values()):
            event.set()
        try:
            os.close(sys.stdin.fileno())    # the blocked readline then fails and the loop ends
        except (OSError, ValueError):
            pass

    for name in ("SIGTERM", "SIGHUP", "SIGINT"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), on_signal)

    write({"event": "hello", "id": 0, "data": worker.m_ping({})})
    pool = ThreadPoolExecutor(max_workers=8)
    for raw in _lines(sys.stdin, stop):
        raw = raw.strip()
        if not raw:
            continue
        try:
            request = json.loads(raw)
        except ValueError:
            request = None
        if not isinstance(request, dict):
            write({"id": None, "ok": False, "error": {"message": "invalid request", "kind": "error"}})
            continue
        if request.get("method") == "shutdown":
            break
        if request.get("method") == "deploy" and isinstance(request.get("id"), int):
            # Create the cancel event now, so a signal that arrives before the thread starts still
            # reaches this deploy.
            event = worker._cancel.setdefault(request["id"], threading.Event())
            if stop.is_set():
                event.set()
        pool.submit(lambda r=request: (lambda reply: reply and write(reply))(worker.handle(r)))
    for event in list(worker._cancel.values()):
        event.set()
    pool.shutdown(wait=True)
    return 0


def _lines(stream, stop: threading.Event):
    while not stop.is_set():
        try:
            raw = stream.readline()
        except (ValueError, OSError):       # stdin closed by the signal handler
            return
        if not raw:
            return
        yield raw


if __name__ == "__main__":
    raise SystemExit(main())
