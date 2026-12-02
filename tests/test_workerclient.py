"""WorkerClient end-to-end against tests/fake_worker.py (real QProcess, real JSON lines)."""
from __future__ import annotations

import unittest

import support

from llmstarter.ui.workerclient import WorkerClient


class WorkerClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        support.app()

    def start(self, *flags: str) -> tuple[WorkerClient, list]:
        client = WorkerClient(support.fake_worker_command(*flags))
        hello: list = []
        client.started.connect(hello.append)
        client.start()
        self.addCleanup(client.stop)
        return client, hello

    def test_hello_and_round_trip(self) -> None:
        client, hello = self.start()
        self.assertTrue(support.wait_until(lambda: bool(hello)))
        self.assertEqual(hello[0]["image"], "fake/image:1")
        self.assertTrue(client.ready)
        got: list = []
        client.call("echo", {"a": 1, "b": "x"}, on_ok=got.append, on_error=self.fail)
        self.assertTrue(support.wait_until(lambda: bool(got)))
        self.assertEqual(got[0], {"a": 1, "b": "x"})

    def test_out_of_order_replies_reach_the_right_callbacks(self) -> None:
        client, hello = self.start()
        support.wait_until(lambda: bool(hello))
        order: list = []
        client.call("sleep", {"seconds": 0.4}, on_ok=lambda r: order.append(("slow", r)), on_error=self.fail)
        client.call("echo", {"n": 2}, on_ok=lambda r: order.append(("fast", r)), on_error=self.fail)
        self.assertTrue(support.wait_until(lambda: len(order) == 2))
        self.assertEqual(order[0], ("fast", {"n": 2}))
        self.assertEqual(order[1], ("slow", {"slept": 0.4}))

    def test_deploy_events_then_result(self) -> None:
        client, hello = self.start()
        support.wait_until(lambda: bool(hello))
        events: list = []
        results: list = []
        client.call("deploy", {"model": "qwen3:8b"}, on_ok=results.append, on_error=self.fail,
                    on_event=events.append)
        self.assertTrue(support.wait_until(lambda: bool(results)))
        self.assertEqual([e["step"] for e in events], ["mint_key", "mint_key", "create_pod", "ready"])
        self.assertEqual(results[0]["url"], "http://[fd7a:115c:a1e0::9]:11434")

    def test_error_replies_carry_kind(self) -> None:
        client, hello = self.start()
        support.wait_until(lambda: bool(hello))
        errors: list = []
        client.call("deploy", {"fail": "unknown_outcome"}, on_ok=self.fail, on_error=errors.append)
        client.call("no_such_method", {}, on_ok=self.fail, on_error=errors.append)
        self.assertTrue(support.wait_until(lambda: len(errors) == 2))
        kinds = sorted(e["kind"] for e in errors)
        self.assertEqual(kinds, ["error", "unknown_outcome"])
        self.assertTrue(any("bad request" in e["message"] for e in errors))

    def test_call_without_process_errors_synchronously(self) -> None:
        client = WorkerClient(support.fake_worker_command())
        errors: list = []
        client.call("ping", on_error=errors.append)
        self.assertEqual(errors[0]["kind"], "worker")

    def test_worker_death_fails_pending_calls(self) -> None:
        client, hello = self.start()
        support.wait_until(lambda: bool(hello))
        failed: list = []
        client.failed.connect(failed.append)
        errors: list = []
        client.call("sleep", {"seconds": 5}, on_ok=self.fail, on_error=errors.append)
        client.call("die", {"exit_code": 5})
        self.assertTrue(support.wait_until(lambda: bool(errors) and bool(failed)))
        self.assertEqual(errors[0]["kind"], "worker")
        self.assertIn("5", failed[-1])

    def test_crash_on_start_emits_failed(self) -> None:
        client, _hello = self.start("--crash-on-start")
        failed: list = []
        client.failed.connect(failed.append)
        self.assertTrue(support.wait_until(lambda: bool(failed)))
        self.assertFalse(client.ready)


if __name__ == "__main__":
    unittest.main()
