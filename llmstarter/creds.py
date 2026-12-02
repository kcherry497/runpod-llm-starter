"""Credential onboarding and the worker launch command.

Two backends, one rule: the GUI process never holds a key.
- cred-broker (recommended, especially if an AI agent drives your machine): keys live encrypted in
  `pass`; the worker runs as `cred exec runpod -- cred exec tailscale -- python -m llmstarter.worker`.
- OS keyring: keys live in the system keyring; the worker runs as
  `python -m llmstarter.keyring_exec -- python -m llmstarter.worker`.
"""
from __future__ import annotations

import json
import os
import platform
import shlex
import shutil
import sys
from pathlib import Path
from typing import Optional

CRED_BROKER_REPO = "https://github.com/kcherry497/cred-broker"
KEYRING_SERVICE = "llmstarter"

# name -> (env var, pass path, risk, description, required, signup URL)
CREDENTIALS = {
    "runpod": ("RUNPOD_API_KEY", "agent/runpod", "high",
               "RunPod API key (list/create/stop/terminate pods; create starts billing)", True,
               "https://www.runpod.io/console/user/settings"),
    "tailscale": ("TS_API_KEY", "agent/tailscale", "high",
                  "Tailscale API key (mint pod auth keys, list/remove devices)", True,
                  "https://login.tailscale.com/admin/settings/keys"),
    "docker": ("DOCKER_TOKEN", "agent/docker", "medium",
               "Docker Hub access token (optional: only for deploying your own private images)", False,
               "https://app.docker.com/settings/personal-access-tokens"),
}


# ----- cred-broker ---------------------------------------------------------------------------

def broker_dir() -> Path:
    return Path(os.environ.get("CRED_BROKER_DIR") or Path.home() / ".local/share/cred-broker")


def broker_installed() -> bool:
    return (broker_dir() / "src" / "cred.ts").is_file() and shutil.which("bun") is not None


def broker_cmd(*args: str) -> list[str]:
    return ["bun", str(broker_dir() / "src" / "cred.ts"), *args]


def install_commands() -> list[list[str]]:
    """What "Install cred-broker" runs (shown to the user before running)."""
    target = str(broker_dir())
    return [["git", "clone", "--depth", "1", CRED_BROKER_REPO, target],
            ["bun", "install", "--frozen-lockfile", "--cwd", target]]


def manifest_path() -> Path:
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return Path(os.environ.get("CRED_MANIFEST") or config / "cred-broker" / "manifest.yaml")


def store_dir() -> Path:
    return Path(os.environ.get("CRED_STORE_DIR") or os.environ.get("PASSWORD_STORE_DIR")
                or Path.home() / ".password-store")


def manifest_entry(name: str) -> str:
    env, pass_path, risk, describes, _, _ = CREDENTIALS[name]
    # JSON strings are valid YAML double-quoted scalars, so ": " and "#" in values stay literal.
    q = json.dumps
    return (f"{name}:\n  describes: {q(describes)}\n  pass_path: {q(pass_path)}\n  env: {q(env)}\n"
            f"  risk: {q(risk)}\n  note: {q('Added by the LLM-on-RunPod starter kit.')}\n")


def add_manifest_entries(path: Optional[Path] = None) -> list[str]:
    """Append missing runpod/tailscale/docker entries; never rewrites existing ones. Returns names added."""
    path = path or manifest_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    existing = {line.split(":", 1)[0].strip() for line in text.splitlines()
                if line and not line[0].isspace() and ":" in line and not line.startswith("#")}
    added = [name for name in CREDENTIALS if name not in existing]
    if added:
        block = "".join("\n" + manifest_entry(name) for name in added)
        if text and not text.endswith("\n"):
            text += "\n"
        path.write_text(text + block, encoding="utf-8")
        path.chmod(0o600)
    return added


def broker_status() -> dict:
    """Which credentials have a stored value. Checks the encrypted file exists; never decrypts."""
    return {name: (store_dir() / f"{info[1]}.gpg").is_file() for name, info in CREDENTIALS.items()}


# ----- OS keyring ----------------------------------------------------------------------------

def _keyring():
    import keyring       # optional dependency, imported lazily
    return keyring


def keyring_available() -> bool:
    try:
        backend = _keyring().get_keyring()
    except Exception:
        return False
    return "fail" not in type(backend).__name__.lower()


def keyring_status() -> dict:
    status = {}
    for name in CREDENTIALS:
        try:
            status[name] = bool(_keyring().get_password(KEYRING_SERVICE, name))
        except Exception:
            status[name] = False
    return status


def keyring_set(name: str, value: str) -> None:
    if name not in CREDENTIALS:
        raise ValueError(f"unknown credential {name!r}")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("empty value")
    _keyring().set_password(KEYRING_SERVICE, name, value.strip())


def keyring_delete(name: str) -> None:
    try:
        _keyring().delete_password(KEYRING_SERVICE, name)
    except Exception:
        pass


# ----- launching the worker ------------------------------------------------------------------

def worker_command(backend: str, python: Optional[str] = None) -> list[str]:
    """argv that starts the worker with credentials injected by the chosen backend."""
    python = python or sys.executable
    worker = [python, "-m", "llmstarter.worker"]
    if backend == "cred-broker":
        status = broker_status()
        chain: list[str] = []
        for name in ("runpod", "tailscale"):
            if status.get(name):
                chain += broker_cmd("exec", name, "--")
        return chain + worker
    if backend == "keyring":
        return [python, "-m", "llmstarter.keyring_exec", "--"] + worker
    if backend == "env":
        return worker
    raise ValueError(f"unknown backend {backend!r}")


# ----- terminal for `cred set` -----------------------------------------------------------------

def terminal_command(script: str) -> Optional[list[str]]:
    """argv that opens a visible terminal running `script` (a shell command line), or None."""
    if platform.system() == "Darwin":
        apple = script.replace("\\", "\\\\").replace('"', '\\"')
        return ["osascript", "-e", f'tell application "Terminal" to do script "{apple}"',
                "-e", 'tell application "Terminal" to activate']
    wrapped = f"{script}; echo; read -r -p 'Press Enter to close this window… ' _"
    candidates = [
        ("x-terminal-emulator", ["-e", "bash", "-c", wrapped]),
        ("gnome-terminal", ["--", "bash", "-c", wrapped]),
        ("konsole", ["-e", "bash", "-c", wrapped]),
        ("xfce4-terminal", ["-x", "bash", "-c", wrapped]),
        ("kitty", ["bash", "-c", wrapped]),
        ("alacritty", ["-e", "bash", "-c", wrapped]),
        ("xterm", ["-e", "bash", "-c", wrapped]),
    ]
    for program, args in candidates:
        if shutil.which(program):
            return [program, *args]
    return None


def set_command_line(name: str) -> str:
    """The shell line a terminal runs to store one credential with cred-broker."""
    env, _, _, describes, _, url = CREDENTIALS[name]
    banner = (f"echo 'Storing the {name} credential: {describes}.'; "
              f"echo 'Create it at {url} if you have not yet.'; "
              "echo 'It is encrypted locally with your GPG key and never leaves this machine.'; echo")
    return banner + "; " + " ".join(shlex.quote(part) for part in broker_cmd("set", name))
