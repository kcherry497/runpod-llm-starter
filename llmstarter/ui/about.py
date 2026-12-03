"""About: version, image, links and the security model in five bullets."""
from __future__ import annotations

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .. import DEFAULT_IMAGE, __version__, creds
from . import icons, theme, widgets
from .widgets import Card, Page

CREDITS = "Made by Kevin Cherry and Morpheus, an AI assistant built on Claude by Anthropic."
LINKS = {
    "runpod-kit": "https://github.com/kcherry497/runpod-kit",
    "tailscale-kit": "https://github.com/kcherry497/tailscale-kit",
    "cred-broker": creds.CRED_BROKER_REPO,
    "architecture": "https://github.com/kcherry497/runpod-llm-starter/blob/main/docs/architecture.md",
}
_LINK_TEXT = {
    "runpod-kit": "RunPod pod control (Python + Bash)",
    "tailscale-kit": "Tailscale API helper and pod bootstrap",
    "cred-broker": "Agent-safe local credential broker",
    "architecture": "How the pieces fit together",
}
SECURITY = (
    ("Keys never touch the GUI.", "A separate worker gets them from cred-broker or your OS keyring; the console "
                                  "never shows, stores or logs a key."),
    ("Single-use keys.", "Each pod gets a one-time Tailscale auth key that is revoked "
                         "as soon as the pod joins."),
    ("Loopback Ollama + tailnet.", "Ollama listens only on the pod's loopback; you reach it through your "
                                   "tailnet, with no public port."),
    ("Terminate cleans up.", "A failed or cancelled deploy terminates its pod and removes its tailnet device; "
                             "Terminate in My Pods does both."),
    ("Tailnet policy.", "Restrict tag:llm-starter so only your devices can reach port 11434 and the pod can't "
                        "reach them."),
)


class AboutPage(Page):
    """Identity, links, security model and disclaimer."""

    key = "about"
    title = "About"
    open_requested = Signal(str)

    def __init__(self, ctx, parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent, max_width=980)
        ident = Card(padding=28)
        row = QHBoxLayout()
        row.setSpacing(24)
        self._logo = QLabel()
        self._logo.setPixmap(icons.app_icon().pixmap(96, 96))
        row.addWidget(self._logo, 0, Qt.AlignmentFlag.AlignTop)
        text = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(6)
        col.addWidget(widgets.label("LLM Starter", "h1"))
        col.addWidget(widgets.label("Deploy an Ollama model on a RunPod GPU and reach it privately over Tailscale.",
                                    "muted"))
        self.credits_label = widgets.label(CREDITS, "body")
        col.addWidget(self.credits_label)
        self.version_label = widgets.label(f"Version {__version__}", "body", selectable=True)
        self.image_label = widgets.label("", "caption", selectable=True)
        col.addSpacing(6)
        col.addWidget(self.version_label)
        col.addWidget(self.image_label)
        text.addLayout(col)
        row.addLayout(text, 1)
        ident.body.addLayout(row)
        self.body.addWidget(ident)

        links = Card()
        links.body.addWidget(widgets.label("Building blocks", "h3"))
        self._link_labels: list[tuple[QLabel, str]] = []
        for key, url in LINKS.items():
            line = QHBoxLayout()
            anchor = widgets.label("", rich=True, wrap=False)
            self._link_labels.append((anchor, key))
            line.addWidget(anchor)
            line.addWidget(widgets.label(_LINK_TEXT[key], "caption"), 1)
            links.body.addLayout(line)
        self.body.addWidget(links)

        security = Card()
        security.body.addWidget(widgets.label("Security model", "h3"))
        self._shield_icons: list[QLabel] = []
        for title, detail in SECURITY:
            line = QHBoxLayout()
            line.setSpacing(12)
            icon = QLabel()
            icon.setFixedSize(20, 20)
            self._shield_icons.append(icon)
            line.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
            line.addWidget(widgets.label(f"<b>{html.escape(title)}</b> {html.escape(detail)}", rich=True), 1)
            security.body.addLayout(line)
        self.body.addWidget(security)
        self.body.addWidget(widgets.label("Not affiliated with RunPod or Tailscale. RunPod and Tailscale are "
                                          "trademarks of their respective owners.", "caption"))
        ctx.hello.connect(lambda _data: self._update_image())
        self._update_image()
        self.refresh_theme()

    def _update_image(self) -> None:
        image = self.ctx.worker_info.get("image")
        self.image_label.setText(f"Image {image}" if isinstance(image, str) and image
                                 else f"Image {DEFAULT_IMAGE} (default)")

    def on_show(self) -> None:
        """Refresh the image name from the worker when it is running."""
        if self.ctx.is_running():
            self.ctx.call("ping", on_ok=self._on_ping, on_error=lambda _error: None)

    def _on_ping(self, result: object) -> None:
        if isinstance(result, dict) and isinstance(result.get("image"), str):
            self.image_label.setText(f"Image {result['image']}")

    def refresh_theme(self) -> None:
        """Re-color link anchors and bullet icons for the current theme."""
        super().refresh_theme()
        accent2 = theme.color("accent2")
        for anchor, key in self._link_labels:
            anchor.setText(f'<a href="{html.escape(LINKS[key])}" style="color:{accent2}; text-decoration:none;">'
                           f'{html.escape(key)} ↗</a>')
        for icon in self._shield_icons:
            icon.setPixmap(icons.pixmap("shield", 20, theme.color("success"), self.devicePixelRatioF()))
