"""Shared palettes and the console's application stylesheet."""

from __future__ import annotations

import math
import re
from pathlib import Path

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication


DARK: dict[str, str] = {
    "bg0": "#0f172a", "bg1": "#1e1b4b", "surface": "#151d33",
    "surface2": "#1e2945", "border": "#2a3657", "text": "#e2e8f0",
    "muted": "#94a3b8", "faint": "#64748b", "accent": "#a78bfa",
    "accent2": "#22d3ee", "accent_strong": "#7c3aed", "on_accent": "#ffffff",
    "success": "#34d399", "warning": "#fbbf24", "danger": "#f87171",
    "info": "#60a5fa", "success_bg": "#0e2f2a", "warning_bg": "#33290f",
    "danger_bg": "#3a1621", "info_bg": "#18254a",
}
LIGHT: dict[str, str] = {
    "bg0": "#f8fafc", "bg1": "#eef2ff", "surface": "#ffffff",
    "surface2": "#f1f5f9", "border": "#dbe2ee", "text": "#0f172a",
    "muted": "#475569", "faint": "#94a3b8", "accent": "#7c3aed",
    "accent2": "#0891b2", "accent_strong": "#6d28d9", "on_accent": "#ffffff",
    "success": "#059669", "warning": "#b45309", "danger": "#dc2626",
    "info": "#2563eb", "success_bg": "#dcfce7", "warning_bg": "#fef3c7",
    "danger_bg": "#fee2e2", "info_bg": "#e0e7ff",
}
_current = "dark"


def _asset(name: str) -> str:
    """Forward-slash absolute path of a bundled asset, for QSS url()."""
    return (Path(__file__).resolve().parent.parent / "assets" / name).as_posix()


def palette(name: str) -> dict[str, str]:
    """Return an independent copy of a named palette."""
    if name == "dark":
        return DARK.copy()
    if name == "light":
        return LIGHT.copy()
    raise ValueError(f"Unknown theme: {name!r}; choose 'dark' or 'light'.")


def rgba(hex_color: str, alpha: float) -> str:
    """Convert a six-digit RGB color and opacity to a QSS color."""
    if re.fullmatch(r"#[0-9a-fA-F]{6}", hex_color) is None:
        raise ValueError("Expected a color in #RRGGBB form.")
    if not math.isfinite(alpha) or not 0 <= alpha <= 1:
        raise ValueError("Opacity must be between 0 and 1.")
    red, green, blue = (int(hex_color[index:index + 2], 16) for index in (1, 3, 5))
    return f"rgba({red}, {green}, {blue}, {alpha:g})"


