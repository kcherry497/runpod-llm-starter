"""Deploy an Ollama model on a RunPod GPU and bring it onto the user's tailnet.

Money and key safety rules:
- The Tailscale auth key is minted immediately before create, single-use, expiring just after the
  start and join timeouts, and revoked as soon as the pod has joined (or on any failure).
- A create with an UNKNOWN outcome is never retried; the user is told to check their pods.
- Any failure or cancel after the pod exists terminates it and removes its tailnet device, so a
  half-finished deploy never keeps billing.
"""
from __future__ import annotations

import json
import random
import re
import string
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from runpodkit import RunPodError, pod_state
from tailscalekit import TailscaleError, device_ip

from . import DEFAULT_IMAGE, DEFAULT_TAG, __version__, catalog
from .journal import Journal

STEPS = ("mint_key", "create_pod", "wait_pod", "wait_tailnet", "revoke_key", "pull_model", "ready")
USER_AGENT = f"llmstarter/{__version__}"


class DeployError(RuntimeError):
    def __init__(self, message: str, kind: str = "error", **data: object) -> None:
        super().__init__(message)
        self.kind = kind          # "error" | "unknown_outcome" | "cancelled" | "capacity"
        self.data = data


class Cancelled(DeployError):
    def __init__(self) -> None:
        super().__init__("deploy cancelled", kind="cancelled")


def hostname_for(model: str, rand: Optional[str] = None) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", model.lower()).strip("-")[:30].strip("-") or "model"
    suffix = rand or "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(4))
    return f"llm-{slug}-{suffix}"


