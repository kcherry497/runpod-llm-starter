"""Chat: request shape, tokens/sec, and streaming against a local fake Ollama (127.0.0.1 only)."""
from __future__ import annotations

import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import support

from llmstarter import __version__


class FakeOllama(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *args) -> None:  # silence the test output
        return

    def do_GET(self) -> None:  # noqa: N802
        body = json.dumps({"models": [{"name": "qwen3:8b"}, {"name": "llama3.2:3b"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeOllama.seen.append((data, self.headers.get("User-Agent")))
        if data["model"] == "missing:1b":
            body = json.dumps({"error": "model 'missing:1b' not found"}).encode()
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        for chunk in ("Hello", ", ", "world"):
            self.wfile.write((json.dumps({"message": {"role": "assistant", "content": chunk}, "done": False})
                              + "\n").encode())
            self.wfile.flush()
            time.sleep(0.02)
        self.wfile.write((json.dumps({"done": True, "eval_count": 42, "eval_duration": 500_000_000,
                                      "model": data["model"]}) + "\n").encode())


class ChatTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        support.app()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def test_build_request(self) -> None:
        from llmstarter.ui.chat import build_request
        request = build_request("http://[fd7a::1]:11434/", "qwen3:8b", [{"role": "user", "content": "hi"}])
        self.assertEqual(request.full_url, "http://[fd7a::1]:11434/api/chat")
        self.assertEqual(request.get_header("User-agent"), f"llmstarter/{__version__}")
        body = json.loads(request.data)
        self.assertIs(body["stream"], True)
        self.assertIs(body["think"], False)
        self.assertNotIn("think", json.loads(build_request(self.url, "llama3.2:3b", []).data))
        with self.assertRaises(ValueError):
            build_request("ftp://x", "qwen3:8b", [])

    def test_tokens_per_second(self) -> None:
        from llmstarter.ui.chat import tokens_per_second
        self.assertEqual(tokens_per_second({"eval_count": 42, "eval_duration": 500_000_000}), 84.0)
        self.assertIsNone(tokens_per_second({"eval_count": 0, "eval_duration": 1}))
        self.assertIsNone(tokens_per_second({"eval_count": True, "eval_duration": 1}))

    def test_stream_and_error_paths(self) -> None:
        from llmstarter.ui.chat import ChatPage
        ctx = support.make_context()
        page = ChatPage(ctx)
        page.resize(1200, 800)
        page.show()
        self.addCleanup(page.close)
        page.set_endpoint(self.url, "qwen3:8b")
        page.send("hi")
        self.assertTrue(page.is_streaming())
        self.assertTrue(support.wait_until(lambda: not page.is_streaming(), 10000))
        self.assertEqual([m["role"] for m in page.messages], ["user", "assistant"])
        self.assertEqual(page.messages[1]["content"], "Hello, world")
        self.assertIn("84.0 tok/s", page.stats_label.text())
        data, agent = FakeOllama.seen[-1]
        self.assertIs(data["think"], False)
        self.assertTrue(agent.startswith("llmstarter/"))
        self.assertEqual(ctx.settings.value("chat/url"), self.url)

        page.model_combo.setCurrentText("missing:1b")
        page.send("again")
        self.assertTrue(support.wait_until(lambda: not page.is_streaming(), 10000))
        self.assertEqual(len(page.messages), 2)          # the failed user turn is removed for a clean retry
        errors = [b for b in page._bubbles() if b.role == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("not found", errors[0].text.text())


if __name__ == "__main__":
    unittest.main()
