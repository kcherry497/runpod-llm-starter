"""PodsPage filled from fixtures; confirm gates on start/stop/terminate."""
from __future__ import annotations

import unittest
from unittest import mock

import support

from PySide6.QtCore import Qt


class Recorder:
    def __init__(self) -> None:
        self.calls: list = []

    def __call__(self, method, params=None, *, on_ok=None, on_error=None, on_event=None) -> int:
        self.calls.append((method, params))
        return len(self.calls)


class PodsPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        support.app()

    def setUp(self) -> None:
        from llmstarter.ui.pods import PodsPage
        self.ctx = support.make_context()
        self.ctx._state = "running"          # buttons need a running worker; no process is started
        self.page = PodsPage(self.ctx)
        self.page.resize(1200, 800)
        self.page.show()
        self.page.fill([dict(p) for p in support.FIXTURE_PODS])
        self.recorder = Recorder()
        self.ctx.call = self.recorder
        self.ctx.refresh_pods = lambda: None

    def tearDown(self) -> None:
        self.page.close()

    def row_of(self, pod_id: str) -> int:
        return next(r for r in range(self.page.table.rowCount())
                    if self.page.table.item(r, 0).data(Qt.ItemDataRole.UserRole) == pod_id)

    def test_fill_from_fixture(self) -> None:
        table = self.page.table
        self.assertEqual(table.rowCount(), 3)
        self.assertEqual([self.page.row_kind(r) for r in range(3)], ["starter", "exited", "other"])
        run = self.row_of("pod-run-1")
        self.assertEqual(table.item(run, 3).text(), "$0.27/hr")
        self.assertEqual(table.item(run, 4).text(), "1h 30m")
        self.assertEqual(table.item(self.row_of("pod-other-3"), 2).text(), "2× A40")
        self.assertIn("EXITED", table.item(self.row_of("pod-exit-2"), 1).text())
        self.assertFalse(self.page.exited_notice.isHidden())
        starter_bg = table.item(run, 0).background().color()
        other_bg = table.item(self.row_of("pod-other-3"), 0).background().color()
        self.assertNotEqual(starter_bg.name(QColorFormat()), other_bg.name(QColorFormat()))

    def test_buttons_follow_selection(self) -> None:
        self.page.select_pod("pod-exit-2")
        self.assertTrue(self.page.start_button.isEnabled())
        self.assertFalse(self.page.stop_button.isEnabled())
        self.page.select_pod("pod-run-1")
        self.assertFalse(self.page.start_button.isEnabled())
        self.assertTrue(self.page.stop_button.isEnabled())
        self.assertTrue(self.page.terminate_button.isEnabled())

    def test_start_requires_confirmation(self) -> None:
        self.page.select_pod("pod-exit-2")
        with mock.patch("llmstarter.ui.widgets.confirm", return_value=False) as confirm:
            self.page.start_button.click()
        confirm.assert_called_once()
        self.assertEqual(self.recorder.calls, [])
        with mock.patch("llmstarter.ui.widgets.confirm", return_value=True):
            self.page.start_button.click()
        self.assertEqual(self.recorder.calls, [("pod_action", {"pod_id": "pod-exit-2", "action": "start"})])

    def test_terminate_requires_typed_name(self) -> None:
        self.page.select_pod("pod-run-1")
        with mock.patch("llmstarter.ui.widgets.typed_confirm", return_value=False):
            self.page.terminate_button.click()
        self.assertEqual(self.recorder.calls, [])
        with mock.patch("llmstarter.ui.widgets.typed_confirm", return_value=True) as typed:
            self.page.terminate_button.click()
        self.assertEqual(typed.call_args.args[3], "llm-qwen3-8b-ab12")
        self.assertEqual(self.recorder.calls,
                         [("terminate", {"pod_id": "pod-run-1", "hostname": "llm-qwen3-8b-ab12"})])

    def test_refill_keeps_selection_and_empty_state(self) -> None:
        self.page.select_pod("pod-other-3")
        self.page.fill(list(reversed([dict(p) for p in support.FIXTURE_PODS])))
        self.assertEqual(self.page.selected_pod()["id"], "pod-other-3")
        self.page.fill([])
        self.assertFalse(self.page.empty_label.isHidden())
        self.assertTrue(self.page.table.isHidden())


def QColorFormat():  # noqa: N802 - small helper for readable color comparison
    from PySide6.QtGui import QColor
    return QColor.NameFormat.HexArgb


class TailnetPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        support.app()

    def test_stale_devices_and_remove(self) -> None:
        from llmstarter.ui.tailnet import TailnetPage
        ctx = support.make_context()
        ctx._state = "running"
        page = TailnetPage(ctx)
        devices = [{"hostname": "llm-a", "connectedToControl": True},
                   {"hostname": "llm-b", "connectedToControl": False},
                   {"hostname": "llm-c", "connectedToControl": False}]
        page.fill(devices, [{"id": "x", "name": "llm-b", "state": "EXITED"}])
        self.assertEqual([d["hostname"] for d in page.stale_devices()], ["llm-c"])
        self.assertTrue(page.remove_button.isEnabled())
        calls: list = []

        def fake_call(method, params=None, *, on_ok=None, on_error=None, on_event=None):
            calls.append((method, params))
            if on_ok:
                on_ok({"status": 200})
            return 1
        ctx.call = fake_call
        ctx.refresh_pods = lambda: None
        with mock.patch("llmstarter.ui.widgets.confirm", return_value=True):
            page.remove_button.click()
        self.assertIn(("delete_device", {"hostname": "llm-c"}), calls)
        self.assertNotIn(("delete_device", {"hostname": "llm-b"}), calls)


class OrphanNoticeTests(unittest.TestCase):
    def test_orphan_notice_shows_and_hides(self) -> None:
        from llmstarter.ui.pods import PodsPage
        support.app()
        page = PodsPage(support.make_context())
        page.show_orphans([{"pod_id": "p1", "hostname": "llm-qwen-abcd", "state": "EXITED"}])
        self.assertFalse(page.orphan_notice.isHidden())
        self.assertIn("llm-qwen-abcd", page.orphan_notice.text_label.text())
        page.show_orphans([])
        self.assertTrue(page.orphan_notice.isHidden())


if __name__ == "__main__":
    unittest.main()
