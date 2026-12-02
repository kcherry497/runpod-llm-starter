"""Settings dialog: the auto-stop limit."""
from __future__ import annotations

from PySide6.QtWidgets import QDialog, QHBoxLayout, QSpinBox, QVBoxLayout, QWidget

from . import autostop, widgets
from .widgets import Notice


class SettingsDialog(QDialog):
    """Edit settings stored in QSettings (never any credential)."""

    def __init__(self, ctx, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("Settings")
        self.setMinimumWidth(520)
        body = QVBoxLayout(self)
        body.setContentsMargins(28, 24, 28, 24)
        body.setSpacing(14)
        body.addWidget(widgets.label("Auto-stop", "h2"))
        body.addWidget(widgets.label("Stop starter pods that have been running longer than this. "
                                     "Stopping ends compute billing; the volume still bills until you terminate.",
                                     "muted"))
        row = QHBoxLayout()
        row.addWidget(widgets.label("Stop after", wrap=False))
        self.hours_spin = QSpinBox()
        self.hours_spin.setRange(0, 168)
        self.hours_spin.setSuffix(" h")
        self.hours_spin.setSpecialValueText("Off")
        self.hours_spin.setValue(int(round(autostop.limit_hours(ctx.settings))))
        row.addWidget(self.hours_spin)
        row.addStretch(1)
        body.addLayout(row)
        body.addWidget(Notice("warning", "Only while this console is open",
                              "Auto-stop only works while this console is open. Close it and your pods keep "
                              "running — and billing."))
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = widgets.button("Cancel")
        save = widgets.button("Save", "primary")
        cancel.clicked.connect(self.reject)
        save.clicked.connect(self._save)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        body.addLayout(buttons)

    def _save(self) -> None:
        self.ctx.settings.setValue("autostop/hours", int(self.hours_spin.value()))
        self.accept()
