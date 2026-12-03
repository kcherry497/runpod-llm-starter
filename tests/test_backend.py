from __future__ import annotations

import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runpodkit import RunPodError  # noqa: E402
from tailscalekit import TailscaleError  # noqa: E402

os.environ["LLMSTARTER_JOURNAL"] = os.path.join(tempfile.mkdtemp(prefix="llmstarter-test-"), "deploys.jsonl")

from llmstarter import catalog, creds  # noqa: E402
from llmstarter.journal import Journal  # noqa: E402
from llmstarter.deploy import Deployer, DeployError, Cancelled, hostname_for, pick_gpus  # noqa: E402
from llmstarter.worker import Worker  # noqa: E402

KEY = "tskey-auth-kFAKE-SECRETSECRETSECRET"


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeRP:
    def __init__(self, create_result=None, create_error=None, wait_error=None):
        self.create_result = create_result or {"id": "pod123", "gpu": {"id": "NVIDIA RTX A5000"}, "cost": 0.27}
        self.create_error, self.wait_error = create_error, wait_error
        self.created_body = None
        self.created_gpus = None
        self.terminated = []

    def create(self, body, gpu_ids=None):
        self.created_body = json.loads(json.dumps(body))
        self.created_gpus = gpu_ids
        if self.create_error:
            raise self.create_error
        return self.create_result

    def get_pod(self, pod_id):
        self.polls = getattr(self, "polls", 0) + 1
        if self.wait_error == "never":
            return {"id": pod_id, "status": "RUNNING", "runtime": None}       # still starting
        if self.wait_error == "exited":
            return {"id": pod_id, "status": "EXITED"}
        if self.polls < 3:
            return {"id": pod_id, "status": "RUNNING", "runtime": None}
        return {"id": pod_id, "status": "RUNNING", "runtime": {"ports": []}}

    def terminate(self, pod_id):
        self.terminated.append(pod_id)
        return 204


class FakeTS:
    def __init__(self, tag_error=None, wait_error=None):
        self.tag_error, self.wait_error = tag_error, wait_error
        self.minted = []
        self.revoked = []
        self.deleted = []
        self.devices = {}

    def create_auth_key(self, **kw):
        if kw.get("tags") and self.tag_error:
            raise self.tag_error
        self.minted.append(kw)
        return {"id": f"k{len(self.minted)}", "key": KEY}

    def revoke_key(self, kid):
        self.revoked.append(kid)
        return 200

    def find_device(self, hostname, created_after=None, tag=None):
        if hostname not in self.devices and not self.wait_error and hostname.startswith("llm-"):
            self.devices[hostname] = {"id": "dev1", "hostname": hostname, "connectedToControl": True,
                                      "addresses": ["100.64.0.9", "fd7a:115c:a1e0::9"]}
        return self.devices.get(hostname)

    def delete_device(self, device_id):
        self.deleted.append(device_id)
        return 200


def make(rp=None, ts=None, tags_ready_after=0, cancel_after=None, fetch=None):
    rp, ts = rp or FakeRP(), ts if ts is not None else FakeTS()
    events, clock, calls = [], FakeClock(), {"n": 0}

    def fetch_json(url, timeout=10):
        calls["n"] += 1
        if calls["n"] <= tags_ready_after:
            raise OSError("not yet")
        return {"models": [{"name": "qwen2.5:0.5b"}]}

    def cancelled():
        return cancel_after is not None and len(events) >= cancel_after

    warmed = []
    deployer = Deployer(rp, ts, lambda **e: events.append(e), image="example/image:1", sleep=clock.sleep,
                        post_json=lambda url, body, timeout=180: warmed.append((url, body)) or {"done": True},
                        monotonic=clock.monotonic, now=lambda: datetime(2026, 12, 1, tzinfo=timezone.utc),
                        fetch_json=fetch or fetch_json, cancelled=cancelled)
    deployer.warmed = warmed
    return deployer, rp, ts, events


