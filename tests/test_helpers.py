"""Pure helpers (format), auto-stop policy, and AppContext against the fake worker."""
from __future__ import annotations

import time
import unittest
from datetime import datetime, timezone

import support

from llmstarter.ui import format as fmt


class FormatTest(unittest.TestCase):
    def test_money_and_duration(self) -> None:
        self.assertEqual(fmt.money(0.27), "$0.27/hr")
        self.assertEqual(fmt.money(1.5), "$1.50/hr")
        self.assertEqual(fmt.money(None), "—")
        self.assertEqual(fmt.money(True), "—")
        self.assertEqual(fmt.duration(45), "45s")
        self.assertEqual(fmt.duration(420), "7m")
        self.assertEqual(fmt.duration(7500), "2h 05m")
        self.assertEqual(fmt.duration(273600), "3d 4h")
        self.assertEqual(fmt.duration(-1), "—")

    def test_pod_fields(self) -> None:
        pod = dict(support.POD_OTHER_RUNNING)
        self.assertEqual(fmt.pod_gpu(pod), "2× A40")
        self.assertEqual(fmt.pod_cost(pod), 0.88)
        self.assertEqual(fmt.pod_uptime_seconds(pod), 200000)
        self.assertIsNone(fmt.pod_uptime_seconds(support.POD_STARTER_EXITED))
        started = {"state": "RUNNING", "runtime": None, "startedAt": "2026-12-01T10:00:00Z"}
        self.assertEqual(fmt.pod_uptime_seconds(started, datetime(2026, 12, 1, 11, tzinfo=timezone.utc)), 3600)
        self.assertAlmostEqual(fmt.spend_per_hr(support.FIXTURE_PODS), 0.27 + 0.88)

    def test_scrub_keeps_names_and_removes_secrets(self) -> None:
        self.assertEqual(fmt.scrub("ghcr.io/kcherry497/runpod-llm-starter-ollama:0.1.0"),
                         "ghcr.io/kcherry497/runpod-llm-starter-ollama:0.1.0")
        self.assertNotIn("tskey", fmt.scrub("key tskey-auth-abc123-XYZ done"))
        self.assertNotIn("rpa_", fmt.scrub("rpa_ABCDEF0123456789"))
        self.assertEqual(fmt.scrub("x " + "A1" * 25), "x [redacted]")

    def test_cleanup_and_tags(self) -> None:
        self.assertEqual(fmt.format_cleanup({"terminate": 200, "device": "none"}),
                         "Pod terminated (HTTP 200). No tailnet device to remove.")
        self.assertTrue(fmt.cleanup_failed({"terminate": "FAILED: x"}))
        self.assertFalse(fmt.cleanup_failed({"terminate": 200}))
        self.assertTrue(fmt.valid_ts_tag("tag:llm-starter"))
        self.assertFalse(fmt.valid_ts_tag("llm-starter"))


class AutoStopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        support.app()

    def pods(self) -> list:
        return [{"id": "a", "name": "llm-a", "starter": True, "state": "RUNNING", "runtime": {"uptime": 5 * 3600}},
                {"id": "b", "name": "llm-b", "starter": True, "state": "RUNNING", "runtime": {"uptime": 3600}},
                {"id": "c", "name": "other", "starter": False, "state": "RUNNING", "runtime": {"uptime": 9 * 3600}},
                {"id": "d", "name": "llm-d", "starter": True, "state": "EXITED", "runtime": None}]

    def test_policy(self) -> None:
        from llmstarter.ui.autostop import limit_hours, pods_to_stop
        self.assertEqual([p["id"] for p in pods_to_stop(self.pods(), 4)], ["a"])
        self.assertEqual(pods_to_stop(self.pods(), 0), [])
        settings = support.temp_settings()
        self.assertEqual(limit_hours(settings), 4.0)
        settings.setValue("autostop/hours", "bogus")
        self.assertEqual(limit_hours(settings), 4.0)
        settings.setValue("autostop/hours", 0)
        self.assertEqual(limit_hours(settings), 0.0)

    def test_evaluate_stops_once(self) -> None:
        from llmstarter.ui.autostop import AutoStop
        ctx = support.make_context()
        calls: list = []
        pending: list = []
        ctx.call = lambda method, params=None, **kw: calls.append((method, params)) or pending.append(kw) or 1
        ctx.refresh_pods = lambda: None
        notes: list = []
        ctx.notify.connect(lambda kind, text: notes.append((kind, text)))
        stopper = AutoStop(ctx)
        self.assertEqual(stopper.evaluate(self.pods()), ["a"])
        self.assertEqual(stopper.evaluate(self.pods()), [])          # still in flight: no duplicate
        self.assertEqual(calls, [("pod_action", {"pod_id": "a", "action": "stop"})])
        pending[0]["on_ok"]({"state": "EXITED"})
        self.assertEqual(notes[0][0], "warning")
        self.assertIn("llm-a", notes[0][1])


class ContextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        support.app()

    def test_worker_lifecycle_against_fake_worker(self) -> None:
        ctx = support.make_context(lambda backend: support.fake_worker_command())
        states: list = []
        pods: list = []
        ctx.worker_state_changed.connect(states.append)
        ctx.pods_updated.connect(pods.append)
        self.assertTrue(ctx.start_worker("env"))
        self.assertTrue(support.wait_until(lambda: ctx.is_running() and bool(pods)))
        self.assertEqual(states[:2], ["starting", "running"])
        self.assertAlmostEqual(ctx.spend_per_hr(), 0.27)

        events: list = []
        results: list = []
        deploy_id = ctx.deploy({"model": "qwen3:8b"}, on_ok=results.append, on_error=self.fail,
                               on_event=events.append)
        self.assertIn(deploy_id, ctx.active_deploys)
        self.assertFalse(ctx.start_worker())                           # refused while a deploy runs
        self.assertTrue(support.wait_until(lambda: bool(results)))
        self.assertEqual(ctx.active_deploys, set())
        self.assertEqual(set(ctx.last_deploy()), {"url", "model", "pod_id", "hostname", "price_per_hr"})

        began = time.monotonic()
        ctx.start_worker()                                             # restart must not block
        self.assertLess(time.monotonic() - began, 0.5)
        self.assertTrue(support.wait_until(ctx.is_running))
        ctx.shutdown_worker()
        self.assertEqual(ctx.worker_state, "stopped")

    def test_call_without_worker_and_backend(self) -> None:
        ctx = support.make_context()
        errors: list = []
        self.assertEqual(ctx.call("ping", on_error=errors.append), -1)
        self.assertEqual(errors[0]["kind"], "worker")
        with self.assertRaises(ValueError):
            ctx.set_backend("bogus")
        ctx.set_backend("env")
        self.assertEqual(ctx.backend, "env")


if __name__ == "__main__":
    unittest.main()
