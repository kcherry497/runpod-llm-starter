"""Live end-to-end test through the real worker (the same JSON protocol the console uses).

    LLMSTARTER_E2E_BILLS=1 <credential wrapper> python scripts/e2e.py [model]

Deploys MODEL (default qwen2.5:0.5b) on the cheapest in-stock GPU, chats with it over the tailnet,
terminates the pod, and verifies nothing is left behind. Spends real money (a few cents).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

if os.environ.get("LLMSTARTER_E2E_BILLS") != "1":
    sys.exit("This deploys a real pod and bills your RunPod account. Set LLMSTARTER_E2E_BILLS=1 to run it.")

MODEL = sys.argv[1] if len(sys.argv) > 1 else "qwen2.5:0.5b"


class Worker:
    def __init__(self):
        self.p = subprocess.Popen([sys.executable, "-m", "llmstarter.worker"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True, bufsize=1)
        self.n = 0
        hello = json.loads(self.p.stdout.readline())
        print("worker:", hello["data"])

    def call(self, method, params=None, on_event=None):
        self.n += 1
        self.p.stdin.write(json.dumps({"id": self.n, "method": method, "params": params or {}}) + "\n")
        self.p.stdin.flush()
        while True:
            msg = json.loads(self.p.stdout.readline())
            if msg.get("id") != self.n:
                continue
            if "event" in msg:
                on_event and on_event(msg["data"])
                continue
            if not msg["ok"]:
                raise RuntimeError(json.dumps(msg["error"]))
            return msg["result"]

    def close(self):
        self.p.stdin.write('{"id": 0, "method": "shutdown"}\n')
        self.p.stdin.flush()
        self.p.wait(30)


t0 = time.time()
w = Worker()
creds = w.call("check_credentials")
print("credentials:", {k: v["ok"] for k, v in creds.items()})
print("policy:", w.call("policy_check"))
plan = w.call("plan", {"model": MODEL})
gpus = [g["id"] for g in plan["gpus"]]
print(f"plan: {MODEL} needs {plan['model']['min_vram_gb']} GB → {gpus} from ${plan['price_per_hr']}/hr, volume {plan['volume_gb']} GB")

marks = {}


def progress(e):
    marks.setdefault(f"{e['step']}:{e['status']}", round(time.time() - t0, 1))
    print(f"  [{time.time() - t0:6.1f}s] {e['step']:<13} {e['status']:<5} {e['message'][:110]}")


result = None
try:
    result = w.call("deploy", {"model": MODEL, "gpu_ids": gpus, "volume_gb": plan["volume_gb"],
                               "container_disk_gb": plan["container_disk_gb"], "tailscale": True,
                               "tag": "tag:llm-starter"}, on_event=progress)
    print("ready:", {k: result[k] for k in ("pod_id", "hostname", "gpu", "price_per_hr", "url", "tagged")})
    body = json.dumps({"model": MODEL, "stream": False, "messages": [
        {"role": "user", "content": "In one short sentence: what is a GPU?"}]}).encode()
    req = urllib.request.Request(result["url"] + "/api/chat", data=body,
                                 headers={"Content-Type": "application/json", "User-Agent": "llmstarter-e2e"})
    with urllib.request.urlopen(req, timeout=120) as r:
        reply = json.load(r)
    def tps(r):
        return r.get("eval_count", 0) / max(r.get("eval_duration", 1) / 1e9, 1e-9)
    print(f"chat over tailnet (cold): {reply['message']['content'][:100]!r}")
    print(f"  cold: eval_count={reply.get('eval_count')} eval_duration={reply.get('eval_duration')}ns "
          f"load_duration={reply.get('load_duration')}ns → {tps(reply):.1f} tok/s")
    with urllib.request.urlopen(urllib.request.Request(result["url"] + "/api/ps", headers={"User-Agent": "llmstarter-e2e"}), timeout=20) as r:
        for m in json.load(r).get("models", []):
            print(f"  /api/ps: {m.get('name')} size={m.get('size')} size_vram={m.get('size_vram')} "
                  f"→ {'GPU' if m.get('size_vram') else 'CPU ONLY'}")
    body2 = json.dumps({"model": MODEL, "stream": False, "messages": [
        {"role": "user", "content": "Count from one to twenty in words, comma separated."}]}).encode()
    req2 = urllib.request.Request(result["url"] + "/api/chat", data=body2,
                                  headers={"Content-Type": "application/json", "User-Agent": "llmstarter-e2e"})
    with urllib.request.urlopen(req2, timeout=120) as r:
        warm = json.load(r)
    print(f"  warm: eval_count={warm.get('eval_count')} eval_duration={warm.get('eval_duration')}ns → {tps(warm):.1f} tok/s")
finally:
    if result:
        print("terminate:", w.call("terminate", {"pod_id": result["pod_id"], "hostname": result["hostname"]}))
    elapsed = time.time() - t0
    pods = [p for p in w.call("list_pods") if p.get("name") == (result or {}).get("hostname")]
    devices = [d for d in w.call("list_devices") if d.get("hostname") == (result or {}).get("hostname")]
    print(f"left behind: pods={len(pods)} devices={len(devices)}")
    if result and result.get("price_per_hr"):
        print(f"elapsed {elapsed/60:.1f} min ≈ ${result['price_per_hr'] * elapsed / 3600:.3f} at ${result['price_per_hr']}/hr")
    print("timeline:", marks)
    w.close()
