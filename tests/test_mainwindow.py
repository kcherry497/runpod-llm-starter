"""MainWindow: constructs without a worker, every page reachable, theme, spend, close safety."""
from __future__ import annotations

import unittest
from unittest import mock

import support

from PySide6.QtWidgets import QApplication

PAGES = ("home", "deploy", "credentials", "pods", "chat", "tailnet", "about")


class MainWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        support.app()

    def setUp(self) -> None:
        from llmstarter.ui.mainwindow import MainWindow
        self.ctx = support.make_context()
        self.window = MainWindow(self.ctx, auto_start=False)
        self.window.resize(1280, 800)
        self.window.show()
        support.pump(50)

    def tearDown(self) -> None:
        self.ctx.active_deploys.clear()
        self.window.close()
        self.window.deleteLater()
        support.pump(20)

    def test_constructs_without_worker(self) -> None:
        self.assertEqual(self.ctx.worker_state, "stopped")
        self.assertIsNone(self.ctx.client)
        self.assertEqual(self.window.current_key(), "home")
        self.assertIn("Worker stopped", self.window.worker_label.text())

    def test_every_page_can_be_shown(self) -> None:
        for key in PAGES:
            self.window.show_page(key)
            support.pump(10)
            self.assertEqual(self.window.current_key(), key)
            self.assertIs(self.window.stack.currentWidget(), self.window.pages[key])
            self.assertEqual(self.window.back_button.isHidden(), key == "home")
        with self.assertRaises(KeyError):
            self.window.show_page("nope")

    def test_about_credits_the_authors(self) -> None:
        self.window.show_page("about")
        support.pump(10)
        about = self.window.pages["about"]
        self.assertTrue(about.credits_label.isVisible())
        self.assertIn("Kevin Cherry", about.credits_label.text())
        self.assertIn("Morpheus", about.credits_label.text())

    def test_home_tiles_open_pages(self) -> None:
        home = self.window.pages["home"]
        for key in PAGES[1:]:
            self.window.show_page("home")
            home.tiles[key].clicked.emit(key)
            self.assertEqual(self.window.current_key(), key)

    def test_theme_switch(self) -> None:
        from llmstarter.ui import theme
        self.window.set_theme("light")
        self.assertEqual(theme.current(), "light")
        self.assertEqual(self.ctx.settings.value("ui/theme"), "light")
        self.assertIn("#f8fafc", QApplication.instance().styleSheet())
        self.window.set_theme("dark")
        self.assertEqual(theme.current(), "dark")

    def test_spend_in_status_bar(self) -> None:
        self.assertEqual(self.window.spend_label.text(), "Spend —")
        self.ctx.pods_updated.emit([{"state": "RUNNING", "cost": 0.27}, {"state": "EXITED", "cost": 1.0}])
        self.assertEqual(self.window.spend_label.text(), "Spend $0.27/hr")

    def test_close_is_blocked_while_deploying_unless_confirmed(self) -> None:
        self.ctx.active_deploys.add(42)
        with mock.patch("llmstarter.ui.widgets.confirm", return_value=False):
            self.assertFalse(self.window.close())
        self.assertTrue(self.window.isVisible())
        self.ctx.active_deploys.clear()
        self.assertTrue(self.window.close())


if __name__ == "__main__":
    unittest.main()
