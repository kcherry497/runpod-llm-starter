"""A fake llmstarter worker speaking docs/PROTOCOL.md over stdin/stdout (no credentials, no network).

Flags: --no-hello (never says hello), --crash-on-start (exit 3 immediately).
"""
from __future__ import annotations

import json
import sys
import threading
import time

LOCK = threading.Lock()
HELLO = {"version": "0.1.0-fake", "image": "fake/image:1", "runpod": True, "tailscale": True}
PODS = [
    {"id": "p1", "name": "llm-qwen3-8b-ab12", "state": "RUNNING", "status": "RUNNING", "cost": 0.27,
     "gpu": {"count": 1, "id": "NVIDIA RTX A5000"}, "runtime": {"uptime": 60}, "starter": True},
    {"id": "p2", "name": "llm-old-cd34", "state": "EXITED", "status": "EXITED", "cost": 0.27,
     "gpu": {"count": 1, "id": "NVIDIA RTX A5000"}, "runtime": None, "starter": True},
]
RESULT = {"pod_id": "p9", "hostname": "llm-qwen3-8b-zz99", "url": "http://[fd7a:115c:a1e0::9]:11434",
          "model": "qwen3:8b", "gpu": "NVIDIA RTX A5000", "price_per_hr": 0.27, "ip4": "100.64.0.9",
          "ip6": "fd7a:115c:a1e0::9", "tagged": True}


def write(message: dict) -> None:
    with LOCK:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()


def handle(request: dict) -> None:
    rid, method, params = request.get("id"), request.get("method"), request.get("params") or {}

    def ok(result: object) -> None:
        write({"id": rid, "ok": True, "result": result})

    def err(message: str, kind: str = "error") -> None:
        write({"id": rid, "ok": False, "error": {"message": message, "kind": kind}})

    def event(**data: object) -> None:
        write({"event": "deploy", "id": rid, "data": data})

    if method == "ping":
        ok(HELLO)
    elif method == "echo":
        ok(params)
    elif method == "sleep":
        time.sleep(float(params.get("seconds", 0.3)))
        ok({"slept": params.get("seconds")})
    elif method == "list_pods":
        ok(PODS)
    elif method == "check_credentials":
        ok({"runpod": {"ok": True, "detail": "RunPod API key works"},
            "tailscale": {"ok": True, "detail": "Tailscale credential works (3 devices)"}})
    elif method == "policy_check":
        ok({"default_allow": True})
    elif method == "deploy":
        event(step="mint_key", status="start", message="Minting…")
        if params.get("fail"):
            err(f"scripted {params['fail']}", str(params["fail"]))
            return
        event(step="mint_key", status="done", message="Key minted.")
        event(step="create_pod", status="done", message="Pod p9.", pod_id="p9", gpu="NVIDIA RTX A5000",
              price_per_hr=0.27)
        event(step="ready", status="done", message="Ready", **RESULT)
        ok(RESULT)
    elif method == "boom":
        err("scripted failure")
    elif method == "die":
        sys.stdout.flush()
        import os
        os._exit(int(params.get("exit_code", 5)))
    else:
        err(f"bad request: {method!r}")


def main(argv: list[str]) -> int:
    if "--crash-on-start" in argv:
        return 3
    if "--no-hello" not in argv:
        write({"event": "hello", "id": 0, "data": HELLO})
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        request = json.loads(raw)
        if request.get("method") == "shutdown":
            break
        threading.Thread(target=handle, args=(request,), daemon=True).start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
