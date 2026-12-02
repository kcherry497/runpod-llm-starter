"""The console window: top bar + stacked pages, menus, status bar (worker, credentials, spend), tray."""
from __future__ import annotations

import html

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow, QMenu, QStackedWidget, QSystemTrayIcon,
    QVBoxLayout, QWidget,
)

from . import format as fmt
from . import icons, theme, widgets
from .about import LINKS, AboutPage
from .autostop import AutoStop
from .chat import ChatPage
from .credentials import CredentialsPage
from .deploy_page import DeployPage
from .home import HomePage
from .pods import PodsPage
from .settings_dialog import SettingsDialog
from .tailnet import TailnetPage
from .widgets import Page

PAGE_ORDER = ("home", "deploy", "credentials", "pods", "chat", "tailnet", "about")
_WORKER_TEXT = {"stopped": ("faint", "Worker stopped — open Credentials"),
                "starting": ("warning", "Starting worker…"),
                "running": ("success", "Worker running"),
                "failed": ("danger", "Worker failed — see Credentials")}
_TRAY_ICONS = {"info": QSystemTrayIcon.MessageIcon.Information, "success": QSystemTrayIcon.MessageIcon.Information,
               "warning": QSystemTrayIcon.MessageIcon.Warning, "danger": QSystemTrayIcon.MessageIcon.Critical}


