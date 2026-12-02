"""A tiny append-only deploy journal, so a deploy whose process died (power loss, SIGKILL, a closed
terminal) never leaves a billing pod nobody knows about.

Each line is JSON, keyed by the deploy's unique hostname:
  {"event": "creating", "hostname", "pid", "ts"}            just before the create request
  {"event": "created", "pod_id", "hostname", "pid", "ts"}   once RunPod returned a pod id
  {"event": "finished", "pod_id", "hostname", "outcome", "ts"}  outcome: ready | cleaned | refused | gone
A deploy with no "finished" is an orphan candidate: if it never got a pod id (the process died during
create, or the outcome was unknown), it is looked up by name.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Optional

_LOCK = threading.Lock()


def default_path() -> Path:
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return Path(os.environ.get("LLMSTARTER_JOURNAL") or state / "llmstarter" / "deploys.jsonl")


class Journal:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else default_path()

    def _append(self, record: dict) -> None:
        record["ts"] = time.time()
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record) + "\n")
                handle.flush()
                os.fsync(handle.fileno())

    def creating(self, hostname: str) -> None:
        self._append({"event": "creating", "hostname": hostname, "pid": os.getpid()})

    def created(self, pod_id: str, hostname: str) -> None:
        self._append({"event": "created", "pod_id": pod_id, "hostname": hostname, "pid": os.getpid()})

    def finished(self, pod_id: Optional[str], outcome: str, hostname: Optional[str] = None) -> None:
        self._append({"event": "finished", "pod_id": pod_id, "hostname": hostname, "outcome": outcome})

    def unfinished(self) -> list:
        """Deploys with no finished entry, oldest first (pod_id is None if create never returned)."""
        if not self.path.exists():
            return []
        open_deploys: dict = {}
        with open(self.path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                event, pod_id, hostname = record.get("event"), record.get("pod_id"), record.get("hostname")
                key = hostname or pod_id
                if event in ("creating", "created") and key:
                    open_deploys[key] = record
                elif event == "finished":
                    for k, rec in list(open_deploys.items()):
                        if (hostname and k == hostname) or (pod_id and rec.get("pod_id") == pod_id):
                            del open_deploys[k]
        return list(open_deploys.values())
