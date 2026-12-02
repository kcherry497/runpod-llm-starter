"""DeployPage wizard: model choice, plan → GPU order, policy warning, proxy, money confirmation."""
from __future__ import annotations

import unittest
from unittest import mock

import support

from PySide6.QtCore import Qt


class DeployPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        support.app()

    def setUp(self) -> None:
        from llmstarter.ui.deploy_page import DeployPage
        self.ctx = support.make_context()
        self.page = DeployPage(self.ctx)
        self.page.resize(1200, 800)
        self.page.show()

    def tearDown(self) -> None:
        self.page.close()

    def check(self, row: int, on: bool = True) -> None:
        self.page.gpu_table.item(row, 0).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def test_model_selection_and_custom_tag(self) -> None:
        self.assertFalse(self.page.next_button.isEnabled())
        self.page.select_model("qwen3:8b")
        self.assertTrue(self.page.next_button.isEnabled())
        self.page.custom_tag.setText("Not A Tag!")
        self.assertFalse(self.page.next_button.isEnabled())
        self.assertEqual(self.page.custom_tag.property("invalid"), "true")
        self.page.custom_tag.setText("phi4:14b")
        self.assertTrue(self.page.next_button.isEnabled())
        self.assertEqual(self.page.selected_model()["tag"], "phi4:14b")

    def test_no_worker_shows_credentials_action(self) -> None:
        self.page.select_model("qwen3:8b")
        self.page.go_to(1)
        self.assertFalse(self.page._gpu_error.isHidden())
        self.assertFalse(self.page._gpu_creds_button.isHidden())

    def test_plan_reorder_and_max_four(self) -> None:
        self.page.select_model("qwen3:8b")
        self.page.go_to(1)
        self.page.apply_plan(support.fixture_plan())
        self.assertEqual(self.page.selected_gpu_ids(), ["NVIDIA RTX A5000"])
        self.assertEqual(self.page.volume_spin.value(), support.fixture_plan()["volume_gb"])
        self.check(2)
        self.page.gpu_table.selectRow(2)
        self.page._move_selected(-1)
        self.assertEqual(self.page.selected_gpu_ids(), ["NVIDIA RTX A5000", "NVIDIA A40"])
        extra = [{"id": f"GPU-{i}", "displayName": f"GPU {i}", "memoryInGb": 48, "price": 0.5 + i,
                  "stockStatus": "High"} for i in range(3)]
        self.page._merge_gpus(self.page._plan_token, extra)
        for row in range(self.page.gpu_table.rowCount()):
            self.check(row)
        self.assertEqual(len(self.page.selected_gpu_ids()), 4)

    def test_policy_warning_and_proxy(self) -> None:
        self.page.select_model("qwen3:8b")
        self.page.go_to(2)
        self.page.apply_policy({"default_allow": True})
        self.assertFalse(self.page.policy_notice.isHidden())
        self.assertEqual(self.page.policy_notice.property("notice"), "warning")
        self.assertIn("tagOwners tag:llm-starter → autogroup:admin", self.page._policy_snippet.text())
        self.page.proxy_radio.setChecked(True)
        self.assertFalse(self.page._proxy_warning.isHidden())
        params = self.page.deploy_params()
        self.assertFalse(params["tailscale"])
        self.assertIsNone(params["tag"])

    def test_deploy_requires_confirmation(self) -> None:
        self.page.select_model("qwen3:8b")
        self.page.go_to(1)
        self.page.apply_plan(support.fixture_plan())
        self.page.go_to(3)
        calls: list = []
        self.ctx.deploy = lambda params, **kw: calls.append(params) or 7
        with mock.patch("llmstarter.ui.widgets.confirm", return_value=False) as confirm:
            self.page.deploy_button.click()
        self.assertIn("$0.27/hr", confirm.call_args.args[2])
        self.assertEqual(calls, [])
        self.assertEqual(self.page.steps.currentIndex(), 3)
        with mock.patch("llmstarter.ui.widgets.confirm", return_value=True):
            self.page.deploy_button.click()
        self.assertEqual(calls, [{"model": "qwen3:8b", "gpu_ids": ["NVIDIA RTX A5000"], "volume_gb": 20,
                                  "container_disk_gb": 20, "tailscale": True, "tag": "tag:llm-starter"}])
        self.assertEqual(self.page.steps.currentIndex(), 4)
        self.assertEqual(self.page.progress.state, "running")
        self.assertEqual(self.page.progress.deploy_id, 7)


if __name__ == "__main__":
    unittest.main()