class MainWindow(QMainWindow):
    """Hosts every page; owns navigation, theme switching, status and close safety."""

    def __init__(self, ctx, *, auto_start: bool = True) -> None:
        super().__init__()
        self.ctx = ctx
        self._closing_after_cancel = False
        self.setWindowTitle("LLM Starter")
        self.setWindowIcon(icons.app_icon())
        self.setMinimumSize(980, 680)

        central = QWidget()
        central.setObjectName("AppBackground")
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_top_bar())
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        classes = {"home": HomePage, "deploy": DeployPage, "credentials": CredentialsPage, "pods": PodsPage,
                   "chat": ChatPage, "tailnet": TailnetPage, "about": AboutPage}
        self.pages: dict[str, Page] = {}
        for key in PAGE_ORDER:
            page = classes[key](ctx)
            self.pages[key] = page
            self.stack.addWidget(page)
            signal = getattr(page, "open_requested", None)
            if signal is not None:
                signal.connect(self.show_page)
        self.pages["deploy"].chat_requested.connect(self._open_chat)

        self._build_menus()
        self._build_status_bar()
        self.autostop = AutoStop(ctx, self)
        self.tray = self._build_tray()

        ctx.worker_state_changed.connect(self._update_worker_status)
        ctx.hello.connect(self._update_creds_status)
        ctx.pods_updated.connect(self._update_spend)
        ctx.notify.connect(self._on_notify)
        ctx.deploys_changed.connect(self._maybe_finish_close)
        QShortcut(QKeySequence("Alt+Left"), self, activated=lambda: self.show_page("home"))

        geometry = ctx.settings.value("ui/geometry")
        if geometry is None or not self.restoreGeometry(geometry):
            self.resize(1280, 800)
        self._current = ""
        self.show_page("home")
        self._update_worker_status(ctx.worker_state)
        if auto_start and str(ctx.settings.value("worker/autostart", "false")).lower() == "true":
            ctx.start_worker()

    # ----- construction ------------------------------------------------------------------

    def _build_top_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("TopBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(20, 8, 16, 8)
        row.setSpacing(10)
        self._brand_icon = QLabel()
        self._brand_icon.setPixmap(icons.app_icon().pixmap(24, 24))
        self._brand_text = widgets.label("LLM Starter", "h3", wrap=False)
        self.back_button = widgets.button("Home", "nav", "back")
        self.back_button.clicked.connect(lambda: self.show_page("home"))
        self.back_button.setToolTip("Back to Home (Alt+Left)")
        self._title_sep = widgets.label("/", "caption", wrap=False)
        self.title_label = widgets.label("", "h3", wrap=False)
        self.theme_button = widgets.button("", "ghost")
        self.theme_button.setIconSize(QSize(20, 20))
        self.theme_button.clicked.connect(lambda: self.set_theme("light" if theme.current() == "dark" else "dark"))
        for button in (self.back_button, self.theme_button):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # mouse targets; Alt+Left and View menu cover keyboard
        for widget in (self._brand_icon, self._brand_text, self.back_button, self._title_sep, self.title_label):
            row.addWidget(widget)
        row.addStretch(1)
        row.addWidget(self.theme_button)
        return bar

    def _build_menus(self) -> None:
        menu_file = self.menuBar().addMenu("&File")
        settings = QAction("Settings…", self, shortcut=QKeySequence("Ctrl+,"))
        settings.triggered.connect(self.open_settings)
        menu_file.addAction(settings)
        menu_file.addSeparator()
        quit_action = QAction("Quit", self, shortcut=QKeySequence("Ctrl+Q"))
        quit_action.triggered.connect(self.close)
        menu_file.addAction(quit_action)

        menu_view = self.menuBar().addMenu("&View")
        group = QActionGroup(self)
        group.setExclusive(True)
        self._theme_actions: dict[str, QAction] = {}
        for name, text in (("dark", "Dark theme"), ("light", "Light theme")):
            action = QAction(text, self, checkable=True)
            action.triggered.connect(lambda _checked=False, n=name: self.set_theme(n))
            group.addAction(action)
            menu_view.addAction(action)
            self._theme_actions[name] = action

        menu_go = self.menuBar().addMenu("&Go")
        for index, key in enumerate(PAGE_ORDER, start=1):
            title = self.pages[key].title
            action = QAction(title, self, shortcut=QKeySequence(f"Ctrl+{index}"))
            action.triggered.connect(lambda _checked=False, k=key: self.show_page(k))
            menu_go.addAction(action)

        menu_help = self.menuBar().addMenu("&Help")
        about = QAction("About LLM Starter", self)
        about.triggered.connect(lambda: self.show_page("about"))
        menu_help.addAction(about)
        arch = QAction("Architecture (web)", self)
        arch.triggered.connect(lambda: QDesktopServices.openUrl(QUrl(LINKS["architecture"])))
        menu_help.addAction(arch)
        self._sync_theme_controls()

    def _build_status_bar(self) -> None:
        bar = self.statusBar()
        bar.setSizeGripEnabled(False)
        self.worker_label = QLabel()
        self.worker_label.setObjectName("workerStatus")
        self.worker_label.setTextFormat(Qt.TextFormat.RichText)
        self.creds_label = QLabel()
        self.creds_label.setObjectName("credsStatus")
        self.creds_label.setTextFormat(Qt.TextFormat.PlainText)
        self.creds_label.hide()
        self.spend_label = QLabel("Spend —")
        self.spend_label.setObjectName("spendStatus")
        self.spend_label.setTextFormat(Qt.TextFormat.PlainText)
        self.spend_label.setToolTip("Sum of the hourly price of your running pods (RunPod). "
                                    "Refreshed every 60 s while the worker runs.")
        bar.addWidget(self.worker_label)
        bar.addWidget(self.creds_label)
        bar.addPermanentWidget(self.spend_label)

    def _build_tray(self) -> QSystemTrayIcon | None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return None
        tray = QSystemTrayIcon(icons.app_icon(), self)
        tray.setToolTip("LLM Starter")
        menu = QMenu(self)
        menu.addAction("Show console", self._raise_window)
        menu.addAction("Quit", self.close)
        tray.setContextMenu(menu)
        tray.show()
        return tray

    # ----- navigation --------------------------------------------------------------------

    def show_page(self, key: str) -> None:
        """Make `key` the visible page (KeyError for an unknown key)."""
        page = self.pages[key]
        if self._current and self._current != key:
            self.pages[self._current].on_hide()
        self.stack.setCurrentWidget(page)
        self._current = key
        on_home = key == "home"
        self.back_button.setVisible(not on_home)
        self._title_sep.setVisible(not on_home)
        self.title_label.setVisible(not on_home)
        self._brand_icon.setVisible(on_home)
        self._brand_text.setVisible(on_home)
        self.title_label.setText(page.title)
        page.on_show()

    def current_key(self) -> str:
        """Key of the visible page."""
        return self._current

    def _open_chat(self, result: dict) -> None:
        if isinstance(result, dict) and isinstance(result.get("url"), str):
            self.pages["chat"].set_endpoint(result["url"], str(result.get("model") or ""))
        self.show_page("chat")

    def open_settings(self) -> None:
        """Show the settings dialog; refresh the pods page's auto-stop line afterwards."""
        SettingsDialog(self.ctx, self).exec()
        pods = self.pages["pods"]
        if hasattr(pods, "update_autostop_label"):
            pods.update_autostop_label()

    # ----- theme -------------------------------------------------------------------------

    def set_theme(self, name: str) -> None:
        """Apply and persist a theme, then re-render theme-dependent pixmaps."""
        theme.apply(QApplication.instance(), name)
        self.ctx.settings.setValue("ui/theme", name)
        self.ctx.theme_changed.emit(name)
        for page in self.pages.values():
            page.refresh_theme()
        self._sync_theme_controls()
        self._update_worker_status(self.ctx.worker_state)

    def _sync_theme_controls(self) -> None:
        current = theme.current()
        self._theme_actions[current].setChecked(True)
        target = "light" if current == "dark" else "dark"
        self.theme_button.setIcon(icons.icon("sun" if current == "dark" else "moon", theme.color("muted")))
        self.theme_button.setToolTip(f"Switch to {target} theme")

    # ----- status ------------------------------------------------------------------------

    def _update_worker_status(self, state: str) -> None:
        token, text = _WORKER_TEXT.get(state, ("faint", state))
        if state == "running":
            text = f"Worker running · {self.ctx.backend}"
        self.worker_label.setText(f'<span style="color:{theme.color(token)}">●</span> {html.escape(text)}')
        if state != "running":
            self.spend_label.setText("Spend —")
            self.creds_label.hide()

    def _update_creds_status(self, data: dict) -> None:
        parts = [f"{name} {'✓' if data.get(key) else '✗'}" for key, name in (("runpod", "RunPod"),
                                                                             ("tailscale", "Tailscale"))]
        self.creds_label.setText(" · ".join(parts))
        self.creds_label.show()

    def _update_spend(self, pods: list) -> None:
        self.spend_label.setText(f"Spend {fmt.money(fmt.spend_per_hr(pods))}")

    def _on_notify(self, kind: str, text: str) -> None:
        self.statusBar().showMessage(text, 10000)
        if self.tray is not None:
            self.tray.showMessage("LLM Starter", text, _TRAY_ICONS.get(kind, QSystemTrayIcon.MessageIcon.Information),
                                  8000)

    def _raise_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    # ----- close safety ------------------------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:
        """Never kill the worker mid-deploy: cancel first, close once cleanup finished."""
        if self.ctx.active_deploys:
            if self._closing_after_cancel:
                event.ignore()
                return
            if not widgets.confirm(self, "A deploy is still running",
                                   "Closing cancels it; the worker then terminates the pod and removes its tailnet "
                                   "device. Cancel the deploy and close when cleanup finishes?",
                                   ok_text="Cancel deploy and close", danger=True):
                event.ignore()
                return
            self._closing_after_cancel = True
            for deploy_id in list(self.ctx.active_deploys):
                self.ctx.cancel_deploy(deploy_id)
            self.statusBar().showMessage("Cleaning up the cancelled deploy… the window closes when it's done.")
            event.ignore()
            return
        self.ctx.settings.setValue("ui/geometry", self.saveGeometry())
        if self.tray is not None:
            self.tray.hide()
        self.ctx.shutdown_worker()
        event.accept()

    def _maybe_finish_close(self) -> None:
        if self._closing_after_cancel and not self.ctx.active_deploys:
            self._closing_after_cancel = False
            self.close()