def http_json(url: str, timeout: float = 10) -> object:
    """GET a JSON document with a non-urllib User-Agent (the RunPod proxy blocks urllib's)."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def http_post_json(url: str, body: dict, timeout: float = 180) -> object:
    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def pick_gpus(gpus: list, min_vram_gb: float, limit: int = 4) -> list:
    """Cheapest in-stock GPU types with enough VRAM (stock "None" means none available now)."""
    fits = [g for g in gpus if g.get("memoryInGb", 0) >= min_vram_gb and g.get("stockStatus") not in (None, "None")]
    return fits[:limit]


class Deployer:
    def __init__(self, rp, ts, emit: Callable[..., None], *, image: str = DEFAULT_IMAGE,
                 sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 fetch_json: Callable[..., object] = http_json,
                 post_json: Callable[..., object] = http_post_json,
                 cancelled: Callable[[], bool] = lambda: False, journal: Optional[Journal] = None) -> None:
        self.rp, self.ts, self.emit, self.image = rp, ts, emit, image
        self.sleep, self.monotonic, self.now, self.fetch_json = sleep, monotonic, now, fetch_json
        self.post_json = post_json
        self.cancelled = cancelled
        self.journal = journal
        self.pod_id: Optional[str] = None
        self.key_id: Optional[str] = None
        self.hostname: Optional[str] = None
        self.device_id: Optional[str] = None

    # ----- helpers -----------------------------------------------------------------------

    def _step(self, step: str, status: str, message: str = "", **data: object) -> None:
        self.emit(step=step, status=status, message=message, **data)

    def _check_cancel(self) -> None:
        if self.cancelled():
            raise Cancelled()

    def _wait(self, seconds: float) -> None:
        end = self.monotonic() + seconds
        while self.monotonic() < end:
            self._check_cancel()
            self.sleep(min(1.0, end - self.monotonic()))

    def _revoke(self) -> bool:
        """Revoke the minted key (one retry). True if revoked or nothing to revoke."""
        if self.ts is None or self.key_id is None:
            return True
        key_id, self.key_id = self.key_id, None
        for attempt in (1, 2):
            try:
                self.ts.revoke_key(key_id)
                return True
            except TailscaleError as error:
                if attempt == 2:
                    self._step("revoke_key", "warn", f"Could not revoke the auth key ({error}); it is single-use "
                               f"and expires on its own. Revoke key {key_id} in the Tailscale admin console to be sure.")
                    return False
                self.sleep(2)
        return False

    def _journal(self, step: str, method: str, *args, **kwargs) -> None:
        """Journal writes are a safety net, never a reason to abandon a live pod."""
        if self.journal is None:
            return
        try:
            getattr(self.journal, method)(*args, **kwargs)
        except OSError as error:
            self._step(step, "warn", f"Could not write the deploy journal ({error}).")

    def cleanup(self) -> dict:
        """Terminate the pod, remove its tailnet device and revoke the key; best effort, reported."""
        report = {}
        self._revoke()
        if self.pod_id:
            try:
                report["terminate"] = self.rp.terminate(self.pod_id)
                self._journal("ready", "finished", self.pod_id, "cleaned", hostname=self.hostname)
            except RunPodError as error:
                # Leave the journal entry open: the pod may still exist and bill, so it is an orphan.
                report["terminate"] = f"FAILED: {error} — terminate pod {self.pod_id} by hand"
        if self.ts is not None and self.hostname:
            try:
                device_id = self.device_id
                if device_id is None:
                    device = self.ts.find_device(self.hostname)
                    device_id = device["id"] if device else None
                report["device"] = self.ts.delete_device(str(device_id)) if device_id else "none"
            except TailscaleError as error:
                report["device"] = f"FAILED: {error}"
        return report

    # ----- the flow ----------------------------------------------------------------------

    def run(self, model: str, gpu_ids: list, *, volume_gb: int, container_disk_gb: int = 20,
            tailscale: bool = True, tag: Optional[str] = DEFAULT_TAG,
            pod_timeout: float = 1800, tailnet_timeout: float = 600, model_timeout: float = 3600) -> dict:
        if not catalog.valid_tag(model):
            raise DeployError(f"not a valid Ollama model tag: {model!r}")
        if not gpu_ids:
            raise DeployError("no GPU types to try (none in stock with enough VRAM)", kind="capacity")
        if tailscale and self.ts is None:
            raise DeployError("Tailscale is selected but no Tailscale credential is available")
        self.hostname = hostname_for(model)
        try:
            return self._run(model, gpu_ids, volume_gb, container_disk_gb, tailscale, tag,
                             pod_timeout, tailnet_timeout, model_timeout)
        except Cancelled:
            report = self.cleanup()
            self._step("ready", "cancelled", "Deploy cancelled; cleaned up.", cleanup=report)
            raise
        except DeployError as error:
            if error.kind == "unknown_outcome":
                self._revoke()            # never terminate a pod we can't identify; never re-create
                raise
            report = self.cleanup()
            error.data["cleanup"] = report
            raise
        except (RunPodError, TailscaleError) as error:
            report = self.cleanup()
            raise DeployError(str(error), cleanup=report) from error
        except Exception as error:      # anything unexpected: still tear down what we created
            report = self.cleanup()
            raise DeployError(f"{type(error).__name__}: {error}", cleanup=report) from error

    def _run(self, model, gpu_ids, volume_gb, container_disk_gb, tailscale, tag,
             pod_timeout, tailnet_timeout, model_timeout) -> dict:
        # Keep the model in VRAM for 30 min between chats (Ollama's default unloads after 5).
        env = {"OLLAMA_MODEL": model, "TS_HOSTNAME": self.hostname, "OLLAMA_KEEP_ALIVE": "30m"}
        tagged = False
        mint_time = self.now() - timedelta(seconds=30)

        # 1. Key: tagged (survives stop/start) if the tag is owned, else ephemeral.
        # The key must outlive a cold image pull plus the join; it is revoked the moment the pod joins.
        expiry = int(pod_timeout + tailnet_timeout) + 300
        if tailscale:
            self._step("mint_key", "start", "Minting a single-use Tailscale key…")
            key = None
            if tag:
                try:
                    key = self.ts.create_auth_key(tags=[tag], ephemeral=False, expiry_seconds=expiry,
                                                  description="llmstarter")
                    tagged = True
                except TailscaleError as error:
                    if error.status not in (400, 403):
                        raise
                    self._step("mint_key", "warn",
                               f"{tag} is not owned in your tailnet policy; using an ephemeral key instead "
                               "(the pod leaves the tailnet when stopped). See the README's policy snippet.")
            if key is None:
                key = self.ts.create_auth_key(ephemeral=True, expiry_seconds=expiry, description="llmstarter")
            self.key_id = key["id"]
            env["TS_AUTHKEY"] = key["key"]
            key = None
            self._step("mint_key", "done", f"Key minted (single-use, expires in {expiry // 60} min).", tagged=tagged)
        else:
            env["LLMSTARTER_PUBLIC"] = "1"
        self._check_cancel()

        # 2. Create, with the money-safe GPU fallback in runpodkit.
        body = {"name": self.hostname, "image": self.image, "cloud": "SECURE", "disk": container_disk_gb,
                "mounts": {"persistent": {"size": volume_gb, "path": "/workspace"}},
                "ports": [] if tailscale else ["11434/http"], "env": env}
        self._step("create_pod", "start", f"Creating the pod (trying {', '.join(gpu_ids)})…")
        # Journal the intent first: if this process dies mid-create, or the outcome is unknown, the
        # orphans check finds the pod by its unique name.
        self._journal("create_pod", "creating", self.hostname)
        try:
            pod = self.rp.create(body, gpu_ids=list(gpu_ids))
        except RunPodError as error:
            if "outcome UNKNOWN" in str(error):
                raise DeployError(str(error), kind="unknown_outcome") from error
            self._journal("create_pod", "finished", None, "refused", hostname=self.hostname)
            kind = "capacity" if error.status == 400 else "error"
            raise DeployError(f"RunPod refused the pod: {error}", kind=kind) from error
        finally:
            env.pop("TS_AUTHKEY", None)
            body = None
        self.pod_id = pod.get("id")
        if self.pod_id:
            self._journal("create_pod", "created", self.pod_id, self.hostname)
        gpu = (pod.get("gpu") or {}).get("id") or gpu_ids[0]
        price = pod.get("cost") or pod.get("costPerHr")
        self._step("create_pod", "done", f"Pod {self.pod_id} on {gpu}.", pod_id=self.pod_id, gpu=gpu, price_per_hr=price)

        # 3. Running.
        self._step("wait_pod", "start", "Waiting for the pod to start (pulling the image; a cold pull can take several minutes)…")
        self._wait_running(pod_timeout)
        self._step("wait_pod", "done", "Pod is running.")
        self._check_cancel()

        if not tailscale:
            url = f"https://{self.pod_id}-11434.proxy.runpod.net"
            return self._wait_model(model, url, model_timeout, gpu, price, None, None, tagged=False)

        # 4. Tailnet.
        self._step("wait_tailnet", "start", f"Waiting for {self.hostname} to join your tailnet…")
        device = self._wait_tailnet(tailnet_timeout, mint_time)
        self.device_id = device.get("id")
        ip4, ip6 = device_ip(device), device_ip(device, 6)
        self._step("wait_tailnet", "done", f"On the tailnet as {self.hostname} ({ip4}).", ip4=ip4, ip6=ip6)

        # 5. The key has done its job.
        self._step("revoke_key", "start", "Revoking the auth key…")
        if self._revoke():
            self._step("revoke_key", "done", "Key revoked.")

        if not ip6:
            raise DeployError("the device has no tailnet IPv6 address (needed to reach Ollama)")
        return self._wait_model(model, f"http://[{ip6}]:11434", model_timeout, gpu, price, ip4, ip6, tagged)

    # Own polling loops (not the kits' blocking waits) so Cancel is honoured within seconds.

    def _wait_running(self, timeout: float) -> None:
        start = self.monotonic()
        next_note = start + 60
        while True:
            self._check_cancel()
            try:
                state = pod_state(self.rp.get_pod(self.pod_id))
            except RunPodError as error:
                if error.status is not None and error.status < 500 and error.status != 429:
                    raise
                state = "UNKNOWN"
            if state == "RUNNING":
                return
            if state in ("EXITED", "TERMINATED", "NOTFOUND"):
                raise DeployError(f"the pod stopped while starting (state {state})")
            now = self.monotonic()
            if now - start >= timeout:
                raise DeployError(f"pod did not start in {timeout:g}s")
            if now >= next_note:
                self._step("wait_pod", "progress", f"Still starting ({now - start:.0f}s; usually the image pull)…")
                next_note = now + 60
            self._wait(10)

    def _wait_tailnet(self, timeout: float, created_after: datetime) -> dict:
        start = self.monotonic()
        while True:
            self._check_cancel()
            try:
                device = self.ts.find_device(self.hostname, created_after=created_after)
            except TailscaleError as error:
                if error.status is not None and error.status < 500 and error.status != 429:
                    raise
                device = None
            if device is not None and device.get("connectedToControl") is True and device_ip(device):
                return device
            if self.monotonic() - start >= timeout:
                raise DeployError(f"the pod did not join the tailnet in {timeout:g}s")
            self._wait(5)

    def _wait_model(self, model, url, timeout, gpu, price, ip4, ip6, tagged) -> dict:
        self._step("pull_model", "start", f"Downloading {model} on the pod…")
        deadline = self.monotonic() + timeout
        wanted = model if ":" in model else model + ":latest"
        while True:
            self._check_cancel()
            try:
                tags = self.fetch_json(url + "/api/tags")
                names = {m.get("name") for m in (tags or {}).get("models", []) if isinstance(m, dict)}
                if wanted in names or model in names:
                    break
            except (urllib.error.URLError, OSError, ValueError):
                pass
            if self.monotonic() >= deadline:
                raise DeployError(f"{model} was not ready after {timeout:g}s")
            self._wait(10)
        # Warm up: the first request loads the model into VRAM and compiles CUDA kernels, so do it now
        # instead of on the user's first chat. It must generate several tokens: prompt processing and
        # token generation compile separately. A 1-token warm-up left ≈12 s of compiling for the first
        # chat (3.4 tok/s, then 384 tok/s; qwen2.5:0.5b on an RTX A4000, measured 2026-12-02).
        self._step("pull_model", "progress", f"Loading {model} into GPU memory…")
        try:
            self._check_cancel()
            self.post_json(url + "/api/generate", {"model": model, "prompt": "Count from 1 to 10.", "stream": False,
                                                   "options": {"num_predict": 16}, "keep_alive": "30m"},
                           timeout=300)     # ≈100 s for a 0.5B model on an A4000 (measured); big models take longer
        except (urllib.error.URLError, OSError, ValueError) as error:
            self._step("pull_model", "warn", f"Warm-up request failed ({error}); the first chat may be slow.")
        self._check_cancel()          # the warm-up blocks; a Cancel pressed meanwhile still tears down
        result = {"pod_id": self.pod_id, "hostname": self.hostname, "url": url, "model": model,
                  "gpu": gpu, "price_per_hr": price, "ip4": ip4, "ip6": ip6, "tagged": tagged}
        self._step("pull_model", "done", f"{model} is loaded.")
        self._step("ready", "done", f"Ready: {url}", **result)
        self._journal("ready", "finished", self.pod_id, "ready", hostname=self.hostname)
        self.pod_id = None        # success: the pod is the user's now, cleanup() must not touch it
        return result
