"""Tailnet: starter devices (llm-*) on your tailnet; remove offline ones that no pod needs."""
from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import format as fmt
from . import theme, widgets
from .widgets import Notice, Page, Spinner

COLUMNS = ("Hostname", "IPv4", "IPv6", "Online", "Last seen")


def _ago(text: object) -> str:
    seen = fmt.parse_iso(text)
    if seen is None:
        return "—"
    seconds = max(0, int((datetime.now(timezone.utc) - seen).total_seconds()))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{seconds // size}{unit} ago"
    return "just now"


class TailnetPage(Page):
    """Lists starter devices and removes stale ones after a confirm."""

    key = "tailnet"
    title = "Tailnet"
    open_requested = Signal(str)

    def __init__(self, ctx, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent)
        self._devices: list[dict] = []
        self._pods: list[dict] | None = None
        self._removing = False
        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        titles.addWidget(widgets.label("Tailnet", "h1"))
        titles.addWidget(widgets.label("Starter devices (hostnames beginning with llm-) on your tailnet.", "muted"))
        head.addLayout(titles, 1)
        self._spinner = Spinner(20)
        head.addWidget(self._spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        self.refresh_button = widgets.button("Refresh", "ghost", "refresh")
        self.refresh_button.clicked.connect(self.refresh)
        head.addWidget(self.refresh_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addLayout(head)
        self._notice = Notice("info", "Start the worker in Credentials to see your tailnet devices.")
        self._creds_button = widgets.button("Open Credentials", "primary", "key")
        self._creds_button.clicked.connect(lambda: self.open_requested.emit("credentials"))
        row = QHBoxLayout()
        row.addWidget(self._creds_button)
        row.addStretch(1)
        self._notice.extra.addLayout(row)
        self.body.addWidget(self._notice)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(240)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.body.addWidget(self.table)
        self._empty = widgets.label("No starter devices on your tailnet.", "muted")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.hide()
        self.body.addWidget(self._empty)
        actions = QHBoxLayout()
        self.remove_button = widgets.button("Remove offline llm- devices", "danger", "trash")
        self.remove_button.clicked.connect(self._remove)
        actions.addWidget(self.remove_button)
        self._hint = widgets.label("", "caption")
        actions.addWidget(self._hint, 1)
        self.body.addLayout(actions)
        ctx.worker_state_changed.connect(lambda _s: self._update_state())
        ctx.pods_updated.connect(self._on_pods)
        self._update_state()

    def refresh(self) -> None:
        """Fetch devices and pods from the worker."""
        if not self.ctx.is_running():
            self._update_state()
            return
        self._spinner.start()
        self.ctx.call("list_devices", {"prefix": "llm-"}, on_ok=self._on_devices, on_error=self._on_error)
        self.ctx.refresh_pods()

    def _on_devices(self, devices: object) -> None:
        self._spinner.stop()
        if not isinstance(devices, list):
            self._on_error({"message": "The worker returned an unexpected device list."})
            return
        self.fill(devices, self.ctx.last_pods)

    def _on_pods(self, pods: list) -> None:
        if self._devices:
            self.fill(self._devices, pods)

    def _on_error(self, error: object) -> None:
        self._spinner.stop()
        message = error.get("message") if isinstance(error, dict) else str(error)
        self._notice.set_kind("danger")
        self._notice.set_text("Couldn't load your tailnet devices", fmt.scrub(str(message)))
        self._creds_button.setVisible(isinstance(error, dict) and error.get("kind") in ("auth", "worker"))
        self._notice.show()

    def fill(self, devices: list[dict], pods: list[dict] | None = None) -> None:
        """Render devices; `pods` (or None if unknown) decides which offline devices are stale."""
        self._devices = [d for d in devices if isinstance(d, dict) and isinstance(d.get("hostname"), str)] \
            if isinstance(devices, list) else []
        self._pods = pods if isinstance(pods, list) else None
        self._notice.hide()
        self.table.setVisible(bool(self._devices))
        self._empty.setVisible(not self._devices)
        self.table.setRowCount(0)
        for device in self._devices:
            row = self.table.rowCount()
            self.table.insertRow(row)
            online = device.get("connectedToControl") is True
            values = (device["hostname"], str(device.get("ip4") or "—"), str(device.get("ip6") or "—"),
                      "Online" if online else "Offline", _ago(device.get("lastSeen")))
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 3:
                    item.setForeground(QBrush(QColor(theme.color("success" if online else "faint"))))
                self.table.setItem(row, col, item)
        self._update_remove()

    def stale_devices(self) -> list[dict]:
        """Offline devices whose hostname isn't the name of an existing pod."""
        pod_names = {str(p.get("name")) for p in self._pods if isinstance(p, dict)} if self._pods is not None else set()
        return [d for d in self._devices if d.get("connectedToControl") is not True and d["hostname"] not in pod_names]

    def _update_remove(self) -> None:
        stale = self.stale_devices()
        self.remove_button.setEnabled(bool(stale) and not self._removing and self.ctx.is_running())
        if self._pods is None:
            self._hint.setText("Pod list unavailable — devices of stopped pods can't be told apart.")
        elif stale:
            self._hint.setText(f"{len(stale)} offline device{'s' if len(stale) != 1 else ''} not used by any pod. "
                               "Devices of existing (stopped) pods are kept.")
        else:
            self._hint.setText("Nothing to clean up.")

    def _update_state(self) -> None:
        if not self.ctx.is_running():
            self._notice.set_kind("info")
            self._notice.set_text("Start the worker in Credentials to see your tailnet devices.")
            self._creds_button.show()
            self._notice.show()
            if not self._devices:
                self.table.hide()
        self._update_remove()

    def _remove(self) -> None:
        stale = self.stale_devices()
        if not stale:
            return
        names = [d["hostname"] for d in stale]
        warning = ("\n\nThe pod list is unavailable, so a stopped pod's device could be among these."
                   if self._pods is None else "")
        if not widgets.confirm(self, "Remove offline devices?", "Remove these devices from your tailnet?\n\n"
                               + "\n".join(names) + "\n\nA removed device can't rejoin; redeploy to get a new one."
                               + warning, ok_text=f"Remove {len(names)}", danger=True):
            return
        self._removing = True
        self._update_remove()
        self._delete_next(names, [])

    def _delete_next(self, remaining: list[str], results: list[str]) -> None:
        if not remaining:
            self._removing = False
            self.ctx.notify.emit("success", "Removed: " + ", ".join(results))
            self.refresh()
            return
        hostname, rest = remaining[0], remaining[1:]
        self.ctx.call("delete_device", {"hostname": hostname},
                      on_ok=lambda _r: self._delete_next(rest, results + [hostname]),
                      on_error=lambda error: self._delete_next(rest, results + [f"{hostname} (failed)"]))

    def on_show(self) -> None:
        """Refresh when shown."""
        self.refresh()