class DeployTests(unittest.TestCase):
    def run_ok(self, deployer):
        return deployer.run("qwen2.5:0.5b", ["NVIDIA RTX A5000", "NVIDIA A40"], volume_gb=20)

    def test_happy_path_tagged(self):
        deployer, rp, ts, events = make(tags_ready_after=2)
        result = self.run_ok(deployer)
        self.assertEqual(result["url"], "http://[fd7a:115c:a1e0::9]:11434")
        self.assertTrue(result["tagged"])
        self.assertEqual(ts.minted[0]["tags"], ["tag:llm-starter"])
        self.assertFalse(ts.minted[0]["ephemeral"])
        self.assertEqual(ts.minted[0]["expiry_seconds"], 1800 + 600 + 300)   # covers the start + join waits
        self.assertEqual(ts.revoked, ["k1"])
        self.assertEqual(rp.terminated, [])
        body = rp.created_body
        self.assertEqual(body["env"]["TS_AUTHKEY"], KEY)
        self.assertEqual(body["env"]["OLLAMA_MODEL"], "qwen2.5:0.5b")
        self.assertEqual(body["env"]["OLLAMA_KEEP_ALIVE"], "30m")
        self.assertEqual(deployer.warmed[0][0], "http://[fd7a:115c:a1e0::9]:11434/api/generate")
        self.assertEqual(deployer.warmed[0][1]["options"], {"num_predict": 16})   # generation compiles too
        self.assertEqual(body["ports"], [])
        self.assertEqual(body["mounts"]["persistent"], {"size": 20, "path": "/workspace"})
        self.assertEqual(body["name"], result["hostname"])
        self.assertEqual(rp.created_gpus, ["NVIDIA RTX A5000", "NVIDIA A40"])
        steps = [(e["step"], e["status"]) for e in events]
        for step in ("mint_key", "create_pod", "wait_pod", "wait_tailnet", "revoke_key", "pull_model", "ready"):
            self.assertIn((step, "done"), steps)

    def test_warmup_failure_is_only_a_warning(self):
        deployer, _, _, events = make()
        def boom(url, body, timeout=180):
            raise OSError("timed out")
        deployer.post_json = boom
        result = self.run_ok(deployer)
        self.assertTrue(result["url"])
        self.assertTrue(any(e["status"] == "warn" and "Warm-up" in e["message"] for e in events))

    def test_key_never_in_events(self):
        deployer, _, _, events = make()
        self.run_ok(deployer)
        self.assertNotIn(KEY, json.dumps(events))

    def test_untagged_fallback_when_tag_not_owned(self):
        ts = FakeTS(tag_error=TailscaleError("not permitted", status=400))
        deployer, _, ts, events = make(ts=ts)
        result = self.run_ok(deployer)
        self.assertFalse(result["tagged"])
        self.assertTrue(ts.minted[0]["ephemeral"])
        self.assertTrue(any(e["status"] == "warn" and e["step"] == "mint_key" for e in events))

    def test_other_tag_error_propagates_and_nothing_created(self):
        ts = FakeTS(tag_error=TailscaleError("server", status=500))
        deployer, rp, _, _ = make(ts=ts)
        with self.assertRaises(DeployError):
            self.run_ok(deployer)
        self.assertIsNone(rp.created_body)

    def test_unknown_outcome_never_terminates_or_retries(self):
        rp = FakeRP(create_error=RunPodError("POST /pods → HTTP 502 — create outcome UNKNOWN: …", status=502))
        deployer, rp, ts, _ = make(rp=rp)
        with self.assertRaises(DeployError) as caught:
            self.run_ok(deployer)
        self.assertEqual(caught.exception.kind, "unknown_outcome")
        self.assertEqual(rp.terminated, [])
        self.assertEqual(ts.revoked, ["k1"])

    def test_capacity_refusal(self):
        rp = FakeRP(create_error=RunPodError("no instances", status=400))
        deployer, rp, ts, _ = make(rp=rp)
        with self.assertRaises(DeployError) as caught:
            self.run_ok(deployer)
        self.assertEqual(caught.exception.kind, "capacity")
        self.assertEqual(ts.revoked, ["k1"])

    def test_tailnet_timeout_tears_down(self):
        ts = FakeTS(wait_error=True)
        deployer, rp, ts, _ = make(ts=ts)
        with self.assertRaises(DeployError) as caught:
            self.run_ok(deployer)
        self.assertEqual(rp.terminated, ["pod123"])
        self.assertEqual(ts.revoked, ["k1"])
        self.assertIn("cleanup", caught.exception.data)

    def test_pod_start_timeout_tears_down(self):
        rp = FakeRP(wait_error="never")
        deployer, rp, _, events = make(rp=rp)
        with self.assertRaises(DeployError):
            deployer.run("qwen2.5:0.5b", ["A"], volume_gb=20, pod_timeout=300)
        self.assertEqual(rp.terminated, ["pod123"])
        self.assertTrue(any(e["status"] == "progress" for e in events))

    def test_pod_exits_while_starting(self):
        deployer, rp, _, _ = make(rp=FakeRP(wait_error="exited"))
        with self.assertRaises(DeployError) as caught:
            self.run_ok(deployer)
        self.assertIn("EXITED", str(caught.exception))
        self.assertEqual(rp.terminated, ["pod123"])

    def test_cancel_during_pod_wait_is_prompt(self):
        rp = FakeRP(wait_error="never")
        deployer, rp, _, events = make(rp=rp)
        deployer.cancelled = lambda: getattr(rp, "polls", 0) >= 2      # user clicks Cancel after 2 polls
        with self.assertRaises(Cancelled):
            deployer.run("qwen2.5:0.5b", ["A"], volume_gb=20, pod_timeout=1800)
        self.assertLessEqual(rp.polls, 2)                               # no further poll after the cancel
        self.assertEqual(rp.terminated, ["pod123"])

    def test_model_timeout_tears_down_and_removes_device(self):
        def never(url, timeout=10):
            raise OSError("nope")
        deployer, rp, ts, _ = make(fetch=never)
        with self.assertRaises(DeployError):
            deployer.run("qwen2.5:0.5b", ["A"], volume_gb=20, model_timeout=60)
        self.assertEqual(rp.terminated, ["pod123"])
        self.assertEqual(ts.deleted, ["dev1"])

    def test_cancel_during_warmup_tears_down(self):
        deployer, rp, ts, events = make()
        state = {"cancel": False}
        deployer.cancelled = lambda: state["cancel"]
        def slow_warmup(url, body, timeout=180):
            state["cancel"] = True          # the user presses Cancel while the warm-up request blocks
            return {"done": True}
        deployer.post_json = slow_warmup
        with self.assertRaises(Cancelled):
            self.run_ok(deployer)
        self.assertEqual(rp.terminated, ["pod123"])
        self.assertEqual(ts.deleted, ["dev1"])
        self.assertNotIn(("ready", "done"), [(e["step"], e["status"]) for e in events])

    def test_failed_revoke_is_reported_not_claimed(self):
        deployer, rp, ts, events = make()
        def fail(kid):
            raise TailscaleError("HTTP 500", status=500)
        ts.revoke_key = fail
        result = self.run_ok(deployer)
        self.assertTrue(result["url"])
        steps = [(e["step"], e["status"]) for e in events]
        self.assertNotIn(("revoke_key", "done"), steps)
        self.assertTrue(any(e["step"] == "revoke_key" and e["status"] == "warn" for e in events))

    def test_revoke_retries_once(self):
        deployer, rp, ts, events = make()
        calls = []
        def flaky(kid):
            calls.append(kid)
            if len(calls) == 1:
                raise TailscaleError("HTTP 502", status=502)
            return 200
        ts.revoke_key = flaky
        self.run_ok(deployer)
        self.assertEqual(calls, ["k1", "k1"])
        self.assertIn(("revoke_key", "done"), [(e["step"], e["status"]) for e in events])

    def test_unexpected_error_after_create_still_terminates(self):
        def broken(url, timeout=10):
            raise RuntimeError("malformed response")
        deployer, rp, ts, events = make(fetch=broken)
        with self.assertRaises(DeployError) as caught:
            self.run_ok(deployer)
        self.assertEqual(rp.terminated, ["pod123"])
        self.assertIn("RuntimeError", str(caught.exception))
        self.assertIn("cleanup", caught.exception.data)

    def test_journal_write_failure_does_not_abandon_the_pod(self):
        deployer, rp, ts, events = make()
        class BrokenJournal:
            def creating(self, *a):
                raise OSError("disk full")
            def created(self, *a):
                raise OSError("disk full")
            def finished(self, *a, **k):
                raise OSError("disk full")
        deployer.journal = BrokenJournal()
        result = self.run_ok(deployer)
        self.assertTrue(result["url"])
        self.assertTrue(any("journal" in e["message"] for e in events if e["status"] == "warn"))

    def test_cancel_cleans_up(self):
        deployer, rp, ts, events = make(cancel_after=4)
        with self.assertRaises(Cancelled):
            self.run_ok(deployer)
        self.assertEqual(rp.terminated, ["pod123"])
        self.assertTrue(any(e["status"] == "cancelled" for e in events))

    def test_rejects_bad_model_and_empty_gpus(self):
        deployer, rp, _, _ = make()
        with self.assertRaises(DeployError):
            deployer.run("rm -rf /", ["A"], volume_gb=20)
        with self.assertRaises(DeployError) as caught:
            deployer.run("qwen2.5:0.5b", [], volume_gb=20)
        self.assertEqual(caught.exception.kind, "capacity")
        self.assertIsNone(rp.created_body)

    def test_public_proxy_mode(self):
        deployer, rp, _, _ = make(ts=None)
        deployer.ts = None
        result = deployer.run("qwen2.5:0.5b", ["A"], volume_gb=20, tailscale=False)
        self.assertEqual(result["url"], "https://pod123-11434.proxy.runpod.net")
        self.assertEqual(rp.created_body["env"]["LLMSTARTER_PUBLIC"], "1")
        self.assertEqual(rp.created_body["ports"], ["11434/http"])
        self.assertNotIn("TS_AUTHKEY", rp.created_body["env"])

    def test_tailscale_required_without_credential(self):
        deployer, _, _, _ = make()
        deployer.ts = None
        with self.assertRaises(DeployError):
            self.run_ok(deployer)

    def test_hostname_and_pick(self):
        self.assertRegex(hostname_for("qwen2.5:0.5b"), r"^llm-qwen2-5-0-5b-[a-z0-9]{4}$")
        gpus = [{"id": "a", "memoryInGb": 8, "price": 0.1, "stockStatus": "High"},
                {"id": "b", "memoryInGb": 24, "price": 0.2, "stockStatus": "None"},
                {"id": "c", "memoryInGb": 24, "price": 0.3, "stockStatus": "Low"},
                {"id": "d", "memoryInGb": 48, "price": 0.4, "stockStatus": None}]
        self.assertEqual([g["id"] for g in pick_gpus(gpus, 16)], ["c"])


