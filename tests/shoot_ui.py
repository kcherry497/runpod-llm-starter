"""Headless screenshots of the console: `python tests/shoot_ui.py <out_dir>`.

Run with QT_SCALE_FACTOR=2 for 2× device-pixel-ratio images (test_screenshots.py does). Uses fixtures
only: no worker, no network, no credentials.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
_SCALE = os.environ.get("QT_SCALE_FACTOR")      # support clears it for unit tests; keep it for shots
import support  # noqa: E402

if _SCALE:
    os.environ["QT_SCALE_FACTOR"] = _SCALE

from llmstarter import creds  # noqa: E402


def main(out_dir: str) -> int:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    app = support.app("dark")
    from llmstarter.ui.mainwindow import MainWindow

    # Deterministic cred-broker state for the Credentials shot.
    with mock.patch.object(creds, "broker_installed", return_value=False), \
            mock.patch.object(creds, "broker_state", return_value={
                "command": None, "error": None, "listed": {},
                "entries": {n: {"entry": None, "stored": False} for n in creds.CREDENTIALS}}):
        ctx = support.make_context()
        window = MainWindow(ctx, auto_start=False)
    window.resize(1280, 800)
    window.show()
    support.pump(250)
    written: list[str] = []

    def shoot(name: str) -> None:
        support.pump(120)
        path = out / f"{name}.png"
        if not window.grab().save(str(path)):
            raise RuntimeError(f"could not save {path}")
        written.append(name)

    shoot("home")

    deploy = window.pages["deploy"]
    window.show_page("deploy")
    deploy.select_model("qwen3:8b")
    shoot("deploy_model")
    deploy.go_to(1)
    deploy.apply_plan(support.fixture_plan("qwen3:8b"))
    deploy.gpu_table.item(1, 0).setCheckState(deploy.gpu_table.item(1, 0).checkState().Checked)
    shoot("deploy_gpu")
    deploy.go_to(2)
    deploy.apply_policy({"default_allow": True})
    shoot("deploy_network")
    deploy.go_to(3)
    shoot("deploy_review")

    deploy.go_to(4)
    deploy.progress.start(model="qwen3:8b", tailscale=True, gpu_ids=["NVIDIA RTX A5000", "NVIDIA GeForce RTX 3090"])
    for event in support.READY_EVENTS[:6]:
        deploy.progress.handle_event(event)
    deploy.progress.handle_event({"step": "wait_tailnet", "status": "start",
                                  "message": "Waiting for llm-qwen3-8b-ab12 to join your tailnet…"})
    shoot("deploy_running")
    for event in support.READY_EVENTS[6:]:
        deploy.progress.handle_event(event)
    deploy.progress.handle_result(dict(support.READY_RESULT))
    shoot("deploy_ready")
    deploy.progress.start(model="qwen3:8b", tailscale=True, gpu_ids=["NVIDIA RTX A5000"])
    for event in support.READY_EVENTS[:3]:
        deploy.progress.handle_event(event)
    deploy.progress.handle_error({"kind": "unknown_outcome",
                                  "message": "POST /pods: create outcome UNKNOWN (connection reset)"})
    shoot("deploy_unknown")

    window.show_page("credentials")
    shoot("credentials")

    ctx.pods_updated.emit([dict(p) for p in support.FIXTURE_PODS])
    window.show_page("pods")
    window.pages["pods"].fill([dict(p) for p in support.FIXTURE_PODS])
    shoot("pods")

    window.show_page("chat")
    shoot("chat_empty")

    tailnet = window.pages["tailnet"]
    window.show_page("tailnet")
    tailnet.fill([
        {"hostname": "llm-qwen3-8b-ab12", "ip4": "100.64.0.5", "ip6": "fd7a:115c:a1e0::5",
         "connectedToControl": True, "lastSeen": "2026-12-01T20:00:00Z"},
        {"hostname": "llm-llama3-2-3b-cd34", "ip4": "100.64.0.6", "ip6": "fd7a:115c:a1e0::6",
         "connectedToControl": False, "lastSeen": "2026-11-30T20:00:00Z"},
        {"hostname": "llm-gemma3-12b-ef56", "ip4": "100.64.0.7", "ip6": "fd7a:115c:a1e0::7",
         "connectedToControl": False, "lastSeen": "2026-11-25T20:00:00Z"},
    ], [dict(p) for p in support.FIXTURE_PODS])
    shoot("tailnet")

    window.show_page("about")
    shoot("about")

    window.set_theme("light")
    window.show_page("home")
    shoot("home_light")
    window.show_page("deploy")
    shoot("deploy_ready_light")
    window.set_theme("dark")

    print(f"wrote {len(written)} files to {out}")
    window.close()
    app.processEvents()
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: python tests/shoot_ui.py <out_dir>", file=sys.stderr)
        raise SystemExit(2)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    raise SystemExit(main(sys.argv[1]))
