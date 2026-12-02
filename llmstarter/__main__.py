"""Launch the LLM Starter desktop console."""
from __future__ import annotations

import sys

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from .ui import icons, theme
from .ui.context import AppContext
from .ui.mainwindow import MainWindow


def main(argv: list[str] | None = None) -> int:
    """Create the application and run the Qt event loop."""
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv if argv is None else argv)
    app.setApplicationName("LLM Starter")
    app.setOrganizationName("llmstarter")
    app.setDesktopFileName("llmstarter")
    app.setWindowIcon(icons.app_icon())
    settings = QSettings("llmstarter", "console")
    name = settings.value("ui/theme")
    theme.apply(app, name if name in ("dark", "light") else "dark")
    ctx = AppContext(settings)
    win = MainWindow(ctx)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
