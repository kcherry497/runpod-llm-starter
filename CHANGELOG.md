# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

- **Credentials: use the cred-broker you already have.** The console now finds cred-broker through
  `$CRED_CMD`, a `cred` command on your PATH, the default install, or a broker you choose with
  "Use my existing cred-broker…", instead of offering to install it again. It asks the broker
  (`cred list`: names only, never values) and uses whichever stored entry sets `RUNPOD_API_KEY` or
  `TS_API_KEY`, so keys you stored under other names work without typing them in again. A broker you
  choose is never swapped for a different one; if it goes missing, the console says so. The worker
  asks the broker from its own process (`llmstarter.broker_exec`), so the GUI never waits on it.
- **About** credits the authors.
- **README:** the Development section shows how to run the console from a clone.

## [0.1.0] - 2026-12-02

First public release.

- **Console** (`llmstarter`, PySide6): Deploy LLM on RunPod, Credentials, My Pods, Chat, Tailnet and
  About, with dark and light themes.
- **Deploy flow:** a curated Ollama model list or any tag; the cheapest in-stock GPUs that fit, with live
  prices; a single-use Tailscale key, revoked as soon as the pod joins; model download and warm-up
  before Ready; cancel at any step.
- **Money safety:** an unknown create outcome is never retried; a failed or cancelled deploy terminates
  its pod and removes its tailnet device; a deploy journal flags pods left behind by a killed console;
  the worker cleans up on SIGTERM, SIGHUP and SIGINT.
- **Credentials:** the GUI never holds a key. A worker process gets them from
  [cred-broker](https://github.com/kcherry497/cred-broker), the OS keyring or the environment.
- **Demo image** `docker.io/kcherry/llm-starter-ollama:0.1.1`: Ollama on loopback plus Tailscale in
  userspace mode; the auth key never appears in argv and is removed from the container's main process
  environment. Image 0.1.1 also removes it when no in-memory key file can be written, where 0.1.0
  kept it in that process's environment.
- **Live tests** (`scripts/e2e.py`, `scripts/gui_e2e.py`): deploy, chat and terminate a real pod through
  the worker protocol or by clicking through the GUI. They bill, so they need `LLMSTARTER_E2E_BILLS=1`.
- Built on [runpodkit](https://github.com/kcherry497/runpod-kit) 0.3 and
  [tailscalekit](https://github.com/kcherry497/tailscale-kit) 0.1.