class CatalogTests(unittest.TestCase):
    def test_catalog_entries_valid(self):
        for model in catalog.MODELS:
            self.assertTrue(catalog.valid_tag(model["tag"]), model["tag"])
            self.assertGreaterEqual(model["min_vram_gb"], model["size_gb"])

    def test_estimate_and_disk(self):
        self.assertEqual(catalog.estimate("qwen3:8b")["min_vram_gb"], 12)
        self.assertEqual(catalog.estimate("phi4:14b")["min_vram_gb"], 14)
        self.assertEqual(catalog.disk_plan({"size_gb": 0.4})["volume_gb"], 20)

    def test_valid_tag(self):
        for bad in ("", "a b", "x;rm", "Upper:tag", None, 3):
            self.assertFalse(catalog.valid_tag(bad), bad)
        for good in ("llama3.2", "qwen3:8b", "hf.co/org/model:Q4_K_M"):
            self.assertTrue(catalog.valid_tag(good), good)


FAKE_LIST = """Available credentials — use via `cred exec`, never printed:

  github       GitHub token for my repos
               -> injects $GITHUB_TOKEN | risk: medium
               note: Expires every 90 days. Example:
  cred exec github -- gh api user
a second note line
  runpod_rest  RunPod API key for REST v2
               -> injects $RUNPOD_API_KEY | risk: medium
  tailscale    Tailscale admin API key
               -> injects $TS_API_KEY | risk: high  [NOT YET STORED]

  usage:  cred exec <name> -- <command...>
  The value goes into the child's environment only.
"""


def fake_broker(directory: str, name: str = "fake-cred", body: str | None = None) -> str:
    """A broker stand-in: `list` prints FAKE_LIST; `exec` records names without any secrets."""
    path = Path(directory) / name
    if body is None:
        quoted = "'" + FAKE_LIST.replace("'", "'\"'\"'") + "'"       # builtins only: works with any PATH
        body = (f'if [ "$1" = list ]; then printf %s {quoted}; '
                'elif [ "$1" = exec ] && [ "$3" = -- ] && [ "$#" -ge 4 ]; then '
                'FAKE_CRED_CHAIN="${FAKE_CRED_CHAIN-}$2,"; export FAKE_CRED_CHAIN; shift 3; exec "$@"; '
                'else exit 2; fi')
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)
    return str(path)


