"""Shared, theme-aware controls and safe confirmation dialogs."""

from __future__ import annotations

import html
import json
from typing import TYPE_CHECKING

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontDatabase, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel,
    QLayout, QLineEdit, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
    QVBoxLayout, QWidget,
)

from . import icons, theme

if TYPE_CHECKING:
    from .context import AppContext


def set_prop(widget: QWidget, name: str, value: object) -> None:
    """Set a dynamic property and immediately refresh its stylesheet rules."""
    widget.setProperty(name, value)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def label(text: str = "", role: str | None = None, *, wrap: bool = True,
          rich: bool = False, selectable: bool = False) -> QLabel:
    """Create a label that treats content as plain text unless requested."""
    result = QLabel()
    result.setTextFormat(Qt.TextFormat.RichText if rich else Qt.TextFormat.PlainText)
    result.setOpenExternalLinks(rich)
    result.setWordWrap(wrap)
    result.setText(text)
    if role is not None:
        result.setProperty("role", role)
    if role == "mono":
        result.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
    if selectable:
        result.setTextInteractionFlags(result.textInteractionFlags() | Qt.TextInteractionFlag.TextSelectableByMouse
                                       | Qt.TextInteractionFlag.TextSelectableByKeyboard)
    return result


def button(text: str, kind: str | None = None, icon_name: str | None = None) -> QPushButton:
    """Create a consistently styled action button."""
    result = QPushButton(text)
    result.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind is not None:
        result.setProperty("kind", kind)
    if icon_name is not None:
        token = {"primary": "on_accent", "hero": "on_accent", "danger": "danger",
                 "ghost": "accent", "nav": "muted"}.get(kind, "text")
        result.setIcon(icons.icon(icon_name, theme.color(token)))
        result.setIconSize(QSize(18, 18))
    return result


def hline() -> QFrame:
    """Create a one-pixel themed separator."""
    result = QFrame()
    result.setProperty("separator", "true")
    result.setFixedHeight(1)
    return result


def clear_layout(layout: QLayout) -> None:
    """Remove nested layouts, spacers and widgets, scheduling owned objects for deletion."""
    while layout.count():
        item = layout.takeAt(0)
        child_layout = item.layout()
        widget = item.widget()
        if child_layout is not None:
            clear_layout(child_layout)
            child_layout.deleteLater()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        # Spacer items need no QObject cleanup; releasing the item removes them.


class Card(QFrame):
    """A padded surface with optional selection and click handling."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None, *, padding: int = 20,
                 spacing: int = 12, clickable: bool = False) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setProperty("card", "true")
        self._clickable = clickable
        if clickable:
            self.setProperty("clickable", "true")
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(padding, padding, padding, padding)
        self.body.setSpacing(spacing)

    def set_selected(self, on: bool) -> None:
        """Update the card's selected border."""
        set_prop(self, "selected", "true" if on else "false")

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """Activate a clickable card on an in-bounds left release."""
        if self._clickable and event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            event.accept()
            self.clicked.emit()
        else:
            super().mouseReleaseEvent(event)


