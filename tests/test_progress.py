"""DeployProgressView driven by scripted deploy events and error replies."""
from __future__ import annotations

import unittest

import support

from llmstarter.ui.progress import STEPS, TAILSCALE_ONLY, DeployProgressView


class ProgressTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        support.app()

    def setUp(self) -> None:
        self.view = DeployProgressView()
        self.view.resize(1100, 900)
        self.view.show()
        self.view.start(model="qwen3:8b", tailscale=True, gpu_ids=["NVIDIA RTX A5000"])

    def tearDown(self) -> None:
        self.view.close()
        self.view.deleteLater()

    def test_scripted_sequence_reaches_ready(self) -> None:
        for event in support.READY_EVENTS:
            self.view.handle_event(dict(event))
        self.view.handle_result(dict(support.READY_RESULT))
        self.assertEqual(self.view.state, "ready")
        self.assertEqual({self.view.step_state(s) for s in STEPS}, {"done"})
        self.assertFalse(self.view.result_panel.isHidden())
        self.assertEqual(self.view.url_field.text(), support.READY_RESULT["url"])
        self.assertTrue(self.view.cancel_button.isHidden())
        self.assertIn("RTX A5000", self.view.rows["create_pod"].message_label.text())
        self.assertIn("100.64.0.5", self.view.rows["wait_tailnet"].message_label.text())
        got: list = []
        self.view.chat_requested.connect(got.append)
        self.view.chat_button.click()
        self.assertEqual(got[0]["url"], support.READY_RESULT["url"])

    def test_running_step_and_cancel(self) -> None:
        for event in support.READY_EVENTS[:3]:
            self.view.handle_event(dict(event))
        self.assertEqual(self.view.step_state("mint_key"), "done")
        self.assertEqual(self.view.step_state("create_pod"), "running")
        asked: list = []
        self.view.cancel_requested.connect(lambda: asked.append(True))
        self.view.cancel_button.click()
        self.assertEqual(asked, [True])
        self.view.set_cancelling()
        self.assertFalse(self.view.cancel_button.isEnabled())
        self.view.handle_event({"step": "ready", "status": "cancelled", "message": "cancelled",
                                "cleanup": {"terminate": 200, "device": "none"}})
        self.assertEqual(self.view.state, "cancelled")
        self.assertEqual(self.view.step_state("create_pod"), "cancelled")
        self.assertIn("Pod terminated", self.view.error_notice.text_label.text())

    def test_progress_event_updates_running_step_only(self) -> None:
        self.view.handle_event({"step": "wait_pod", "status": "start", "message": "Waiting for the pod…"})
        self.view.handle_event({"step": "wait_pod", "status": "progress", "message": "Still starting (120s)…"})
        self.assertIn("120s", self.view.rows["wait_pod"].message_label.text())
        self.assertEqual(self.view.step_state("wait_pod"), "running")
        self.view.handle_event({"step": "pull_model", "status": "progress", "message": "ignored"})
        self.assertNotIn("ignored", self.view.rows["pull_model"].message_label.text())

    def test_warn_event_shows_amber_line(self) -> None:
        self.view.handle_event({"step": "mint_key", "status": "start", "message": "Minting"})
        self.view.handle_event({"step": "mint_key", "status": "warn",
                                "message": "tag:llm-starter is not owned; using an ephemeral key"})
        row = self.view.rows["mint_key"]
        self.assertFalse(row.warn_label.isHidden())
        self.assertIn("ephemeral key", row.warn_label.text())
        self.assertEqual(self.view.step_state("mint_key"), "running")

    def test_unknown_outcome_has_no_retry(self) -> None:
        for event in support.READY_EVENTS[:3]:
            self.view.handle_event(dict(event))
        self.view.handle_error({"kind": "unknown_outcome", "message": "create outcome UNKNOWN"})
        self.assertEqual(self.view.state, "unknown_outcome")
        for button in (self.view.retry_button, self.view.restart_button, self.view.choose_gpus_button,
                       self.view.credentials_button):
            self.assertTrue(button.isHidden(), button.text())
        self.assertFalse(self.view.pods_button.isHidden())
        self.assertIn("My Pods", self.view.error_notice.text_label.text())
        self.assertEqual(self.view.step_state("create_pod"), "failed")

    def test_capacity_offers_other_gpus(self) -> None:
        self.view.handle_error({"kind": "capacity", "message": "no GPU"})
        self.assertFalse(self.view.choose_gpus_button.isHidden())
        self.assertTrue(self.view.retry_button.isHidden())

    def test_failed_cleanup_sends_user_to_my_pods(self) -> None:
        self.view.handle_error({"kind": "error", "message": "boom",
                                "cleanup": {"terminate": "FAILED: 500 — terminate pod x by hand"}})
        self.assertTrue(self.view.retry_button.isHidden())
        self.assertFalse(self.view.pods_button.isHidden())
        self.assertIn("may still be billing", self.view.error_notice.text_label.text())

    def test_plain_error_allows_retry(self) -> None:
        self.view.handle_error({"kind": "error", "message": "pod did not start", "cleanup": {"terminate": 200}})
        self.assertFalse(self.view.retry_button.isHidden())
        self.assertTrue(self.view.pods_button.isHidden())

    def test_proxy_mode_skips_tailscale_steps(self) -> None:
        self.view.start(model="qwen2.5:0.5b", tailscale=False)
        for step in TAILSCALE_ONLY:
            self.assertEqual(self.view.step_state(step), "skipped")
            self.assertTrue(self.view.rows[step].isHidden())

    def test_malformed_events_are_ignored(self) -> None:
        for bad in (None, "x", {"step": "nope"}, {"status": "start"}, {"step": "create_pod", "status": "weird"}):
            self.view.handle_event(bad)
        self.assertEqual(self.view.state, "running")


if __name__ == "__main__":
    unittest.main()