def stylesheet(name: str) -> str:
    """Build every shared widget style from the selected palette."""
    p = palette(name)
    hover_border = rgba(p["accent"], 0.7) if name == "dark" else p["accent"]
    qss = f"""
QWidget {{ color: {p['text']}; font-size: 14px; }}
QMainWindow, QDialog {{ background: {p['bg0']}; }}
QWidget#AppBackground {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 {p['bg0']}, stop:1 {p['bg1']});
}}
QStackedWidget, QScrollArea, QScrollArea > QWidget > QWidget,
QWidget[page="true"], QWidget[transparent="true"] {{ background: transparent; border: none; }}
QFrame#TopBar {{
    background: {rgba(p['bg0'], 0.55)}; border: none;
    border-bottom: 1px solid {p['border']}; min-height: 56px;
}}
QFrame[card="true"] {{
    background: {p['surface']}; border: 1px solid {p['border']}; border-radius: 16px;
}}
QFrame[card="true"][selected="true"] {{ border: 2px solid {p['accent']}; }}
QFrame[card="true"][clickable="true"]:hover {{ border-color: {hover_border}; }}
QFrame[tile="normal"] {{
    background: {p['surface']}; border: 1px solid {p['border']}; border-radius: 20px;
}}
QFrame[tile="normal"]:hover {{ background: {p['surface2']}; border-color: {p['accent']}; }}
QFrame[tile="normal"]:focus {{ border: 2px solid {p['accent2']}; }}
QFrame[tile="primary"] {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #5b21b6, stop:0.5 #7c3aed, stop:1 #0e7490);
    border: 1px solid {rgba('#a78bfa', 0.6)}; border-radius: 24px;
}}
QFrame[tile="primary"]:hover {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #6d28d9, stop:0.5 #8b5cf6, stop:1 #0891b2);
}}
QFrame[tile="primary"]:focus {{ border: 2px solid {p['accent2']}; }}
QLabel {{ background: transparent; border: none; }}
QLabel[chip="normal"] {{
    min-width: 52px; min-height: 52px; background: {rgba(p['accent'], 0.14)}; border-radius: 14px;
}}
QLabel[chip="primary"] {{
    min-width: 64px; min-height: 64px; background: {rgba('#ffffff', 0.16)}; border-radius: 16px;
}}
QLabel[role="eyebrow"] {{ font-size: 12px; font-weight: 700; color: {p['accent2']}; }}
QLabel[role="h1"] {{ font-size: 30px; font-weight: 700; }}
QLabel[role="h2"] {{ font-size: 21px; font-weight: 650; }}
QLabel[role="h3"] {{ font-size: 16px; font-weight: 600; }}
QLabel[role="body"] {{ font-size: 14px; color: {p['text']}; }}
QLabel[role="muted"] {{ color: {p['muted']}; }}
QLabel[role="caption"] {{ font-size: 12px; color: {p['faint']}; }}
QLabel[role="mono"], QLineEdit[role="mono"] {{
    font-size: 13px; color: {p['text']}; background: {p['surface2']};
    padding: 8px 10px; border-radius: 8px;
}}
QLabel[role="tile-title"] {{ font-size: 18px; font-weight: 650; }}
QLabel[role="tile-title-primary"] {{ font-size: 30px; font-weight: 750; }}
QLabel[role="tile-desc"] {{ font-size: 13px; color: {p['muted']}; }}
QLabel[role="tile-desc-primary"] {{ font-size: 16px; color: {rgba('#ffffff', 0.88)}; }}
QLabel[pill] {{ border-radius: 10px; padding: 3px 10px; font-size: 12px; font-weight: 600; }}
QFrame[tile="primary"] QLabel {{ color: #ffffff; background: transparent; }}
QFrame[tile="primary"] QLabel[chip="primary"] {{ background: {rgba('#ffffff', 0.16)}; }}
QFrame[tile="primary"] QLabel[role="tile-desc-primary"] {{ color: {rgba('#ffffff', 0.88)}; }}
QFrame[tile="primary"] QLabel[bullet="true"] {{ font-size: 14px; }}
QFrame[tile="primary"] QLabel[cta="true"] {{ font-size: 14px; font-weight: 600; }}
QFrame[notice] QLabel {{ background: transparent; }}
QLabel[role="notice-title"] {{ font-weight: 600; }}
QPushButton {{
    background: {p['surface2']}; border: 1px solid {p['border']}; border-radius: 10px;
    padding: 8px 16px; color: {p['text']}; font-weight: 600;
}}
QPushButton:hover {{ border-color: {p['accent']}; }}
QPushButton:pressed {{ background: {p['surface']}; }}
QPushButton:focus {{ border-color: {p['accent2']}; }}
QPushButton[kind="primary"], QPushButton[kind="hero"] {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #7c3aed, stop:1 #0891b2);
    color: #ffffff; border: 1px solid transparent;
}}
QPushButton[kind="primary"]:hover, QPushButton[kind="hero"]:hover {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #8b5cf6, stop:1 #06b6d4);
}}
QPushButton[kind="primary"]:pressed, QPushButton[kind="hero"]:pressed {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #6d28d9, stop:1 #0e7490);
}}
QPushButton[kind="hero"] {{ font-size: 17px; padding: 14px 30px; border-radius: 14px; }}
QPushButton[kind="primary"]:focus, QPushButton[kind="hero"]:focus {{ border-color: {p['accent2']}; }}
QPushButton[kind="danger"] {{ background: transparent; border-color: {p['danger']}; color: {p['danger']}; }}
QPushButton[kind="danger"]:hover {{ background: {p['danger_bg']}; }}
QPushButton[kind="ghost"], QPushButton[kind="nav"] {{ background: transparent; border-color: transparent; }}
QPushButton[kind="ghost"] {{ color: {p['accent']}; }}
QPushButton[kind="nav"] {{ color: {p['muted']}; }}
QPushButton[kind="ghost"]:hover, QPushButton[kind="nav"]:hover {{ background: {rgba(p['accent'], 0.12)}; }}
QPushButton[kind="nav"]:hover {{ color: {p['text']}; }}
QPushButton[kind="ghost"]:focus, QPushButton[kind="nav"]:focus,
QPushButton[kind="danger"]:focus {{ border-color: {p['accent2']}; }}
QPushButton:disabled, QPushButton[kind]:disabled {{
    background: {p['surface2']}; color: {p['faint']}; border: 1px solid {rgba(p['border'], 0.5)};
}}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {{
    background: {p['surface2']}; color: {p['text']}; border: 1px solid {p['border']};
    border-radius: 10px; padding: 8px 10px;
    selection-background-color: {p['accent_strong']}; selection-color: {p['on_accent']};
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus,
QPlainTextEdit:focus, QTextEdit:focus {{ border-color: {p['accent']}; }}
QLineEdit[invalid="true"] {{ border-color: {p['danger']}; }}
QComboBox QAbstractItemView {{
    background: {p['surface']}; color: {p['text']}; border: 1px solid {p['border']};
    selection-background-color: {rgba(p['accent'], 0.25)}; selection-color: {p['text']};
}}
QTableWidget, QTableView, QListWidget {{
    background: {p['surface']}; alternate-background-color: {p['surface2']};
    color: {p['text']}; border: 1px solid {p['border']}; border-radius: 12px;
    gridline-color: {p['border']}; outline: none;
}}
QTableWidget::item, QTableView::item, QListWidget::item {{ padding: 6px 8px; border: none; }}
QTableWidget::item:selected, QTableView::item:selected, QListWidget::item:selected {{
    background: {rgba(p['accent'], 0.22)}; color: {p['text']};
}}
QHeaderView::section {{
    background: {p['surface2']}; color: {p['muted']}; font-size: 12px; font-weight: 600;
    padding: 8px; border: none; border-bottom: 1px solid {p['border']};
}}
QTableCornerButton::section {{ background: {p['surface2']}; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0px; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
    background: {rgba(p['muted'], 0.35)}; border-radius: 5px;
}}
QScrollBar::handle:vertical {{ min-height: 24px; }}
QScrollBar::handle:horizontal {{ min-width: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0px; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QRadioButton, QCheckBox {{ color: {p['text']}; spacing: 8px; background: transparent; }}
QRadioButton::indicator, QCheckBox::indicator, QTableView::indicator {{
    width: 18px; height: 18px; background: {p['surface']}; border: 2px solid {p['muted']};
}}
QRadioButton::indicator {{ border-radius: 10px; }}
QCheckBox::indicator, QTableView::indicator {{ border-radius: 5px; }}
QRadioButton::indicator:checked {{
    background: {p['accent_strong']}; border-color: {p['accent_strong']}; image: url({_asset('dot.svg')});
}}
QCheckBox::indicator:checked, QCheckBox::indicator:indeterminate, QTableView::indicator:checked {{
    background: {p['accent_strong']}; border-color: {p['accent_strong']}; image: url({_asset('check.svg')});
}}
QRadioButton::indicator:hover, QCheckBox::indicator:hover, QTableView::indicator:hover {{ border-color: {p['accent']}; }}
QRadioButton::indicator:disabled, QCheckBox::indicator:disabled, QTableView::indicator:disabled {{
    border-color: {p['faint']}; background: {p['surface2']};
}}
QStatusBar {{
    background: {rgba(p['bg0'], 0.8)}; border-top: 1px solid {p['border']};
    color: {p['muted']}; font-size: 12px;
}}
QStatusBar QLabel {{ background: transparent; color: {p['muted']}; font-size: 12px; }}
QStatusBar::item {{ border: none; }}
QMenuBar {{ background: {p['bg0']}; color: {p['text']}; }}
QMenuBar::item {{ background: transparent; padding: 6px 10px; }}
QMenuBar::item:selected {{ background: {rgba(p['accent'], 0.2)}; }}
QMenu {{ background: {p['surface']}; color: {p['text']}; border: 1px solid {p['border']}; border-radius: 10px; }}
QMenu::item {{ padding: 6px 18px; }}
QMenu::item:selected {{ background: {rgba(p['accent'], 0.2)}; }}
QToolTip {{
    background: {p['surface2']}; color: {p['text']}; border: 1px solid {p['border']};
    border-radius: 6px; padding: 6px;
}}
QProgressBar {{
    background: {p['surface2']}; border: none; border-radius: 6px;
    min-height: 12px; text-align: center; color: {p['text']};
}}
QProgressBar::chunk {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {p['accent']}, stop:1 {p['accent2']});
    border-radius: 6px;
}}
QFrame[separator="true"] {{ background: {p['border']}; border: none; min-height: 1px; max-height: 1px; }}
"""
    pill_colors = {
        "ok": (p["success_bg"], p["success"]),
        "bad": (p["danger_bg"], p["danger"]),
        "warn": (p["warning_bg"], p["warning"]),
        "neutral": (p["surface2"], p["muted"]),
        "accent": (rgba(p["accent"], 0.16), p["accent"]),
        "info": (p["info_bg"], p["info"]),
    }
    for kind, (background, foreground) in pill_colors.items():
        qss += f'\nQLabel[pill="{kind}"] {{ background: {background}; color: {foreground}; }}\n'
    qss += f"""
QFrame[tile="primary"] QLabel[pill] {{ background: {rgba('#ffffff', 0.18)}; color: #ffffff; }}
"""
    for kind in ("info", "success", "warning", "danger"):
        qss += f"""
QFrame[notice="{kind}"] {{
    background: {p[kind + '_bg']}; border: 1px solid {rgba(p[kind], 0.35)};
    border-left: 4px solid {p[kind]}; border-radius: 12px;
}}
QFrame[notice="{kind}"] QLabel[role="notice-title"] {{ color: {p[kind]}; }}
"""
    return qss