class Pill(QLabel):
    """A compact status badge."""

    def __init__(self, text: str = "", kind: str = "neutral", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.set_state(text, kind)

    def set_state(self, text: str, kind: str) -> None:
        """Replace the badge text and semantic color."""
        if kind not in ("ok", "bad", "warn", "neutral", "accent", "info"):
            raise ValueError("Unknown pill kind; choose ok, bad, warn, neutral, accent or info.")
        self.setText(text)
        set_prop(self, "pill", kind)


class Notice(QFrame):
    """A semantic message with an icon and space for additional controls."""

    def __init__(self, kind: str, title: str, text: str = "", *, rich: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(self)
        row.setContentsMargins(20, 16, 20, 16)
        row.setSpacing(12)
        self._icon_label = label(wrap=False)
        self._icon_label.setFixedSize(24, 24)
        row.addWidget(self._icon_label, 0, Qt.AlignmentFlag.AlignTop)
        content = QVBoxLayout()
        content.setSpacing(6)
        row.addLayout(content, 1)
        self.title_label = label(role="notice-title")
        self.text_label = label(rich=rich)
        content.addWidget(self.title_label)
        content.addWidget(self.text_label)
        self.extra = QVBoxLayout()
        self.extra.setContentsMargins(0, 0, 0, 0)
        self.extra.setSpacing(12)
        content.addLayout(self.extra)
        self.set_kind(kind)
        self.set_text(title, text)

    def set_kind(self, kind: str) -> None:
        """Change semantic colors and re-render the status icon."""
        if kind not in ("info", "success", "warning", "danger"):
            raise ValueError("Unknown notice kind; choose info, success, warning or danger.")
        self._kind = kind
        set_prop(self, "notice", kind)
        set_prop(self.title_label, "role", "notice-title")
        self.refresh_theme()

    def set_text(self, title: str, text: str = "") -> None:
        """Replace the title and optional wrapping description."""
        self.title_label.setText(title)
        self.text_label.setText(text)
        self.text_label.setVisible(bool(text))

    def refresh_theme(self) -> None:
        """Render the icon using the current semantic color."""
        name = {"info": "info", "success": "check", "warning": "alert", "danger": "alert"}[self._kind]
        self._icon_label.setPixmap(icons.pixmap(name, 24, theme.color(self._kind), self.devicePixelRatioF()))


class Tile(QFrame):
    """An accessible navigation tile with a prominent optional hero treatment."""

    clicked = Signal(str)

    def __init__(self, key: str, title: str, description: str, icon_name: str, *,
                 primary: bool = False, bullets: list[str] | None = None,
                 cta: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self._primary = primary
        self._icon_name = icon_name
        self._checks: list[QLabel] = []
        self.setProperty("tile", "primary" if primary else "normal")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAccessibleName(title)
        self.setAccessibleDescription(description)
        self.setMinimumHeight(300 if primary else 108)
        self._chip = label(wrap=False)
        self._chip.setProperty("chip", "primary" if primary else "normal")
        self._chip.setFixedSize(64 if primary else 52, 64 if primary else 52)
        self._chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge = Pill()
        self.badge.hide()
        self.title_label = label(title, "tile-title-primary" if primary else "tile-title")
        self.desc_label = label(description, "tile-desc-primary" if primary else "tile-desc")
        if not primary:
            # Compact horizontal layout: chip | title + description | badge over arrow.
            row = QHBoxLayout(self)
            row.setContentsMargins(22, 20, 20, 20)
            row.setSpacing(16)
            row.addWidget(self._chip, 0, Qt.AlignmentFlag.AlignVCenter)
            text = QVBoxLayout()
            text.setSpacing(4)
            text.addStretch(1)
            text.addWidget(self.title_label)
            text.addWidget(self.desc_label)
            text.addStretch(1)
            row.addLayout(text, 1)
            side = QVBoxLayout()
            side.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignRight)
            side.addStretch(1)
            self._arrow = label(wrap=False)
            self._arrow.setFixedSize(20, 20)
            side.addWidget(self._arrow, 0, Qt.AlignmentFlag.AlignRight)
            row.addLayout(side)
            for child in self.findChildren(QLabel):
                child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.refresh_theme()
            return
        body = QVBoxLayout(self)
        body.setContentsMargins(32, 30, 32, 28)
        body.setSpacing(14)
        top = QHBoxLayout()
        top.addWidget(self._chip)
        top.addStretch()
        top.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        body.addLayout(top)
        body.addWidget(self.title_label)
        body.addWidget(self.desc_label)
        for text in bullets or []:
            row = QHBoxLayout()
            row.setSpacing(12)
            check = label(wrap=False)
            check.setFixedSize(18, 18)
            self._checks.append(check)
            row.addWidget(check, 0, Qt.AlignmentFlag.AlignTop)
            bullet = label(text, "tile-desc-primary")
            bullet.setProperty("bullet", "true")
            row.addWidget(bullet, 1)
            body.addLayout(row)
        body.addStretch(1)
        action = label(f"{cta or 'Continue'}  →", wrap=False)
        action.setProperty("cta", "true")
        body.addWidget(action)
        for child in self.findChildren(QLabel):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.refresh_theme()

    def set_badge(self, text: str | None, kind: str = "accent") -> None:
        """Show a status badge, or hide it when text is absent."""
        if text is None:
            self.badge.hide()
        else:
            self.badge.set_state(text, kind)
            self.badge.show()

    def refresh_theme(self) -> None:
        """Re-render navigation and check icons for the active theme."""
        dpr = self.devicePixelRatioF()
        color = "#ffffff" if self._primary else theme.color("accent")
        self._chip.setPixmap(icons.pixmap(self._icon_name, 32 if self._primary else 26, color, dpr))
        for check in self._checks:
            check.setPixmap(icons.pixmap("check", 18, "#ffffff", dpr))
        if not self._primary:
            self._arrow.setPixmap(icons.pixmap("arrow-right", 20, theme.color("faint"), dpr))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """Activate the entire tile on an in-bounds left release."""
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            event.accept()
            self.clicked.emit(self.key)
        else:
            super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Activate with Return, Enter or Space."""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            event.accept()
            if not event.isAutoRepeat():
                self.clicked.emit(self.key)
        else:
            super().keyPressEvent(event)


class Spinner(QWidget):
    """A lightweight timer-driven activity indicator."""

    def __init__(self, size: int = 18, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._advance)
        self.setAccessibleName("Working")
        self.hide()

    def _advance(self) -> None:
        self._angle = (self._angle + 12) % 360
        self.update()

    def start(self) -> None:
        """Show the indicator and start its animation."""
        self.show()
        self._timer.start()

    def stop(self) -> None:
        """Stop the animation and hide the indicator."""
        self._timer.stop()
        self.hide()

    def paintEvent(self, event: QPaintEvent) -> None:
        """Paint an antialiased 270-degree arc."""
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen = QPen(QColor(theme.color("accent")), 2.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawArc(QRectF(self.rect()).adjusted(2, 2, -2, -2), -self._angle * 16, 270 * 16)
        finally:
            painter.end()


class CopyField(QWidget):
    """A read-only public value with transient clipboard confirmation."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("transparent", "true")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.edit = QLineEdit(text)
        self.edit.setReadOnly(True)
        self.edit.setProperty("role", "mono")
        self.edit.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.copy_button = button("Copy", icon_name="copy")
        row.addWidget(self.edit, 1)
        row.addWidget(self.copy_button)
        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.setInterval(1500)
        self._reset_timer.timeout.connect(self._reset_button)
        self.copy_button.clicked.connect(self._copy)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.text())
        self.copy_button.setText("Copied")
        self._reset_timer.start()

    def _reset_button(self) -> None:
        self.copy_button.setText("Copy")

    def set_text(self, text: str) -> None:
        """Replace the public value and reset clipboard feedback."""
        self.edit.setText(text)
        self._reset_timer.stop()
        self._reset_button()

    def text(self) -> str:
        """Return the displayed value."""
        return self.edit.text()


class Page(QWidget):
    """Base page with a centered, optionally scrolling content column."""

    key: str = ""
    title: str = ""

    def __init__(self, ctx: AppContext, parent: QWidget | None = None, *,
                 scroll: bool = True, max_width: int = 1120) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.setProperty("page", "true")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        container = QWidget()
        container.setProperty("transparent", "true")
        center = QHBoxLayout(container)
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(0)
        column = QWidget()
        column.setProperty("transparent", "true")
        column.setMaximumWidth(max_width)
        self.body = QVBoxLayout(column)
        self.body.setContentsMargins(36, 28, 36, 36)
        self.body.setSpacing(18)
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        center.addStretch(1)
        center.addWidget(column, 100)
        center.addStretch(1)
        if scroll:
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.Shape.NoFrame)
            area.setWidget(container)
            root.addWidget(area)
        else:
            root.addWidget(container)

    def on_show(self) -> None:
        """Allow subclasses to refresh when navigation reveals the page."""
        # Most pages need no lifecycle action.

    def on_hide(self) -> None:
        """Allow subclasses to release activity when navigation hides the page."""
        # Most pages need no lifecycle action.

    def refresh_theme(self) -> None:
        """Refresh all child tiles and semantic notice icons."""
        for child in self.findChildren(Tile) + self.findChildren(Notice):
            child.refresh_theme()


