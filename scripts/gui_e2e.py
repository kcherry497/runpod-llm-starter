"""Live click-through of the console GUI: `LLMSTARTER_E2E_BILLS=1 python scripts/gui_e2e.py <out_dir> [model]`.

THIS BILLS (refuses to run without LLMSTARTER_E2E_BILLS=1; GUI_E2E_DRY=1 is a free rehearsal). It drives the real MainWindow (offscreen) with real mouse clicks and dialogs:
Home → Deploy tile → model card → GPU plan → network check → Deploy (confirms "Start billing?")
→ Ready → Chat now → one chat message → My Pods → Terminate (typed confirm) → close.
It then checks the RunPod and Tailscale APIs: pod gone, tailnet device gone, minted keys unusable.

Credentials come from the environment (env backend): RUNPOD_API_KEY and TS_API_KEY (or a Tailscale
OAuth client). Settings live in a throwaway INI, never your real console settings. If anything
fails, a finally block terminates the pod by id or hostname and removes its tailnet device.
Screenshots and report.json land in <out_dir>.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QMessageBox, QPushButton  # noqa: E402

if len(sys.argv) < 2 or not (os.environ.get("LLMSTARTER_E2E_BILLS") == "1" or os.environ.get("GUI_E2E_DRY") == "1"):
    sys.exit("usage: LLMSTARTER_E2E_BILLS=1 python scripts/gui_e2e.py <out_dir> [model]\n"
             "This deploys a real pod and bills your RunPod account. GUI_E2E_DRY=1 rehearses for free\n"
             "(it answers the billing dialog with Cancel).")
DEADLINE = time.monotonic() + 45 * 60        # hard cap for the whole run
OUT = Path(sys.argv[1])
MODEL = sys.argv[2] if len(sys.argv) > 2 else "qwen2.5:0.5b"
REPORT: dict = {"model": MODEL, "steps": [], "events": [], "started": datetime.now(timezone.utc).isoformat()}
STATE: dict = {"pod_id": None, "hostname": None, "terminated_in_gui": False}


def log(message: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)
    REPORT["steps"].append(f"{stamp} {message}")


def pump(ms: int = 50) -> None:
    end = time.monotonic() + ms / 1000
    while time.monotonic() < end:
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        time.sleep(0.005)


def wait_until(predicate, seconds: float, what: str, every: float = 0.1) -> None:
    end = min(time.monotonic() + seconds, DEADLINE)
    while time.monotonic() < end:
        if predicate():
            return
        pump(int(every * 1000))
    raise TimeoutError(f"timed out after {seconds:.0f}s waiting for {what}")


def click(widget) -> None:
    if not widget.isVisible() or not widget.isEnabled():
        raise RuntimeError(f"cannot click {widget!r}: visible={widget.isVisible()} enabled={widget.isEnabled()}")
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, widget.rect().center())
    pump(150)


def shoot(window, name: str) -> None:
    pump(200)
    path = OUT / f"{len(list(OUT.glob('*.png'))) + 1:02d}_{name}.png"
    window.grab().save(str(path))
    log(f"screenshot {path.name}")


def answer_dialog(title: str, button_text: str, typed: str | None = None) -> dict:
    """Arm a timer that finds the next modal dialog titled `title`, screenshots it, optionally types
    `typed` into its line edit, and clicks the button labelled `button_text` (real mouse clicks)."""
    seen: dict = {"done": False}

    def poll() -> None:
        dialog = QApplication.activeModalWidget()
        if dialog is None or dialog.windowTitle() != title:
            QTimer.singleShot(100, poll)
            return
        dialog.grab().save(str(OUT / f"dialog_{title.replace(' ', '_').replace('?', '')}.png"))
        if typed is not None:
            edit = dialog.findChild(QLineEdit, "typedConfirmEdit")
            edit.setFocus()
            QTest.keyClicks(edit, typed)
        buttons = [b for b in dialog.findChildren(QPushButton) if b.text().replace("&", "") == button_text]
        if not buttons:
            log(f"dialog {title!r}: no button {button_text!r}; rejecting")
            dialog.reject()
        else:
            QTest.mouseClick(buttons[0], Qt.MouseButton.LeftButton)
            log(f"dialog {title!r}: clicked {button_text!r}")
        seen["done"] = True

    QTimer.singleShot(100, poll)
    return seen


def run(window, ctx) -> None:
    home, deploy, chat, pods = (window.pages[k] for k in ("home", "deploy", "chat", "pods"))
    wait_until(ctx.is_running, 60, "the worker to start")
    REPORT["worker_pid"] = ctx.client.process.processId()
    log(f"worker running (pid {REPORT['worker_pid']}, image {ctx.worker_info.get('image')})")
    REPORT["image"] = ctx.worker_info.get("image")
    shoot(window, "home")

    click(home.tiles["deploy"])
    wait_until(lambda: window._current == "deploy", 5, "the deploy page")
    click(deploy.model_cards[MODEL])
    if not deploy.next_button.isEnabled():
        raise RuntimeError("Next stayed disabled after choosing a model")
    shoot(window, "model")

    click(deploy.next_button)
    wait_until(lambda: bool(deploy.plan) and bool(deploy.selected_gpu_ids()), 90, "the live GPU plan")
    # Stock moves fast: give the deploy fallbacks like a careful user would (up to 4, cheapest first).
    if deploy.gpu_table.rowCount() < 3 and deploy._more_button.isVisible() and deploy._more_button.isEnabled():
        rows = deploy.gpu_table.rowCount()
        click(deploy._more_button)
        try:
            wait_until(lambda: deploy.gpu_table.rowCount() > rows, 30, "more GPUs")
        except TimeoutError:
            log("no extra GPU types offered")
    for row in range(min(4, deploy.gpu_table.rowCount())):
        deploy.gpu_table.item(row, 0).setCheckState(Qt.CheckState.Checked)
    pump(150)
    gpus = deploy._selected_gpus()
    REPORT["gpus_checked"] = [{"id": g["id"], "price": g.get("price")} for g in gpus]
    log(f"plan: {REPORT['gpus_checked']}")
    shoot(window, "gpu")

    click(deploy.next_button)
    wait_until(lambda: deploy._policy_checked and deploy.policy_notice.property("notice") in ("warning", "success")
               and deploy.next_button.isEnabled(), 60, "the tailnet policy check")
    REPORT["policy_notice"] = deploy.policy_notice.property("notice")
    shoot(window, "network")

    click(deploy.next_button)
    REPORT["price_caption"] = deploy._price_text()[0]
    shoot(window, "review")

    # Record pod id / hostname from progress events (wraps the bound method start_deploy passes on).
    original = deploy.progress.handle_event

    def on_event(event: dict) -> None:
        data = event if isinstance(event, dict) else {}
        REPORT["events"].append({k: data.get(k) for k in ("step", "status", "message")})
        for key in ("pod_id", "hostname"):
            if data.get(key) and not STATE.get(key):
                STATE[key] = data[key]
                log(f"{key} = {data[key]}")
        original(event)

    deploy.progress.handle_event = on_event
    if os.environ.get("GUI_E2E_DRY") == "1":     # free rehearsal: answer the money dialog with Cancel
        armed = answer_dialog("Start billing?", "Cancel")
        click(deploy.deploy_button)
        wait_until(lambda: armed["done"], 10, "the Start billing? dialog")
        if deploy.progress.state == "running" or ctx.active_deploys:
            raise RuntimeError("Cancel in the billing dialog still started a deploy")
        log("DRY RUN: billing dialog cancelled; nothing deployed")
        STATE["terminated_in_gui"] = True
        return
    armed = answer_dialog("Start billing?", "Deploy")
    t0 = time.monotonic()
    click(deploy.deploy_button)
    wait_until(lambda: armed["done"], 10, "the Start billing? dialog")
    wait_until(lambda: deploy.progress.state == "running", 10, "the progress view")
    shoot(window, "deploying")

    wait_until(lambda: deploy.progress.state != "running", 35 * 60, "the deploy to finish", every=1.0)
    REPORT["deploy_seconds"] = round(time.monotonic() - t0, 1)
    result = dict(getattr(deploy.progress, "_result", {}) or {})
    REPORT["result"] = {k: result.get(k) for k in ("pod_id", "hostname", "url", "model", "gpu", "price_per_hr",
                                                    "tagged")}
    STATE["pod_id"] = STATE["pod_id"] or result.get("pod_id")
    STATE["hostname"] = STATE["hostname"] or result.get("hostname")
    shoot(window, f"deploy_{deploy.progress.state}")
    if deploy.progress.state != "ready":
        raise RuntimeError(f"deploy ended in state {deploy.progress.state}")
    log(f"READY in {REPORT['deploy_seconds']}s: {REPORT['result']}")

    click(deploy.progress.chat_button)
    wait_until(lambda: window._current == "chat", 5, "the chat page")
    REPORT["chat_url"] = chat.url_combo.currentText()
    if REPORT["chat_url"] != result.get("url"):
        raise RuntimeError(f"chat URL {REPORT['chat_url']!r} != deploy URL {result.get('url')!r}")
    chat.input.setFocus()
    QTest.keyClicks(chat.input, "In one short sentence, what is a GPU?")
    click(chat.send_button)
    wait_until(lambda: chat.is_streaming(), 5, "the chat stream to start")
    wait_until(lambda: not chat.is_streaming(), 180, "the chat reply")
    bubbles = chat._bubbles()
    reply = bubbles[-1] if bubbles else None
    REPORT["chat_reply"] = reply.text.text() if reply else None
    REPORT["chat_role"] = reply.role if reply else None
    REPORT["chat_stats"] = chat.stats_label.text()
    log(f"chat reply ({REPORT['chat_role']}): {REPORT['chat_reply']!r} | {REPORT['chat_stats']}")
    shoot(window, "chat")
    if not reply or reply.role != "assistant" or not REPORT["chat_reply"].strip():
        raise RuntimeError("no assistant reply")

    click(window.back_button)
    click(home.tiles["pods"])
    wait_until(lambda: window._current == "pods", 5, "the pods page")
    wait_until(lambda: any(pods._row_id(r) == STATE["pod_id"] for r in range(pods.table.rowCount())), 90,
               "the new pod in My Pods")
    pods.select_pod(STATE["pod_id"])
    pump(200)
    row = next(r for r in range(pods.table.rowCount()) if pods._row_id(r) == STATE["pod_id"])
    REPORT["pods_row_kind"] = pods.row_kind(row)
    shoot(window, "pods")
    name = str(pods.selected_pod().get("name") or STATE["pod_id"])
    armed = answer_dialog("Terminate pod", "Terminate", typed=name)
    click(pods.terminate_button)
    wait_until(lambda: armed["done"], 10, "the typed-confirm dialog")
    wait_until(lambda: not any(pods._row_id(r) == STATE["pod_id"] for r in range(pods.table.rowCount())), 120,
               "the pod to leave My Pods")
    STATE["terminated_in_gui"] = True
    log("terminated from My Pods")
    shoot(window, "pods_after")


def api_checks(started: datetime) -> None:
    from runpodkit import RunPod, pod_state
    from tailscalekit import Tailscale
    rp, ts = RunPod(), Tailscale()
    pod = rp.get_pod(STATE["pod_id"]) if STATE["pod_id"] else None
    REPORT["api_pod_state"] = pod_state(pod) if pod else "NOTFOUND"
    device = ts.find_device(STATE["hostname"]) if STATE["hostname"] else None
    REPORT["api_device"] = device.get("hostname") if device else None
    usable = []
    for key in ts.list_keys():
        detail = ts.get_key(str(key["id"])) or {}
        created = str(detail.get("created") or "")
        if detail.get("description") == "llmstarter" and created >= started.isoformat()[:19]:
            if not ts.key_revoked(str(key["id"])):
                usable.append(str(key["id"]))
    REPORT["api_usable_test_keys"] = usable
    log(f"API: pod={REPORT['api_pod_state']} device={REPORT['api_device']} usable_keys={usable}")


def safety_cleanup() -> None:
    """Terminate whatever this run created, by id or hostname, if the GUI didn't."""
    if STATE["terminated_in_gui"] or not (STATE["pod_id"] or STATE["hostname"]):
        return
    from runpodkit import RunPod
    from tailscalekit import Tailscale
    rp = RunPod()
    pod = rp.get_pod(STATE["pod_id"]) if STATE["pod_id"] else rp.find_pod(STATE["hostname"])
    if pod:
        log(f"SAFETY: terminating {pod.get('id')} -> {rp.terminate(pod['id'])}")
    if STATE["hostname"]:
        ts = Tailscale()
        device = ts.find_device(STATE["hostname"])
        if device:
            log(f"SAFETY: deleting device {STATE['hostname']} -> {ts.delete_device(str(device['id']))}")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc)
    app = QApplication(["llmstarter-gui-e2e"])
    from llmstarter.ui import theme
    from llmstarter.ui.context import AppContext
    from llmstarter.ui.mainwindow import MainWindow
    theme.apply(app, "dark")
    settings = QSettings(os.path.join(tempfile.mkdtemp(prefix="llmstarter-gui-e2e-"), "console.ini"),
                         QSettings.Format.IniFormat)
    settings.setValue("worker/backend", "env")
    settings.setValue("worker/autostart", "true")
    REPORT["settings_file"] = settings.fileName()
    ctx = AppContext(settings)
    window = MainWindow(ctx)
    window.resize(1280, 800)
    window.show()
    ok = False
    try:
        run(window, ctx)
        ok = True
    except Exception as error:  # noqa: BLE001 - report and clean up whatever happened
        REPORT["error"] = f"{type(error).__name__}: {error}"
        log(f"FAILED: {REPORT['error']}")
        try:
            shoot(window, "failure")
        except Exception:  # noqa: BLE001
            pass
    finally:
        try:
            if ctx.active_deploys:
                armed = answer_dialog("A deploy is still running", "Cancel deploy and close")
            window.close()
            wait_until(lambda: not ctx.active_deploys, 600, "deploy cleanup on close")
            pid = REPORT.get("worker_pid")
            wait_until(lambda: not pid or not Path(f"/proc/{pid}").exists(), 60, "the worker to exit")
            REPORT["worker_exited"] = bool(pid) and not Path(f"/proc/{pid}").exists()
            log(f"window closed; worker exited: {REPORT['worker_exited']}")
        except Exception as error:  # noqa: BLE001
            log(f"close problem: {type(error).__name__}: {error}")
        safety_cleanup()
        try:
            api_checks(started)
        except Exception as error:  # noqa: BLE001
            log(f"API check problem: {type(error).__name__}: {error}")
        REPORT["ok"] = ok
        REPORT["finished"] = datetime.now(timezone.utc).isoformat()
        (OUT / "report.json").write_text(json.dumps(REPORT, indent=2, default=str))
    passed = ok and REPORT.get("api_pod_state") in ("NOTFOUND", "TERMINATED") and not REPORT.get("api_device") \
        and not REPORT.get("api_usable_test_keys") and REPORT.get("worker_exited")
    log("PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
