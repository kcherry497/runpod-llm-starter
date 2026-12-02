"""My Pods: what's running and what it costs; start/stop (confirm) and terminate (typed confirm)."""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import autostop
from . import format as fmt
from . import theme, widgets
from .widgets import Notice, Page, Pill, Spinner

COLUMNS = ("Name", "State", "GPU", "$/hr", "Uptime", "Type")
_STATE_COLORS = {"RUNNING": "success", "EXITED": "warning"}


class PodsPage(Page):
    """Table of non-terminated pods with billing-aware actions."""

    key = "pods"
    title = "My Pods"
    open_requested = Signal(str)

    def __init__(self, ctx, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent)
        self._pods: dict[str, dict] = {}
        self._order: list[str] = []
        self._busy = False
        self._loading = False
        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        titles.addWidget(widgets.label("My Pods", "h1"))
        titles.addWidget(widgets.label("Everything in your RunPod account that isn't terminated.", "muted"))
        head.addLayout(titles, 1)
        self._spend_pill = Pill("", "warn")
        self._spend_pill.hide()
        head.addWidget(self._spend_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self._spinner = Spinner(20)
        head.addWidget(self._spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        self.refresh_button = widgets.button("Refresh", "ghost", "refresh")
        self.refresh_button.clicked.connect(self.refresh)
        head.addWidget(self.refresh_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(head)
        self.autostop_label = widgets.label("", "caption")
        self.body.addWidget(self.autostop_label)

        # Pods a deploy created but never finished (its process died): they may still bill.
        self.orphan_notice = Notice("danger", "", "")
        self.orphan_notice.hide()
        self.body.addWidget(self.orphan_notice)

        self._state_notice = Notice("info", "Start the worker in Credentials to see your pods.")
        creds_button = widgets.button("Open Credentials", "primary", "key")
        creds_button.clicked.connect(lambda: self.open_requested.emit("credentials"))
        self._state_creds = creds_button
        self._state_retry = widgets.button("Try again", None, "refresh")
        self._state_retry.clicked.connect(self.refresh)
        row = QHBoxLayout()
        row.addWidget(creds_button)
        row.addWidget(self._state_retry)
        row.addStretch(1)
        self._state_notice.extra.addLayout(row)
        self.body.addWidget(self._state_notice)
        self.exited_notice = Notice("warning", "Stopped pods still bill for their volume storage",
                                    "Terminate the pods you no longer need. Terminating deletes the pod and its "
                                    "volume (downloaded models).")
        self.exited_notice.hide()
        self.body.addWidget(self.exited_notice)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(260)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.body.addWidget(self.table)
        self.empty_label = widgets.label("No pods yet. Deploy one from the Deploy tile.", "muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.hide()
        self.body.addWidget(self.empty_label)

        actions = QHBoxLayout()
        self.start_button = widgets.button("Start", "primary", "play")
        self.stop_button = widgets.button("Stop", None, "stop")
        self.terminate_button = widgets.button("Terminate", "danger", "trash")
        self.start_button.clicked.connect(self._start)
        self.stop_button.clicked.connect(self._stop)
        self.terminate_button.clicked.connect(self._terminate)
        for button in (self.start_button, self.stop_button, self.terminate_button):
            actions.addWidget(button)
        actions.addStretch(1)
        self._updated = widgets.label("", "caption", wrap=False)
        actions.addWidget(self._updated)
        self.body.addLayout(actions)

        self._timer = QTimer(self)
        self._timer.setInterval(30_000)
        self._timer.timeout.connect(self.refresh)
        ctx.pods_updated.connect(self.fill)
        ctx.pods_error.connect(self._on_error)
        ctx.worker_state_changed.connect(self._on_worker_state)
        self.update_autostop_label()
        self._on_worker_state(ctx.worker_state)

    # ----- data ------------------------------------------------------------------------

    def refresh(self) -> None:
        """Ask the worker for the pod list (results arrive through ctx.pods_updated)."""
        if not self.ctx.is_running():
            self._on_worker_state(self.ctx.worker_state)
            return
        self._loading = True
        self._spinner.start()
        self.ctx.refresh_pods()
        self.ctx.call("orphans", {}, on_ok=self.show_orphans, on_error=lambda error: None)

    def show_orphans(self, orphans: object) -> None:
        """Warn about pods from deploys that never finished (e.g. the app or computer died mid-deploy)."""
        if not isinstance(orphans, list) or not orphans:
            self.orphan_notice.hide()
            return
        names = ", ".join(str(o.get("hostname") or o.get("pod_id")) for o in orphans if isinstance(o, dict))
        self.orphan_notice.set_text(
            f"{len(orphans)} pod{'s' if len(orphans) != 1 else ''} from an interrupted deploy",
            f"{names}: a deploy created {'these' if len(orphans) != 1 else 'this'} but never finished "
            "(the app or computer stopped mid-deploy). They may still bill. Select and terminate them below.")
        self.orphan_notice.show()

    def fill(self, pods: list[dict]) -> None:
        """Render the table from a list_pods result, preserving the selection."""
        self._loading = False
        self._spinner.stop()
        selected = self.selected_pod()
        selected_id = selected.get("id") if selected else None
        valid = [p for p in pods if isinstance(p, dict) and isinstance(p.get("id"), str)] if isinstance(pods, list) else []
        self._pods = {p["id"]: p for p in valid}
        self._order = [p["id"] for p in valid]
        self._state_notice.hide()
        self.table.setVisible(bool(valid))
        self.empty_label.setVisible(not valid)
        self.table.setRowCount(0)
        for pod in valid:
            self._add_row(pod)
        self.exited_notice.setVisible(any(fmt.pod_state(p) == "EXITED" for p in valid))
        spend = fmt.spend_per_hr(valid)
        self._spend_pill.setText(f"Spending {fmt.money(spend)}")
        self._spend_pill.setVisible(spend > 0)
        self._updated.setText("Updated " + time.strftime("%H:%M:%S"))
        if selected_id in self._pods:
            self.select_pod(selected_id)
        self._update_buttons()

    def _add_row(self, pod: dict) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        state = fmt.pod_state(pod)
        starter = pod.get("starter") is True
        state_text = "EXITED · volume bills" if state == "EXITED" else state
        cells = [QTableWidgetItem(str(pod.get("name") or pod["id"])), QTableWidgetItem(state_text),
                 QTableWidgetItem(fmt.pod_gpu(pod)), QTableWidgetItem(fmt.money(fmt.pod_cost(pod))),
                 QTableWidgetItem(fmt.duration(fmt.pod_uptime_seconds(pod))),
                 QTableWidgetItem("Starter" if starter else "Other")]
        cells[0].setData(Qt.ItemDataRole.UserRole, pod["id"])
        cells[3].setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        for col, item in enumerate(cells):
            self.table.setItem(row, col, item)
        self._style_row(row)

    def _style_row(self, row: int) -> None:
        pod = self._pods.get(self._row_id(row), {})
        kind = self.row_kind(row)
        tint = {"exited": QColor(theme.color("warning")), "starter": QColor(theme.color("accent"))}.get(kind)
        if tint is not None:
            tint.setAlpha(30 if kind == "exited" else 28)
        for col in range(len(COLUMNS)):
            item = self.table.item(row, col)
            item.setBackground(QBrush(tint) if tint is not None else QBrush())
        name = self.table.item(row, 0)
        if pod.get("starter") is True:
            font = QFont(name.font())
            font.setBold(True)
            name.setFont(font)
            name.setForeground(QBrush(QColor(theme.color("accent"))))
        state = fmt.pod_state(pod)
        color = _STATE_COLORS.get(state, "info" if state in fmt.BILLING_STATES else "muted")
        self.table.item(row, 1).setForeground(QBrush(QColor(theme.color(color))))

    def _row_id(self, row: int) -> str:
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else ""

    def row_kind(self, row: int) -> str:
        """"exited" | "starter" | "other" (exited wins)."""
        pod = self._pods.get(self._row_id(row), {})
        if fmt.pod_state(pod) == "EXITED":
            return "exited"
        return "starter" if pod.get("starter") is True else "other"

    def selected_pod(self) -> dict | None:
        """The selected pod dict, or None."""
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        return self._pods.get(self._row_id(rows[0].row())) if rows else None

    def select_pod(self, pod_id: str) -> None:
        """Select the row for `pod_id` (no-op if absent)."""
        for row in range(self.table.rowCount()):
            if self._row_id(row) == pod_id:
                self.table.selectRow(row)
                return

    def update_autostop_label(self) -> None:
        """Describe the auto-stop setting (it only runs while the console is open)."""
        hours = autostop.limit_hours(self.ctx.settings)
        self.autostop_label.setText(
            f"Auto-stop: running starter pods are stopped after {hours:g} h — only while this console is open. "
            "Change it in File → Settings." if hours > 0 else
            "Auto-stop is off. Turn it on in File → Settings (it only works while this console is open).")

    # ----- states ------------------------------------------------------------------------

    def _on_worker_state(self, state: str) -> None:
        if state == "running":
            return
        self._spinner.stop()
        self._state_notice.set_kind("info")
        self._state_notice.set_text("Start the worker in Credentials to see your pods.",
                                    "The worker holds your RunPod key; the console never does.")
        self._state_creds.show()
        self._state_retry.hide()
        self._state_notice.show()
        if not self._pods:
            self.table.hide()
        self._update_buttons()

    def _on_error(self, error: dict) -> None:
        self._loading = False
        self._spinner.stop()
        message = error.get("message") if isinstance(error, dict) else str(error)
        self._state_notice.set_kind("danger")
        self._state_notice.set_text("Couldn't load your pods", fmt.scrub(str(message)))
        self._state_creds.setVisible(isinstance(error, dict) and error.get("kind") in ("auth", "worker"))
        self._state_retry.show()
        self._state_notice.show()

    def _update_buttons(self) -> None:
        pod = self.selected_pod()
        state = fmt.pod_state(pod) if pod else ""
        idle = not self._busy and self.ctx.is_running()
        self.start_button.setEnabled(idle and state == "EXITED")
        self.stop_button.setEnabled(idle and state in fmt.BILLING_STATES)
        self.terminate_button.setEnabled(idle and pod is not None)

    # ----- actions -----------------------------------------------------------------------

    def _start(self) -> None:
        pod = self.selected_pod()
        if not pod:
            return
        name = str(pod.get("name") or pod["id"])
        if widgets.confirm(self, "Start this pod?", f"Start {name}? It bills {fmt.money(fmt.pod_cost(pod))} while it "
                           "runs.", ok_text="Start pod"):
            self._act("pod_action", {"pod_id": pod["id"], "action": "start"}, f"Starting {name}…")

    def _stop(self) -> None:
        pod = self.selected_pod()
        if not pod:
            return
        name = str(pod.get("name") or pod["id"])
        if widgets.confirm(self, "Stop this pod?", f"Stop {name}? Compute billing stops; its volume still bills until "
                           "you terminate the pod.", ok_text="Stop pod"):
            self._act("pod_action", {"pod_id": pod["id"], "action": "stop"}, f"Stopping {name}…")

    def _terminate(self) -> None:
        pod = self.selected_pod()
        if not pod:
            return
        name = str(pod.get("name") or pod["id"])
        if widgets.typed_confirm(self, "Terminate pod", f"This permanently deletes {name}, its volume and downloaded "
                                 "models, and removes its tailnet device. This can't be undone.", name,
                                 ok_text="Terminate"):
            self._act("terminate", {"pod_id": pod["id"], "hostname": name}, f"Terminating {name}…",
                      on_ok=lambda result: self._terminated(name, result))

    def _act(self, method: str, params: dict, busy_text: str, on_ok=None) -> None:
        self._busy = True
        self._update_buttons()
        self._updated.setText(busy_text)

        def done(result: object) -> None:
            self._busy = False
            if on_ok is not None:
                on_ok(result)
            self.refresh()

        def failed(error: dict) -> None:
            self._busy = False
            self._update_buttons()
            widgets.show_error(self, "The action failed", error)
            self.refresh()

        self.ctx.call(method, params, on_ok=done, on_error=failed)

    def _terminated(self, name: str, result: object) -> None:
        device = result.get("device") if isinstance(result, dict) else None
        if device == "none":
            part = " No tailnet device found."
        elif isinstance(device, int) and 200 <= device < 300 or device == 404:
            part = " Tailnet device removed."
        elif device is None:
            part = ""
        else:
            part = f" Tailnet device: {fmt.scrub(str(device))}."
        self.ctx.notify.emit("success", f"Terminated {name}.{part}")

    # ----- lifecycle ---------------------------------------------------------------------

    def on_show(self) -> None:
        """Refresh now and every 30 s while visible."""
        self.update_autostop_label()
        if self.ctx.is_running():
            self.refresh()
            self._timer.start()
        elif self.ctx.last_pods is not None:
            self.fill(self.ctx.last_pods)

    def on_hide(self) -> None:
        """Stop the visible-page refresh timer."""
        self._timer.stop()

    def refresh_theme(self) -> None:
        """Re-tint rows for the current theme."""
        super().refresh_theme()
        for row in range(self.table.rowCount()):
            self._style_row(row)