def broker_list(entries: dict[str, dict]) -> str:
    """Render cmdList's padding in UTF-16 code units, including multi-line notes."""
    widths = {name: len(name.encode("utf-16-le", "surrogatepass")) // 2 for name in entries}
    width = max(widths.values())
    lines = ["Available credentials — use via `cred exec`, never printed:", ""]
    for name, info in entries.items():
        lines.append(f"  {name}{' ' * (width - widths[name])}  {info.get('describes', '')}")
        line = f"  {' ' * width}  -> injects ${info['env']}"
        if info.get("risk"):
            line += f" | risk: {info['risk']}"
        if not info.get("stored", True):
            line += "  [NOT YET STORED]"
        lines.append(line)
        if info.get("note"):
            lines.append(f"  {' ' * width}  note: {info['note']}")
    return "\n".join([*lines, "", "  usage:  cred exec <name> -- <command...>", ""])


class CredsTests(unittest.TestCase):
    def test_parse_broker_list_exact_layout(self):
        manifest = {
            "my key": {"env": "RUNPOD_API_KEY", "stored": True, "risk": "has [NOT YET STORED] inside"},
            "rp+prod": {"env": "RUNPOD_API_KEY-OLD", "stored": False},
            "café": {"env": "TS_API_KEY", "stored": True},
            "key🔑": {"env": "OTHER", "stored": True,
                      "note": "Example:\n  fake  header\n       -> injects $RUNPOD_API_KEY"},
            "rp:prod": {"env": "DOCKER_TOKEN", "stored": True},
        }
        expected = {name: {"env": info["env"], "stored": info["stored"]} for name, info in manifest.items()}
        self.assertEqual(creds.parse_broker_list(broker_list(manifest)), expected)
        self.assertIsNone(creds.match_entries({"old": expected["rp+prod"]})["runpod"])
        self.assertIsNone(creds.parse_broker_list("Available credentials\n  nonsense\n"))

    def test_configured_missing_never_falls_back(self):
        with tempfile.TemporaryDirectory() as d:
            fake_broker(d, "cred")
            missing = str(Path(d) / "missing")
            env = {"PATH": d, "CRED_CMD": "cred", "CRED_BROKER_DIR": d}
            with patch.dict(os.environ, env):
                self.assertIsNone(creds.broker_command(missing))
                self.assertEqual(creds.broker_candidates(missing), [])
                self.assertEqual(creds.broker_state(missing), {
                    "command": None, "error": None, "listed": {},
                    "entries": {n: {"entry": None, "stored": False} for n in creds.CREDENTIALS}})

    def test_manifest_entries_idempotent_and_preserving(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cfg" / "manifest.yaml"
            path.parent.mkdir()
            path.write_text("github:\n  describes: mine\n  pass_path: agent/github\n  env: GITHUB_TOKEN\n")
            self.assertEqual(creds.add_manifest_entries(path), ["runpod", "tailscale", "docker"])
            self.assertEqual(creds.add_manifest_entries(path), [])
            text = path.read_text()
            self.assertTrue(text.startswith("github:\n  describes: mine"))
            self.assertIn("runpod:\n  describes:", text)
            self.assertIn('env: "RUNPOD_API_KEY"', text)
            # ": " inside a value must be quoted or cred-broker's YAML parser rejects the whole manifest.
            self.assertIn('describes: "Docker Hub access token (optional: only', text)
            if shutil.which("bun"):
                parsed = subprocess.run(["bun", "-e", "console.log(JSON.stringify(Bun.YAML.parse("
                                         "require('fs').readFileSync(process.argv[1], 'utf8'))))", str(path)],
                                        capture_output=True, text=True, timeout=30)
                if parsed.returncode == 0:
                    data = json.loads(parsed.stdout)
                    self.assertEqual(data["docker"]["env"], "DOCKER_TOKEN")
                    self.assertIn("optional: only", data["docker"]["describes"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_parse_broker_list_handles_multiline_notes(self):
        entries = creds.parse_broker_list(FAKE_LIST)
        self.assertEqual(list(entries), ["github", "runpod_rest", "tailscale"])
        self.assertEqual(entries["runpod_rest"], {"env": "RUNPOD_API_KEY", "stored": True})
        self.assertEqual(entries["tailscale"], {"env": "TS_API_KEY", "stored": False})
        self.assertEqual(creds.parse_broker_list("No credentials in /x/manifest.yaml. Add an entry"), {})
        self.assertIsNone(creds.parse_broker_list("usage: something else"))
        self.assertIsNone(creds.parse_broker_list(""))

    def test_parse_broker_list_width_headers_and_first_name_win(self):
        text = broker_list({"key🔑": {"env": "FIRST", "stored": True}})
        duplicate = "  key🔑  duplicate\n         -> injects $SECOND  [NOT YET STORED]\n"
        text = text.replace("\n  usage:", "\n" + duplicate + "  usage:")
        text = text.replace("\n\n", "\n    -> injects $IGNORED\n\n", 1)
        self.assertEqual(creds.parse_broker_list(text), {"key🔑": {"env": "FIRST", "stored": True}})
        for header in ("  ab x", "   a  x", "  ", "  🔑  x", "  \ud800  x"):
            with self.subTest(header=repr(header)):
                self.assertIsNone(creds.parse_broker_list(
                    f"Available credentials\n{header}\n     -> injects $X\n"))

    def test_match_entries_by_variable(self):
        rp = {"env": "RUNPOD_API_KEY"}
        self.assertEqual(creds.match_entries({"runpod": {**rp, "stored": False}, "rp2": {**rp, "stored": True}})["runpod"],
                         "rp2")                                    # a stored entry beats an empty one
        self.assertEqual(creds.match_entries({"rp2": {**rp, "stored": True}, "runpod": {**rp, "stored": True}})["runpod"],
                         "runpod")                                 # then our own name
        self.assertEqual(creds.match_entries({"runpod": {"env": "OTHER", "stored": True}}),
                         {"runpod": None, "tailscale": None, "docker": None})

    def test_broker_state_and_chain_use_existing_entries(self):
        with tempfile.TemporaryDirectory() as d:
            broker = fake_broker(d)
            state = creds.broker_state(broker)
            self.assertEqual(state["command"], [broker])
            self.assertIsNone(state["error"])
            self.assertEqual(state["entries"], {"runpod": {"entry": "runpod_rest", "stored": True},
                                                "tailscale": {"entry": "tailscale", "stored": False},
                                                "docker": {"entry": None, "stored": False}})
            self.assertEqual(state["listed"], creds.parse_broker_list(FAKE_LIST))
            # Only stored credentials are injected, each from the entry that sets its variable.
            self.assertEqual(creds.broker_chain(state), [broker, "exec", "runpod_rest", "--"])
            self.assertEqual(creds.broker_chain({**state, "error": "failed"}), [])
            self.assertEqual(creds.broker_chain({**state, "command": None}), [])
            both = {n: {"entry": n + "_entry", "stored": True} for n in creds.CREDENTIALS}
            self.assertEqual(creds.broker_chain({**state, "entries": both}),
                             [broker, "exec", "runpod_entry", "--", broker, "exec", "tailscale_entry", "--"])
            self.assertTrue(creds.set_command_line("runpod", "runpod_rest", [broker]).endswith(
                f"{broker} set runpod_rest"))
            not_broker = fake_broker(d, "not-cred", "echo hello")
            self.assertIn("didn't answer like cred-broker", creds.broker_state(not_broker)["error"])
        self.assertEqual(creds.worker_command("keyring", python="/py"),
                         ["/py", "-m", "llmstarter.keyring_exec", "--", "/py", "-m", "llmstarter.worker"])
        self.assertEqual(creds.worker_command("env", python="/py"), ["/py", "-m", "llmstarter.worker"])
        with self.assertRaises(ValueError):
            creds.worker_command("bogus")

    def test_broker_command_search_order(self):
        with tempfile.TemporaryDirectory() as d:
            chosen, on_path, bun = fake_broker(d, "chosen"), fake_broker(d, "cred"), fake_broker(d, "bun", "exit 0")
            ts = Path(d) / "cb" / "src" / "cred.ts"
            ts.parent.mkdir(parents=True)
            ts.write_text("// cred-broker")
            env = {"PATH": d, "CRED_CMD": "", "CRED_BROKER_DIR": str(Path(d) / "cb")}
            with patch.dict(os.environ, env), patch.object(creds, "find_bun", return_value=bun):
                self.assertEqual(creds.broker_command(chosen), [chosen])            # chosen in the console
                self.assertEqual(creds.broker_command(), [on_path])                 # `cred` on PATH
                with patch.dict(os.environ, {"CRED_CMD": f"bun {ts}"}):
                    self.assertEqual(creds.broker_command(), [bun, str(ts)])  # $CRED_CMD
                os.remove(on_path)
                self.assertEqual(creds.broker_command(), [bun, str(ts)])     # default install
                self.assertIsNone(creds.broker_command(str(Path(d) / "gone.ts")))
                self.assertEqual(creds.command_for_path(str(ts)), [bun, str(ts)])
            plain = Path(d) / "plain"
            plain.write_text("x")
            self.assertIsNone(creds.command_for_path(str(plain)))                  # not executable
            with patch.object(creds, "find_bun", return_value=None):
                self.assertIsNone(creds.command_for_path(str(ts)))                 # .ts without bun
            with patch.dict(os.environ, {"PATH": d, "CRED_CMD": "", "CRED_BROKER_DIR": str(Path(d) / "none")}):
                self.assertFalse(creds.broker_installed())

    def test_broker_state_replaces_non_utf8_output(self):
        with tempfile.TemporaryDirectory() as d:
            output = FAKE_LIST.replace("GitHub token", r"\377 token")
            broker = fake_broker(d, body="printf '%b' " + shlex.quote(output))
            state = creds.broker_state(broker)
            self.assertIsNone(state["error"])
            self.assertEqual(state["listed"], creds.parse_broker_list(FAKE_LIST))

    def test_broker_state_errors_never_contain_output(self):
        with tempfile.TemporaryDirectory() as d:
            for body, expected in (
                    ("printf SECRET_MARKER; printf SECRET_MARKER >&2; exit 3", "`list` exited with code 3:"),
                    ("printf SECRET_MARKER; printf SECRET_MARKER >&2", "didn't answer like cred-broker")):
                with self.subTest(body=body):
                    broker = fake_broker(d, body=body)
                    state = creds.broker_state(broker)
                    self.assertIn(expected, state["error"])
                    self.assertNotIn("SECRET_MARKER", state["error"])
                    self.assertEqual(state["listed"], {})
                    self.assertEqual(state["entries"], {
                        n: {"entry": None, "stored": False} for n in creds.CREDENTIALS})
            for problem in (OSError("SECRET_MARKER"), subprocess.SubprocessError("SECRET_MARKER")):
                with self.subTest(problem=type(problem).__name__), \
                        patch.object(creds.subprocess, "run", side_effect=problem):
                    state = creds.broker_state(broker)
                    self.assertEqual(state["error"], f"Couldn't run cred-broker: {type(problem).__name__}")
                    self.assertEqual(state["listed"], {})

    def test_broker_state_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            broker = fake_broker(d, body='if [ "$1" = list ]; then exec sleep 5; fi; exit 2')
            state = creds.broker_state(broker, timeout=0.5)
            self.assertEqual(state["error"], "cred-broker didn't answer within 0.5 seconds.")
            self.assertEqual(state["listed"], {})

    def test_broker_candidates_fallback_dedup_and_first_error(self):
        with tempfile.TemporaryDirectory() as d:
            on_path = fake_broker(d, "cred", "printf SECRET_MARKER; exit 4")
            bun = fake_broker(d, "bun", 'exec /bin/sh "$@"')
            ts = Path(d) / "cb" / "src" / "cred.ts"
            ts.parent.mkdir(parents=True)
            fake_broker(str(ts.parent), ts.name)
            env = {"PATH": d, "CRED_CMD": on_path, "CRED_BROKER_DIR": str(ts.parent.parent)}
            with patch.dict(os.environ, env), patch.object(creds, "find_bun", return_value=bun):
                self.assertEqual(creds.broker_candidates(), [[on_path], [bun, str(ts)]])
                self.assertEqual(creds.broker_command(), [on_path])
                state = creds.broker_state()
                self.assertEqual(state["command"], [bun, str(ts)])
                self.assertIsNone(state["error"])
                self.assertEqual(state["listed"], creds.parse_broker_list(FAKE_LIST))
                # A configured candidate cannot be replaced even when it answers incorrectly.
                state = creds.broker_state(on_path)
                self.assertEqual(state["command"], [on_path])
                self.assertIn("code 4", state["error"])
                ts.write_text("exit 8\n")
                state = creds.broker_state()
                self.assertEqual(state["command"], [on_path])
                self.assertIn("code 4", state["error"])
                self.assertNotIn("SECRET_MARKER", state["error"])
                self.assertEqual(state["listed"], {})
            os.remove(on_path)
            with patch.dict(os.environ, {"PATH": d, "CRED_CMD": "", "CRED_BROKER_DIR": d}):
                state = creds.broker_state()
                self.assertIsNone(state["command"])
                self.assertIsNone(state["error"])
                self.assertEqual(state["listed"], {})

    def test_cred_cmd_expands_all_tildes_and_resolves_scripts(self):
        with tempfile.TemporaryDirectory() as d:
            chosen = fake_broker(d, "chosen")
            bun = fake_broker(d, "bun", "exit 0")
            ts = Path(d) / "cred.ts"
            ts.write_text("// fake entry point")
            env = {"HOME": d, "PATH": d, "CRED_CMD": "~/chosen '~/an argument'", "CRED_BROKER_DIR": d}
            with patch.dict(os.environ, env), patch.object(creds, "find_bun", return_value=bun):
                self.assertEqual(creds.broker_command(), [chosen, str(Path(d) / "an argument")])
                with patch.dict(os.environ, {"CRED_CMD": f"{ts} --flag"}):
                    self.assertEqual(creds.broker_command(), [bun, str(ts), "--flag"])
                with patch.dict(os.environ, {"CRED_CMD": "chosen --flag"}):
                    self.assertEqual(creds.broker_command(), ["chosen", "--flag"])
                for value in ("", " ", "'unterminated", "missing"):
                    with self.subTest(value=value), patch.dict(os.environ, {"CRED_CMD": value}):
                        self.assertIsNone(creds._cred_cmd())
                with patch.dict(os.environ, {"CRED_CMD": "bun ~/cred.ts"}), \
                        patch.object(creds, "find_bun", return_value=None):
                    self.assertIsNone(creds._cred_cmd())

    def test_worker_command_does_not_run_broker(self):
        with tempfile.TemporaryDirectory() as d:
            broker = fake_broker(d, body='if [ "$1" = list ]; then exec sleep 5; fi; exit 2')
            with patch.object(creds, "broker_state", side_effect=AssertionError("GUI ran broker")):
                started = time.monotonic()
                self.assertEqual(creds.worker_command("cred-broker", python="/py", broker_path=broker),
                                 ["/py", "-m", "llmstarter.broker_exec", "--broker", broker,
                                  "--", "/py", "-m", "llmstarter.worker"])
                self.assertLess(time.monotonic() - started, 0.5)
                self.assertEqual(creds.worker_command("cred-broker", python="/py"),
                                 ["/py", "-m", "llmstarter.broker_exec", "--", "/py", "-m", "llmstarter.worker"])
                self.assertEqual(creds.worker_command("cred-broker")[0], sys.executable)

    def test_set_command_line_preserves_resolved_argv(self):
        command = ["fake bun", "a path/cred.ts", "--flag"]
        with patch.object(creds, "broker_cmd", side_effect=AssertionError("resolved again")):
            line = creds.set_command_line("runpod", "my key", command)
            self.assertTrue(line.endswith("'fake bun' 'a path/cred.ts' --flag set 'my key'"))
            self.assertTrue(creds.set_command_line("runpod", command=command).endswith("--flag set runpod"))

    def test_manifest_entries_only_named(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "manifest.yaml"
            self.assertEqual(creds.add_manifest_entries(path, names=["docker"]), ["docker"])
            self.assertNotIn("runpod:", path.read_text())

    def test_terminal_and_set_line(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {
                "PATH": d, "CRED_CMD": "", "CRED_BROKER_DIR": d}):
            line = creds.set_command_line("runpod")
        self.assertIn("cred.ts set runpod", line)
        self.assertIn("never leaves this machine", line)
        with patch("shutil.which", lambda p: "/usr/bin/xterm" if p == "xterm" else None), \
                patch("platform.system", lambda: "Linux"):
            self.assertEqual(creds.terminal_command("echo hi")[:3], ["xterm", "-e", "bash"])
        with patch("platform.system", lambda: "Darwin"):
            self.assertEqual(creds.terminal_command('say "x"')[0], "osascript")
        with patch("shutil.which", lambda p: None), patch("platform.system", lambda: "Linux"):
            self.assertIsNone(creds.terminal_command("x"))


class BrokerExecTests(unittest.TestCase):
    def run_launcher(self, args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess:
        command = [sys.executable, "-m", "llmstarter.broker_exec", *args, "--", sys.executable, "-c",
                   "import os; print(os.environ.get('FAKE_CRED_CHAIN', ''))"]
        return subprocess.run(command, cwd=Path(__file__).resolve().parents[1],
                              env={**os.environ, **env, "FAKE_CRED_CHAIN": ""},
                              capture_output=True, text=True, timeout=30)

    def test_launcher_injects_only_stored_entries(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            broker = fake_broker(d)
            done = self.run_launcher(["--broker", broker], {})
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(done.stdout, "runpod_rest,\n")
            self.assertEqual(done.stderr, "")

    def test_launcher_reports_errors_and_still_runs_worker(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            broker = fake_broker(d, body="printf SECRET_MARKER; printf SECRET_MARKER >&2; exit 3")
            missing = str(Path(d) / "missing")
            for args, expected in ((["--broker", broker], "code 3"),
                                   (["--broker", missing], "chosen in the console"),
                                   ([], "cred-broker wasn't found.")):
                with self.subTest(args=args):
                    done = self.run_launcher(args, {"PATH": d, "CRED_CMD": "", "CRED_BROKER_DIR": d})
                    self.assertEqual(done.returncode, 0, done.stderr)
                    self.assertEqual(done.stdout, "\n")
                    self.assertEqual(len(done.stderr.splitlines()), 1)
                    self.assertTrue(done.stderr.startswith("llmstarter: "))
                    self.assertIn(expected, done.stderr)
                    self.assertTrue(done.stderr.endswith(" Starting the worker without cred-broker credentials.\n"))
                    self.assertNotIn("SECRET_MARKER", done.stderr)

    def test_launcher_uses_discovery_without_broker_option(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            fake_broker(d, "cred")
            done = self.run_launcher([], {"PATH": d, "CRED_CMD": "", "CRED_BROKER_DIR": d})
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(done.stdout, "runpod_rest,\n")
            self.assertEqual(done.stderr, "")

    def test_launcher_bad_usage(self) -> None:
        from llmstarter import broker_exec
        for args in ([], ["--"], ["--bogus", "--", "x"], ["--broker"], ["--broker", "x", "--"],
                     ["--broker", "", "--", "x"], ["--broker", "--", "--", "x"], ["x", "--", "y"]):
            with self.subTest(args=args), patch("sys.stderr", new_callable=io.StringIO) as err, \
                    patch("sys.stdout", new_callable=io.StringIO) as out, \
                    patch.object(creds, "broker_state", side_effect=AssertionError("usage ran broker")):
                self.assertEqual(broker_exec.main(args), 2)
                self.assertTrue(err.getvalue().startswith("usage: "))
                self.assertEqual(len(err.getvalue().splitlines()), 1)
                self.assertEqual(out.getvalue(), "")

    def test_launcher_exec_error_and_timeout_argument(self) -> None:
        from llmstarter import broker_exec
        state = {"command": ["fake-cred"], "error": None, "listed": {},
                 "entries": {n: {"entry": None, "stored": False} for n in creds.CREDENTIALS}}
        with patch.object(creds, "broker_state", return_value=state) as broker, \
                patch.object(broker_exec.os, "execvp", side_effect=FileNotFoundError("SECRET_MARKER")) as execute, \
                patch("sys.stderr", new_callable=io.StringIO) as err, \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(broker_exec.main(["--broker", "chosen", "--", "missing-worker", "arg"]), 127)
            broker.assert_called_once_with("chosen", timeout=10)
            execute.assert_called_once_with("missing-worker", ["missing-worker", "arg"])
            self.assertEqual(err.getvalue(), "llmstarter: couldn't start missing-worker: FileNotFoundError\n")
            self.assertEqual(out.getvalue(), "")


class WorkerTests(unittest.TestCase):
    def make_worker(self, rp=None, ts=None):
        out = []
        worker = Worker(out.append, rp_factory=lambda: rp or FakeRP(), ts_factory=lambda: ts or FakeTS())
        return worker, out

    def test_bad_requests(self):
        worker, _ = self.make_worker()
        self.assertFalse(worker.handle({"id": 1, "method": "nope"})["ok"])
        self.assertFalse(worker.handle({"id": "x", "method": "ping"})["ok"])

    def test_models_and_ping(self):
        worker, _ = self.make_worker()
        self.assertEqual(len(worker.handle({"id": 1, "method": "models"})["result"]), len(catalog.MODELS))
        self.assertIn("version", worker.handle({"id": 2, "method": "ping"})["result"])

    def test_deploy_streams_events_and_returns(self):
        class QuickDeployer(Deployer):
            def __init__(self, rp, ts, emit, **kw):
                clock = FakeClock()
                super().__init__(rp, ts, emit, sleep=clock.sleep, monotonic=clock.monotonic,
                                 fetch_json=lambda url, timeout=10: {"models": [{"name": "qwen2.5:0.5b"}]},
                                 **{k: v for k, v in kw.items() if k in ("image", "cancelled")})
        out = []
        worker = Worker(out.append, rp_factory=FakeRP, ts_factory=FakeTS, deployer_factory=QuickDeployer)
        reply = worker.handle({"id": 9, "method": "deploy",
                               "params": {"model": "qwen2.5:0.5b", "gpu_ids": ["A"], "volume_gb": 20}})
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["result"]["pod_id"], "pod123")
        self.assertTrue(all(m["event"] == "deploy" and m["id"] == 9 for m in out))
        self.assertNotIn(KEY, json.dumps(out) + json.dumps(reply))

    def test_deploy_error_kind_passed_through(self):
        rp = FakeRP(create_error=RunPodError("x — create outcome UNKNOWN: y", status=502))
        worker, _ = self.make_worker(rp=rp)
        reply = worker.handle({"id": 3, "method": "deploy", "params": {"model": "qwen2.5:0.5b", "gpu_ids": ["A"]}})
        self.assertFalse(reply["ok"])
        self.assertEqual(reply["error"]["kind"], "unknown_outcome")

    def test_list_pods_strips_env_and_flags_starter(self):
        class RP(FakeRP):
            def list_pods(self):
                return [{"id": "1", "name": "llm-x-abcd", "image": "docker.io/kcherry/llm-starter-ollama:0.1.0",
                         "status": "RUNNING", "runtime": {}, "env": {"TS_AUTHKEY": KEY}},
                        {"id": "2", "name": "other", "image": "x", "status": "EXITED"},
                        {"id": "3", "name": "gone", "status": "TERMINATED"}]
        worker, _ = self.make_worker(rp=RP())
        pods = worker.handle({"id": 1, "method": "list_pods"})["result"]
        self.assertEqual([p["id"] for p in pods], ["1", "2"])
        self.assertTrue(pods[0]["starter"])
        self.assertFalse(pods[1]["starter"])
        self.assertNotIn("env", pods[0])

    def test_terminate_removes_device(self):
        ts = FakeTS()
        ts.devices["llm-x"] = {"id": "d9"}
        worker, _ = self.make_worker(ts=ts)
        reply = worker.handle({"id": 1, "method": "terminate", "params": {"pod_id": "p", "hostname": "llm-x"}})
        self.assertEqual(reply["result"], {"terminate": 204, "device": 200})

    def test_auth_error_kind(self):
        class RP(FakeRP):
            def list_pods(self):
                raise RunPodError("401 unauthorized", status=401)
        worker, _ = self.make_worker(rp=RP())
        self.assertEqual(worker.handle({"id": 1, "method": "list_pods"})["error"]["kind"], "auth")


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="llmstarter-journal-")
        self.journal = Journal(Path(self.dir) / "j.jsonl")

    def test_unfinished(self):
        j = self.journal
        self.assertEqual(j.unfinished(), [])
        j.created("p1", "llm-a"); j.created("p2", "llm-b"); j.finished("p1", "ready")
        self.assertEqual([e["pod_id"] for e in j.unfinished()], ["p2"])
        with open(j.path, "a") as handle:
            handle.write("garbage\n")
        self.assertEqual([e["pod_id"] for e in j.unfinished()], ["p2"])

    def test_deploy_journals_success_and_cleanup(self):
        deployer, rp, ts, _ = make()
        deployer.journal = self.journal
        deployer.run("qwen2.5:0.5b", ["A"], volume_gb=20)
        self.assertEqual(self.journal.unfinished(), [])
        events = [json.loads(l) for l in Path(self.journal.path).read_text().splitlines()]
        self.assertEqual([(e["event"], e.get("outcome")) for e in events], [("creating", None), ("created", None), ("finished", "ready")])

        deployer, rp, ts, _ = make(ts=FakeTS(wait_error=True))
        deployer.journal = self.journal
        with self.assertRaises(DeployError):
            deployer.run("qwen2.5:0.5b", ["A"], volume_gb=20)
        self.assertEqual(self.journal.unfinished(), [])
        self.assertEqual(json.loads(Path(self.journal.path).read_text().splitlines()[-1])["outcome"], "cleaned")

    def test_failed_terminate_leaves_orphan(self):
        class BadTerminate(FakeRP):
            def terminate(self, pod_id):
                raise RunPodError("boom", status=500)
        deployer, rp, ts, _ = make(rp=BadTerminate(), ts=FakeTS(wait_error=True))
        deployer.journal = self.journal
        with self.assertRaises(DeployError) as caught:
            deployer.run("qwen2.5:0.5b", ["A"], volume_gb=20)
        self.assertIn("FAILED", caught.exception.data["cleanup"]["terminate"])
        self.assertEqual([e["pod_id"] for e in self.journal.unfinished()], ["pod123"])

    def test_creating_without_pod_id_is_open_until_finished_by_hostname(self):
        j = self.journal
        j.creating("llm-c")
        self.assertEqual([(e["hostname"], e.get("pod_id")) for e in j.unfinished()], [("llm-c", None)])
        j.finished(None, "refused", hostname="llm-c")
        self.assertEqual(j.unfinished(), [])
        j.creating("llm-d"); j.created("p4", "llm-d")
        self.assertEqual([e["pod_id"] for e in j.unfinished()], ["p4"])
        j.finished("p4", "cleaned")            # older entries close by pod id alone
        self.assertEqual(j.unfinished(), [])

    def test_refused_create_closes_the_intent(self):
        deployer, rp, ts, _ = make(rp=FakeRP(create_error=RunPodError("no capacity", status=400)))
        deployer.journal = self.journal
        with self.assertRaises(DeployError) as caught:
            deployer.run("qwen2.5:0.5b", ["A"], volume_gb=20)
        self.assertEqual(caught.exception.kind, "capacity")
        self.assertEqual(self.journal.unfinished(), [])

    def test_unknown_outcome_leaves_intent_for_orphans(self):
        deployer, rp, ts, _ = make(rp=FakeRP(create_error=RunPodError("create outcome UNKNOWN (timeout)")))
        deployer.journal = self.journal
        with self.assertRaises(DeployError) as caught:
            deployer.run("qwen2.5:0.5b", ["A"], volume_gb=20)
        self.assertEqual(caught.exception.kind, "unknown_outcome")
        [entry] = self.journal.unfinished()
        self.assertIsNone(entry.get("pod_id"))
        self.assertTrue(entry["hostname"].startswith("llm-"))

    def test_orphans_skip_live_deploys_and_find_by_name(self):
        j = self.journal
        j.creating("llm-mine")                                   # a deploy running in this worker
        j._append({"event": "created", "pod_id": "pOther", "hostname": "llm-other", "pid": os.getppid()})
        j._append({"event": "creating", "hostname": "llm-lost", "pid": 999999999})   # its process died
        class RP(FakeRP):
            def get_pod(self, pod_id):
                return {"id": pod_id, "status": "RUNNING"}
            def find_pod(self, name, include_terminated=False):
                return {"id": "pLost", "name": name, "status": "RUNNING", "costPerHr": 0.27} if name == "llm-lost" else None
        worker = Worker(lambda m: None, rp_factory=RP, ts_factory=FakeTS, journal=j)
        class Live:
            hostname = "llm-mine"
        worker._active[7] = Live()
        orphans = worker.handle({"id": 1, "method": "orphans"})["result"]
        self.assertEqual([(o["pod_id"], o["hostname"]) for o in orphans], [("pLost", "llm-lost")])

    def test_worker_orphans(self):
        self.journal.created("alive", "llm-a"); self.journal.created("gone", "llm-b")
        class RP(FakeRP):
            def get_pod(self, pod_id):
                return {"id": pod_id, "status": "EXITED", "cost": 0.28} if pod_id == "alive" else None
        worker = Worker(lambda m: None, rp_factory=RP, ts_factory=FakeTS, journal=self.journal)
        orphans = worker.handle({"id": 1, "method": "orphans"})["result"]
        self.assertEqual([(o["pod_id"], o["state"]) for o in orphans], [("alive", "EXITED")])
        self.assertEqual([e["pod_id"] for e in self.journal.unfinished()], ["alive"])   # "gone" closed


class WorkerSignalTests(unittest.TestCase):
    """A real worker process gets SIGTERM mid-deploy and must clean up before exiting."""

    def test_sigterm_mid_deploy_runs_cleanup(self):
        import signal as _signal
        import subprocess
        import time as _time
        work = Path(tempfile.mkdtemp(prefix="llmstarter-sig-"))
        marker = work / "cleanup.txt"
        script = work / "run_worker.py"
        script.write_text(f"""
import sys, time
sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})
from llmstarter import worker
from llmstarter.deploy import Deployer

class Hanging(Deployer):
    def run(self, model, gpu_ids, **kw):
        self.pod_id, self.hostname = "podX", "llm-x"
        self.emit(step="create_pod", status="done", message="created")
        while not self.cancelled():
            time.sleep(0.05)
        open({str(marker)!r}, "w").write("cleaned up podX")
        raise worker.DeployError("cancelled", kind="cancelled")

class RP:
    pass

orig = worker.Worker.__init__
def init(self, write, **kw):
    orig(self, write, rp_factory=RP, ts_factory=RP, deployer_factory=Hanging)
worker.Worker.__init__ = init
sys.exit(worker.main())
""")
        proc = subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True, env=dict(os.environ, LLMSTARTER_JOURNAL=str(work / "j.jsonl")))
        self.assertIn('"hello"', proc.stdout.readline())
        proc.stdin.write("[]\n")                                    # valid JSON, not a request
        proc.stdin.flush()
        self.assertIn("invalid request", proc.stdout.readline())
        proc.stdin.write(json.dumps({"id": 5, "method": "deploy", "params": {"model": "qwen2.5:0.5b", "gpu_ids": ["A"], "tailscale": False}}) + "\n")
        proc.stdin.flush()
        self.assertIn('"create_pod"', proc.stdout.readline())       # the deploy is running
        proc.send_signal(_signal.SIGTERM)
        # stdin stays open: the signal alone must end the worker (a closed terminal never sends EOF).
        self.assertEqual(proc.wait(timeout=20), 0)
        out = proc.stdout.read()
        proc.stdin.close()
        self.assertEqual(marker.read_text(), "cleaned up podX")
        self.assertIn('"cancelled"', out)


if __name__ == "__main__":
    unittest.main()
