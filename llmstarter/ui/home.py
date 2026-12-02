"""Home: the tile dashboard. The Deploy tile is the one obvious primary action."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QGridLayout, QWidget

from . import format as fmt
from . import widgets
from .widgets import Page, Tile

_TILES = (
    # key, title, description, icon, (row, col, rowspan, colspan)
    ("deploy", "Deploy LLM on RunPod",
     "Pick a model and a GPU, deploy in minutes, and reach it privately over Tailscale.",
     "rocket", (0, 0, 2, 2)),
    ("credentials", "Credentials", "Connect RunPod and Tailscale. Keys stay on this computer.", "key", (0, 2, 1, 1)),
    ("pods", "My Pods", "See what's running and what it costs. Stop or terminate.", "server", (1, 2, 1, 1)),
    ("chat", "Chat", "Talk to your model over your tailnet.", "chat", (2, 0, 1, 1)),
    ("tailnet", "Tailnet", "Starter devices on your tailnet. Clean up stale ones.", "network", (2, 1, 1, 1)),
    ("about", "About", "Version, security model and links.", "info", (2, 2, 1, 1)),
)
_BULLETS = ["Cheapest GPU that fits, price shown first", "Single-use tailnet key, revoked after join",
            "Failed or cancelled deploys clean up"]


class HomePage(Page):
    """Bento grid of navigation tiles with live badges."""

    key = "home"
    title = "Home"
    open_requested = Signal(str)

    def __init__(self, ctx, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent, max_width=1180)
        self.body.setContentsMargins(36, 22, 36, 18)
        self.body.setSpacing(6)
        self.body.addWidget(widgets.label("LLM STARTER KIT", "eyebrow"))
        self.body.addWidget(widgets.label("Your own LLM on a RunPod GPU", "h1"))
        self.body.addWidget(widgets.label(
            "Pick a model, deploy it on a GPU you choose, and chat with it privately over your tailnet. "
            "Your keys stay on this computer.", "muted"))
        self.body.addSpacing(16)
        grid = QGridLayout()
        grid.setSpacing(18)
        self.tiles: dict[str, Tile] = {}
        for key, title, desc, icon, (row, col, rows, cols) in _TILES:
            primary = key == "deploy"
            tile = Tile(key, title, desc, icon, primary=primary,
                        bullets=_BULLETS if primary else None, cta="Start a deploy" if primary else None)
            tile.clicked.connect(self.open_requested.emit)
            grid.addWidget(tile, row, col, rows, cols)
            self.tiles[key] = tile
        for col in range(3):
            grid.setColumnStretch(col, 1)
        self.body.addLayout(grid)
        self.body.addSpacing(10)
        self.body.addWidget(widgets.label("Credentials  →  Deploy  →  Chat  →  stop billing from My Pods",
                                          "caption"))
        ctx.worker_state_changed.connect(self._update_badges)
        ctx.pods_updated.connect(self._update_badges)
        ctx.deploys_changed.connect(self._update_badges)
        self._update_badges()

    def _update_badges(self, *_args: object) -> None:
        if self.ctx.is_running():
            self.tiles["credentials"].set_badge("Connected", "ok")
        elif self.ctx.worker_state == "starting":
            self.tiles["credentials"].set_badge("Starting…", "info")
        else:
            self.tiles["credentials"].set_badge("Start here", "accent")
        spend = self.ctx.spend_per_hr() if self.ctx.is_running() else None
        self.tiles["pods"].set_badge(fmt.money(spend) if spend else None, "warn")
        self.tiles["deploy"].set_badge("Deploying…" if self.ctx.active_deploys else None, "accent")
