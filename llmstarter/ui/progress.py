"""Live deploy progress: a vertical stepper driven by worker events, then a ready panel or an outcome."""
from __future__ import annotations

from PySide6.QtCore import QElapsedTimer, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from . import format as fmt
from . import icons, theme, widgets
from .widgets import Card, CopyField, Notice, Spinner

STEPS = ("mint_key", "create_pod", "wait_pod", "wait_tailnet", "revoke_key", "pull_model", "ready")
TAILSCALE_ONLY = ("mint_key", "wait_tailnet", "revoke_key")
STEP_LABELS = {"mint_key": "Mint a single-use Tailscale key", "create_pod": "Create the pod",
               "wait_pod": "Start the pod", "wait_tailnet": "Join your tailnet",
               "revoke_key": "Revoke the key", "pull_model": "Download the model", "ready": "Ready to chat"}
_TERMINAL = ("ready", "failed", "cancelled", "unknown_outcome")


class _StatusIcon(QWidget):
    """28px status glyph with a connector line to the next row."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(28)
        self.setMinimumHeight(44)
        self.state = "pending"
        self.last = False
        self.spinner = Spinner(22, self)
        self.spinner.move(3, 3)

    def set_state(self, state: str, last: bool) -> None:
        self.state, self.last = state, last
        if state == "running":
            self.spinner.start()
        else:
            self.spinner.stop()
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.last:
                line = QColor(theme.color("success" if self.state == "done" else "border"))
                painter.setPen(QPen(line, 2))
                painter.drawLine(14, 30, 14, self.height())
            if self.state == "running":
                return
            colors = {"done": "success", "failed": "danger", "cancelled": "muted", "pending": "faint"}
            color = QColor(theme.color(colors.get(self.state, "faint")))
            if self.state == "pending":
                painter.setPen(QPen(color, 2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(5, 5, 18, 18)
                return
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(2, 2, 24, 24)
            glyph = "check" if self.state == "done" else "x"
            painter.drawPixmap(6, 6, icons.pixmap(glyph, 16, theme.color("bg0"), self.devicePixelRatioF()))
        finally:
            painter.end()


class StepRow(QWidget):
    """One stepper row: status icon, title, message and amber warnings."""

    def __init__(self, step: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.step = step
        self.state = "pending"
        self.setProperty("transparent", "true")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(14)
        self.icon = _StatusIcon()
        row.addWidget(self.icon)
        text = QVBoxLayout()
        text.setContentsMargins(0, 3, 0, 10)
        text.setSpacing(3)
        self.title_label = widgets.label(STEP_LABELS[step], "h3")
        self.message_label = widgets.label("", "muted", selectable=True)
        self.message_label.hide()
        self.warn_label = widgets.label("", selectable=True)
        self.warn_label.hide()
        text.addWidget(self.title_label)
        text.addWidget(self.message_label)
        text.addWidget(self.warn_label)
        row.addLayout(text, 1)
        self.refresh_theme()

    def set_state(self, state: str, last: bool = False) -> None:
        self.state = state
        self.icon.set_state(state, last)
        self.title_label.setEnabled(state != "pending")

    def set_message(self, text: str) -> None:
        self.message_label.setText(text)
        self.message_label.setVisible(bool(text))

    def add_warning(self, text: str) -> None:
        current = self.warn_label.text()
        self.warn_label.setText(f"{current}\n⚠ {text}" if current else f"⚠ {text}")
        self.warn_label.show()

    def refresh_theme(self) -> None:
        self.warn_label.setStyleSheet(f"color: {theme.color('warning')};")
        self.icon.update()


class DeployProgressView(QWidget):
    """Shows a deploy from first event to the result or an outcome-specific recovery path."""

    cancel_requested = Signal()
    chat_requested = Signal(dict)
    open_pods_requested = Signal()
    open_credentials_requested = Signal()
    choose_gpus_requested = Signal()
    retry_requested = Signal()
    restart_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("transparent", "true")
        self.state = "idle"
        self.deploy_id: int | None = None
        self._tailscale = True
        self._model = ""
        self._result: dict = {}
        self._clock = QElapsedTimer()
        self._frozen_elapsed = 0
        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._update_elapsed)
        body = QVBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(16)

        header = Card(padding=24)
        top = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        self.heading = widgets.label("Deploying", "h2")
        self.subheading = widgets.label("", "muted")
        titles.addWidget(self.heading)
        titles.addWidget(self.subheading)
        top.addLayout(titles, 1)
        self.elapsed_label = widgets.label("Elapsed 00:00", "caption", wrap=False)
        top.addWidget(self.elapsed_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.cancel_button = widgets.button("Cancel", "danger", "x")
        self.cancel_button.clicked.connect(self.cancel_requested.emit)
        top.addWidget(self.cancel_button, 0, Qt.AlignmentFlag.AlignVCenter)
        header.body.addLayout(top)
        body.addWidget(header)

        # Result panel (hidden until ready)
        self.result_panel = Card(padding=28, spacing=14)
        self.result_panel.body.addWidget(widgets.label("READY", "eyebrow"))
        self._ready_title = widgets.label("", "h2")
        self.result_panel.body.addWidget(self._ready_title)
        self.url_field = CopyField()
        self.result_panel.body.addWidget(self.url_field)
        self.price_label = widgets.label("", "body")
        self.result_panel.body.addWidget(self.price_label)
        self._ready_note = widgets.label("Billing until you stop or terminate it in My Pods.", "caption")
        self.result_panel.body.addWidget(self._ready_note)
        ready_row = QHBoxLayout()
        self.chat_button = widgets.button("Chat now", "hero", "chat")
        self.chat_button.clicked.connect(lambda: self.chat_requested.emit(dict(self._result)))
        self._ready_pods_button = widgets.button("Open My Pods", None, "server")
        self._ready_pods_button.clicked.connect(self.open_pods_requested.emit)
        ready_row.addWidget(self.chat_button)
        ready_row.addWidget(self._ready_pods_button)
        ready_row.addStretch(1)
        self.result_panel.body.addLayout(ready_row)
        self.result_panel.hide()
        body.addWidget(self.result_panel)

        # Outcome panel (hidden until an error/cancel)
        self.error_notice = Notice("danger", "")
        self.error_notice.hide()
        body.addWidget(self.error_notice)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.pods_button = widgets.button("Open My Pods", None, "server")
        self.choose_gpus_button = widgets.button("Choose other GPUs", "primary", "chip")
        self.credentials_button = widgets.button("Open Credentials", None, "key")
        self.retry_button = widgets.button("Try again", "primary", "refresh")
        self.restart_button = widgets.button("New deploy", "ghost", "plus")
        self._details_button = widgets.button("Details", "ghost")
        self._details_button.setCheckable(True)
        for button, signal in ((self.pods_button, self.open_pods_requested),
                               (self.choose_gpus_button, self.choose_gpus_requested),
                               (self.credentials_button, self.open_credentials_requested),
                               (self.retry_button, self.retry_requested),
                               (self.restart_button, self.restart_requested)):
            button.clicked.connect(signal.emit)
            actions.addWidget(button)
        actions.addStretch(1)
        actions.addWidget(self._details_button)
        body.addLayout(actions)
        self._details = QPlainTextEdit()
        self._details.setReadOnly(True)
        self._details.setMaximumHeight(160)
        self._details.hide()
        self._details_button.toggled.connect(self._details.setVisible)
        body.addWidget(self._details)

        steps_card = Card(padding=24, spacing=0)
        self.rows: dict[str, StepRow] = {}
        for step in STEPS:
            row = StepRow(step)
            self.rows[step] = row
            steps_card.body.addWidget(row)
        body.addWidget(steps_card)
        body.addStretch(1)
        self._hide_outcome_buttons()

    # ----- lifecycle ---------------------------------------------------------------------

    def start(self, *, model: str, tailscale: bool, gpu_ids: list[str] | None = None) -> None:
        """Reset for a new deploy and start the elapsed clock."""
        self.state = "running"
        self.deploy_id = None
        self._tailscale = bool(tailscale)
        self._model = model
        self._result = {}
        for step, row in self.rows.items():
            skipped = not self._tailscale and step in TAILSCALE_ONLY
            row.setVisible(not skipped)
            row.state = "skipped" if skipped else "pending"
            row.set_message("")
            row.warn_label.clear()
            row.warn_label.hide()
            if not skipped:
                row.set_state("pending", last=step == "ready")
        self.heading.setText(f"Deploying {model}")
        gpus = [_short_gpu(g) for g in (gpu_ids or [])]
        if gpus:
            fallback = f" (fallback: {', '.join(gpus[1:])})" if len(gpus) > 1 else ""
            self.subheading.setText(f"on {gpus[0]}{fallback} · "
                                    + ("private over Tailscale" if self._tailscale else "RunPod public proxy"))
        else:
            self.subheading.setText("")
        self.result_panel.hide()
        self.error_notice.hide()
        self._details.clear()
        self._details_button.setChecked(False)
        self._details_button.hide()
        self._hide_outcome_buttons()
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("Cancel")
        self.cancel_button.show()
        self._frozen_elapsed = 0
        self._clock.start()
        self._tick.start()
        self._update_elapsed()

    def set_deploy_id(self, deploy_id: int) -> None:
        """Remember the worker request id (for cancel)."""
        self.deploy_id = deploy_id

    def set_cancelling(self) -> None:
        """Show that a cancel was requested and cleanup is running."""
        if self.state != "running":
            return
        self.state = "cancelling"
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText("Cancelling…")
        running = self._running_step()
        if running:
            self.rows[running].set_message("Cancelling — cleaning up…")

    # ----- events --------------------------------------------------------------------------

    def handle_event(self, data: dict) -> None:
        """Apply one `deploy` progress event (unknown or malformed events are ignored)."""
        if not isinstance(data, dict) or data.get("step") not in self.rows or self.state in _TERMINAL:
            return
        step, status = data["step"], data.get("status")
        message = data.get("message") if isinstance(data.get("message"), str) else ""
        row = self.rows[step]
        if status == "start":
            for other in STEPS[:STEPS.index(step)]:
                if self.rows[other].state == "running":
                    self.rows[other].set_state("done", last=other == "ready")
            row.set_state("running", last=step == "ready")
            row.set_message(message)
        elif status == "done":
            if step == "ready":
                self._show_ready(data)
                return
            row.set_state("done")
            row.set_message(self._done_message(step, data, message))
        elif status == "progress":
            if row.state == "running" and message:
                row.set_message(message)
        elif status == "warn":
            row.add_warning(message or "Warning")
        elif status == "cancelled":
            self._finish_cancelled(data.get("cleanup"))

    def handle_result(self, result: dict) -> None:
        """The deploy reply: show the ready panel (idempotent with the ready event)."""
        if not isinstance(result, dict) or not isinstance(result.get("url"), str) or not result["url"]:
            self.handle_error({"message": "The worker returned an unexpected result. Check My Pods.",
                               "kind": "error"})
            return
        self._show_ready(result)

    def handle_error(self, error: dict) -> None:
        """Show the outcome for an error reply, by error.kind (docs/PROTOCOL.md)."""
        if not isinstance(error, dict):
            error = {"message": str(error), "kind": "error"}
        if self.state == "ready":
            return
        kind = error.get("kind") if isinstance(error.get("kind"), str) else "error"
        message = fmt.scrub(str(error.get("message") or "The deploy failed."))
        cleanup = error.get("cleanup")
        summary = fmt.format_cleanup(cleanup)
        self._stop_clock()
        running = self._running_step()
        if running:
            self.rows[running].set_state("cancelled" if kind == "cancelled" else "failed", last=running == "ready")
        self._hide_outcome_buttons()
        if kind == "unknown_outcome":
            self.state = "unknown_outcome"
            self.heading.setText("Outcome unknown")
            self._notice("danger", "RunPod didn't confirm whether the pod was created",
                         "A pod may exist and be billing. Don't deploy again — open My Pods, and terminate it "
                         f"there if it's listed.\n\n{message}")
            widgets.set_prop(self.pods_button, "kind", "primary")
            self.pods_button.show()
        elif kind == "capacity":
            self.state = "failed"
            self.heading.setText("No GPU available")
            self._notice("warning", "No GPU of the types you chose is available right now",
                         "Nothing is billing. Pick other GPU types and try again." + (f"\n{summary}" if summary else ""))
            self.choose_gpus_button.show()
            self.restart_button.show()
        elif kind == "cancelled":
            self._finish_cancelled(cleanup)
            return
        elif kind == "auth":
            self.state = "failed"
            self.heading.setText("Deploy failed")
            self._notice("danger", "A credential was rejected", message)
            self.credentials_button.show()
            self.retry_button.show()
        elif kind == "worker":
            self.state = "failed"
            self.heading.setText("Deploy interrupted")
            self._notice("danger", "The worker stopped", f"{message}\nRestart it from Credentials, then check "
                                                         "My Pods in case a pod was already created.")
            self.credentials_button.show()
            self.pods_button.show()
            self.retry_button.show()
        else:
            self.state = "failed"
            self.heading.setText("Deploy failed")
            text = message + (f"\n{summary}" if summary else "")
            if fmt.cleanup_failed(cleanup):
                text += "\nCleanup didn't finish — a pod may still be billing. Check My Pods."
                widgets.set_prop(self.pods_button, "kind", "primary")
                self.pods_button.show()
            else:
                self.retry_button.show()
            self.restart_button.show()
            self._notice("danger", "Deploy failed", text)
        trace = error.get("trace")
        if isinstance(trace, str) and trace.strip():
            self._details.setPlainText(fmt.scrub(trace))
            self._details_button.show()

    # ----- queries -----------------------------------------------------------------------

    def step_state(self, step: str) -> str:
        """pending | running | done | failed | cancelled | skipped."""
        return self.rows[step].state

    def elapsed_seconds(self) -> int:
        """Seconds since start (frozen at a terminal state)."""
        if self._tick.isActive() and self._clock.isValid():
            return int(self._clock.elapsed() / 1000)
        return self._frozen_elapsed

    def refresh_theme(self) -> None:
        """Re-render custom-painted parts for the current theme."""
        for row in self.rows.values():
            row.refresh_theme()
        self.error_notice.refresh_theme()

    # ----- internals ---------------------------------------------------------------------

    def _done_message(self, step: str, data: dict, fallback: str) -> str:
        if step == "create_pod":
            return (f"Pod {data.get('pod_id') or '?'} on {_short_gpu(str(data.get('gpu') or '?'))} · "
                    f"{fmt.money(data.get('price_per_hr'))}")
        if step == "wait_tailnet" and isinstance(data.get("ip4"), str):
            ip6 = f"  ·  {data['ip6']}" if isinstance(data.get("ip6"), str) and data["ip6"] else ""
            return f"On your tailnet at {data['ip4']}{ip6}"
        return fallback

    def _show_ready(self, data: dict) -> None:
        result = {k: data.get(k) for k in ("pod_id", "hostname", "url", "model", "gpu", "price_per_hr",
                                           "ip4", "ip6", "tagged")}
        if not isinstance(result.get("url"), str) or not result["url"]:
            return
        self._result = result
        for step, row in self.rows.items():
            if row.state != "skipped":
                row.set_state("done", last=step == "ready")
        self.rows["ready"].set_message(f"Ready at {result['url']}")
        self.state = "ready"
        self._stop_clock()
        self._hide_outcome_buttons()
        self.error_notice.hide()
        model = str(result.get("model") or self._model)
        self.heading.setText("Ready")
        self._ready_title.setText(f"{model} is running on your pod")
        self.url_field.set_text(result["url"])
        self.price_label.setText(f"{_short_gpu(str(result.get('gpu') or ''))} · {fmt.money(result.get('price_per_hr'))}")
        if not self._tailscale:
            self._ready_note.setText("Public URL with no authentication — terminate the pod when you're done "
                                     "testing.")
            self._ready_note.setStyleSheet(f"color: {theme.color('danger')};")
        elif result.get("tagged") is False:
            self._ready_note.setText("Billing until you stop or terminate it in My Pods. Joined with an ephemeral "
                                     "key: the pod leaves your tailnet when stopped.")
            self._ready_note.setStyleSheet("")
        else:
            self._ready_note.setText("Billing until you stop or terminate it in My Pods.")
            self._ready_note.setStyleSheet("")
        self.result_panel.show()

    def _finish_cancelled(self, cleanup: object) -> None:
        self.state = "cancelled"
        self._stop_clock()
        running = self._running_step()
        if running:
            self.rows[running].set_state("cancelled", last=running == "ready")
        self._hide_outcome_buttons()
        self.heading.setText("Deploy cancelled")
        self._notice("info", "Deploy cancelled", fmt.format_cleanup(cleanup) or "Nothing was left running.")
        self.restart_button.show()
        self.pods_button.show()

    def _notice(self, kind: str, title: str, text: str) -> None:
        self.error_notice.set_kind(kind)
        self.error_notice.set_text(title, text)
        self.error_notice.show()

    def _hide_outcome_buttons(self) -> None:
        for button in (self.pods_button, self.choose_gpus_button, self.credentials_button, self.retry_button,
                       self.restart_button):
            button.hide()
        widgets.set_prop(self.pods_button, "kind", "")

    def _running_step(self) -> str | None:
        return next((s for s in STEPS if self.rows[s].state == "running"), None)

    def _stop_clock(self) -> None:
        self._frozen_elapsed = self.elapsed_seconds()
        self._tick.stop()
        self._update_elapsed()
        self.cancel_button.hide()

    def _update_elapsed(self) -> None:
        seconds = self.elapsed_seconds()
        hours, rest = divmod(seconds, 3600)
        minutes, secs = divmod(rest, 60)
        text = f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"
        self.elapsed_label.setText(f"Elapsed {text}")


def _short_gpu(gpu_id: str) -> str:
    return gpu_id.removeprefix("NVIDIA ").removeprefix("GeForce ")