def confirm(parent: QWidget | None, title: str, text: str, *, ok_text: str = "Continue",
            danger: bool = False, details: str | None = None) -> bool:
    """Ask for explicit confirmation, with Cancel as the safe default."""
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    box.setIcon(QMessageBox.Icon.Warning if danger else QMessageBox.Icon.Question)
    ok = box.addButton(ok_text, QMessageBox.ButtonRole.AcceptRole)
    if danger:
        set_prop(ok, "kind", "danger")
    cancel = box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    if details is not None:
        box.setDetailedText(details)
    box.exec()
    return box.clickedButton() is ok


def typed_confirm(parent: QWidget | None, title: str, text: str, expected: str, *,
                  ok_text: str = "Terminate") -> bool:
    """Require an exact typed match before accepting a destructive action."""
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(440)
    body = QVBoxLayout(dialog)
    body.setContentsMargins(24, 24, 24, 24)
    body.setSpacing(16)
    body.addWidget(label(text))
    body.addWidget(label(f"Type <b>{html.escape(expected)}</b> to confirm", rich=True))
    edit = QLineEdit()
    edit.setObjectName("typedConfirmEdit")
    edit.setAccessibleName("Confirmation text")
    body.addWidget(edit)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
    ok.setText(ok_text)
    ok.setObjectName("typedConfirmOk")
    ok.setCursor(Qt.CursorShape.PointingHandCursor)
    set_prop(ok, "kind", "danger")
    ok.setEnabled(edit.text() == expected)
    ok.setAutoDefault(False)
    cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
    cancel.setDefault(True)
    edit.textChanged.connect(lambda value: ok.setEnabled(value == expected))

    def accept_match() -> None:
        if edit.text() == expected:
            dialog.accept()
        # An unmatched value intentionally leaves the confirmation open.

    buttons.accepted.connect(accept_match)
    buttons.rejected.connect(dialog.reject)
    body.addWidget(buttons)
    edit.setFocus()
    return dialog.exec() == QDialog.DialogCode.Accepted


def show_error(parent: QWidget | None, title: str, error: dict | str) -> None:
    """Show a plain-text, redacted failure with a useful recovery hint."""
    from . import format as fmt

    details = ""
    kind = None
    if isinstance(error, dict):
        message = error.get("message")
        if not isinstance(message, str) or not message.strip():
            message = "The operation failed. The worker returned no readable error message."
        raw_kind = error.get("kind")
        kind = raw_kind if isinstance(raw_kind, str) else None
        other = {key: value for key, value in error.items() if key != "message"}
        if other:
            try:
                details = fmt.scrub(json.dumps(other, indent=2))
            except (TypeError, ValueError, RecursionError):
                details = "Additional error details could not be displayed because their format was invalid."
    elif isinstance(error, str):
        message = error or "The operation failed. Please try again."
    else:
        message = "The operation failed. The worker returned an invalid error response."
    hints = {"auth": "A credential was rejected. Check it in Credentials.",
             "worker": "Start the worker from Credentials.",
             "capacity": "Try other GPU types."}
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Critical)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(fmt.scrub(message))
    if kind in hints:
        box.setInformativeText(hints[kind])
    if details:
        box.setDetailedText(details)
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    box.exec()
