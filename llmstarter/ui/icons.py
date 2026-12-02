"""Original stroke icons, rendered on demand at the display's pixel ratio."""

from __future__ import annotations

import math
from pathlib import Path
from xml.sax.saxutils import quoteattr

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from . import theme


_SHAPES: dict[str, str] = {
    "rocket": '<path d="M9 15 6 12C9 5 14 3 21 3c0 7-2 12-9 15l-3-3ZM6 12H3l3-5 5-1M12 18v3l5-3 1-5M6 16l-3 5 5-3"/><circle cx="15.5" cy="8.5" r="2"/>',
    "key": '<circle cx="8" cy="8" r="5"/><path d="m11.5 11.5 9 9M16 16l3-3M19 19l3-3"/>',
    "server": '<rect x="4" y="3" width="16" height="7" rx="2"/><rect x="4" y="14" width="16" height="7" rx="2"/><path d="M8 6.5h.01M8 17.5h.01M15 6.5h2M15 17.5h2M12 10v4"/>',
    "chat": '<path d="M7 19 3 22V6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3Z"/><path d="M7 8h10M7 13h6"/>',
    "network": '<path d="m10 5-4 12M14 5l4 12M8 19h8"/><circle cx="12" cy="4" r="3"/><circle cx="5" cy="19" r="3"/><circle cx="19" cy="19" r="3"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7h.01"/>',
    "back": '<path d="m10 5-7 7 7 7M3 12h18"/>',
    "refresh": '<path d="M20 10a8 8 0 0 0-14-5L3 8m0-5v5h5M4 14a8 8 0 0 0 14 5l3-3m0 5v-5h-5"/>',
    "copy": '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 5V3H3v13h2"/>',
    "check": '<path d="m4 12 5 5L20 6"/>',
    "x": '<path d="m5 5 14 14M19 5 5 19"/>',
    "alert": '<path d="M10.3 4a2 2 0 0 1 3.4 0l8 14a2 2 0 0 1-1.7 3H4a2 2 0 0 1-1.7-3Z"/><path d="M12 9v5M12 17.5h.01"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 3"/>',
    "play": '<path d="m7 3 14 9-14 9Z"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "trash": '<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7"/>',
    "settings": '<path d="m9 3-1 3-3 1 1 3-2 2 2 2-1 3 3 1 1 3h6l1-3 3-1-1-3 2-2-2-2 1-3-3-1-1-3Z"/><circle cx="12" cy="12" r="3"/>',
    "external": '<path d="M10 4H4v16h16v-6M14 3h7v7M11 13 21 3"/>',
    "chip": '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 3v3M15 3v3M9 18v3M15 18v3M3 9h3M3 15h3M18 9h3M18 15h3"/><rect x="10" y="10" width="4" height="4" rx="1"/>',
    "shield": '<path d="m12 2 9 4v6c0 5-5 8-9 10-4-2-9-5-9-10V6Z"/><path d="m8 12 3 3 5-6"/>',
    "download": '<path d="M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5"/>',
    "link": '<path d="m9 8 3-3a5 5 0 0 1 7 7l-3 3M15 16l-3 3a5 5 0 0 1-7-7l3-3M8 16l8-8"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 1v3M12 20v3M1 12h3M20 12h3M4 4l2 2M18 18l2 2M4 20l2-2M18 6l2-2"/>',
    "moon": '<path d="M20.8 14.4A9.3 9.3 0 0 1 9.6 3.2a9.2 9.2 0 1 0 11.2 11.2Z"/>',
    "plus": '<path d="M12 4v16M4 12h16"/>',
    "send": '<path d="m3 3 19 9-19 9 3-9Zm3 9h16"/>',
    "arrow-right": '<path d="M3 12h18m-7-7 7 7-7 7"/>',
    "circle": '<circle cx="12" cy="12" r="9"/>',
    "lock": '<rect x="4" y="10" width="16" height="12" rx="2"/><path d="M7 10V7a5 5 0 0 1 10 0v3M12 15v3"/>',
}
NAMES: tuple[str, ...] = tuple(_SHAPES)
_pixmaps: dict[tuple[str, int, str, float], QPixmap] = {}


def svg(name: str, color: str, stroke: float = 2.0) -> bytes:
    """Return a compact, original 24-pixel stroke drawing."""
    shapes = _SHAPES[name]
    if not math.isfinite(stroke) or stroke <= 0:
        raise ValueError("Icon stroke width must be positive and finite.")
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="none" stroke={quoteattr(color)} stroke-width="{stroke:g}" '
        f'stroke-linecap="round" stroke-linejoin="round">{shapes}</svg>'
    ).encode("utf-8")


def pixmap(name: str, size: int, color: str | None = None, dpr: float = 1.0) -> QPixmap:
    """Render and cache a transparent pixmap at its physical resolution."""
    if name not in _SHAPES:
        raise KeyError(name)
    if size <= 0 or not math.isfinite(dpr) or dpr <= 0:
        raise ValueError("Icon size and device pixel ratio must be positive.")
    resolved = theme.color("text") if color is None else color
    key = (name, size, resolved, dpr)
    if key not in _pixmaps:
        pixels = max(1, round(size * dpr))
        rendered = QPixmap(pixels, pixels)
        rendered.fill(Qt.GlobalColor.transparent)
        renderer = QSvgRenderer(QByteArray(svg(name, resolved)))
        if not renderer.isValid():
            raise ValueError(f"Could not render icon {name!r}.")
        painter = QPainter(rendered)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            renderer.render(painter)
        finally:
            painter.end()
        rendered.setDevicePixelRatio(dpr)
        _pixmaps[key] = rendered
    return QPixmap(_pixmaps[key])


def icon(name: str, color: str | None = None) -> QIcon:
    """Build a multi-size icon for Qt controls."""
    result = QIcon()
    for size in (16, 20, 24, 32, 48):
        result.addPixmap(pixmap(name, size, color))
    return result


def asset_path(name: str) -> str:
    """Resolve a packaged asset independently of the working directory."""
    return str((Path(__file__).resolve().parent.parent / "assets" / name).resolve())


def app_icon() -> QIcon:
    """Return the packaged chip-and-pod app icon."""
    return QIcon(asset_path("icon.svg"))