def apply(app: QApplication, name: str) -> None:
    """Apply Fusion, the palette, fallback fonts and the shared QSS."""
    global _current
    p = palette(name)
    app.setStyle("Fusion")
    qt_palette = QPalette()
    roles = {
        "Window": "bg0", "WindowText": "text", "Base": "surface",
        "AlternateBase": "surface2", "Text": "text", "Button": "surface2",
        "ButtonText": "text", "Highlight": "accent_strong", "HighlightedText": "on_accent",
        "ToolTipBase": "surface2", "ToolTipText": "text", "PlaceholderText": "muted", "Link": "accent2",
    }
    for role, token in roles.items():
        qt_palette.setColor(getattr(QPalette.ColorRole, role), QColor(p[token]))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        qt_palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(p["faint"]))
    app.setPalette(qt_palette)
    font = QFont()
    font.setFamilies([
        "Inter", "Segoe UI", "SF Pro Text", "Helvetica Neue", "Ubuntu",
        "Cantarell", "Noto Sans", "DejaVu Sans",
    ])
    font.setPixelSize(14)
    app.setFont(font)
    _current = name
    app.setStyleSheet(stylesheet(name))


def current() -> str:
    """Return the most recently applied theme name."""
    return _current


def color(token: str) -> str:
    """Read a token from the active palette."""
    return palette(_current)[token]
