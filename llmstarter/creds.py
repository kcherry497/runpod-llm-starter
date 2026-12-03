"""Credential onboarding and the worker launch command.

Two backends, one rule: the GUI process never holds a key.
- cred-broker (recommended, especially if an AI agent drives your machine): keys live encrypted in
  `pass`; `python -m llmstarter.broker_exec` discovers the broker and chains stored credentials into
  the worker's environment, outside the GUI process.
- OS keyring: keys live in the system keyring; the worker runs as
  `python -m llmstarter.keyring_exec -- python -m llmstarter.worker`.
"""
from __future__ import annotations

import json
import os
import platform
import shlex
import shutil
import subprocess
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


def find_bun() -> Optional[str]:
    """bun on PATH, else bun's own default install (a desktop launcher's PATH often lacks ~/.bun/bin)."""
    found = shutil.which("bun")
    if found:
        return found
    fallback = Path.home() / ".bun" / "bin" / "bun"
    return str(fallback) if fallback.is_file() and os.access(fallback, os.X_OK) else None


def command_for_path(path: str) -> Optional[list[str]]:
    """How to run a broker the user pointed at: a .ts/.js entry point runs under bun, anything else must be
    an executable (a wrapper script, for example)."""
    target = Path(path).expanduser()
    if not target.is_file():
        return None
    if target.suffix in (".ts", ".js", ".mjs"):
        bun = find_bun()
        return [bun, str(target)] if bun else None
    return [str(target)] if os.access(target, os.X_OK) else None


def _cred_cmd() -> Optional[list[str]]:
    """Resolve $CRED_CMD, including tilde paths and scripts that need bun."""
    try:
        parts = [os.path.expanduser(part) for part in shlex.split(os.environ.get("CRED_CMD", ""))]
    except ValueError:
        return None
    if not parts:
        return None
    if parts[0] == "bun":
        bun = find_bun()
        return [bun, *parts[1:]] if bun else None
    if shutil.which(parts[0]):
        return parts
    command = command_for_path(parts[0])
    return [*command, *parts[1:]] if command else None


def broker_candidates(configured: Optional[str] = None) -> list[list[str]]:
    """Find candidates without running them; a console choice is the only candidate when set."""
    if configured:
        chosen = command_for_path(configured)
        return [chosen] if chosen else []
    on_path = shutil.which("cred")
    candidates: list[list[str]] = []
    for command in (_cred_cmd(), [on_path] if on_path else None,
                    command_for_path(str(broker_dir() / "src" / "cred.ts"))):
        if command and command not in candidates:
            candidates.append(command)
    return candidates


def broker_command(configured: Optional[str] = None) -> Optional[list[str]]:
    """The first broker candidate, or None; no process is run."""
    candidates = broker_candidates(configured)
    return candidates[0] if candidates else None


def broker_installed(configured: Optional[str] = None) -> bool:
    return broker_command(configured) is not None


def broker_cmd(*args: str, configured: Optional[str] = None) -> list[str]:
    base = broker_command(configured) or [find_bun() or "bun", str(broker_dir() / "src" / "cred.ts")]
    return [*base, *args]


def parse_broker_list(text: str) -> Optional[dict[str, dict]]:
    """Parse names and mappings in manifest order, or None for unrecognised output. Headers are two
    spaces, a w-unit UTF-16 name field, two spaces, then describes; the next line has w+4 spaces before
    `-> injects $env`, optional risk, and an optional NOT YET STORED suffix. All entries share w."""
    lines = text.splitlines()
    if lines and lines[0].startswith("No credentials in"):
        return {}
    if not lines or not lines[0].startswith("Available credentials"):
        return None
    entries: dict[str, dict] = {}
    width: Optional[int] = None
    prefix = "-> injects $"
    for header, line in zip(lines, lines[1:]):
        if not line.strip().startswith(prefix):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent < 5:
            continue
        if width is None:
            width = indent - 4
        if indent != width + 4 or not line[indent:].startswith(prefix):
            continue
        if not header.startswith("  ") or len(header) < 3 or header[2] == " ":
            continue
        encoded = header.encode("utf-16-le", "surrogatepass")
        end = 4 + width * 2
        if encoded[end:end + 4] != b" \x00 \x00":
            continue
        try:
            name = encoded[4:end].decode("utf-16-le").rstrip(" ")
        except UnicodeDecodeError:
            continue
        if not name or name in entries:
            continue
        env = line[indent + len(prefix):]
        suffix = "  [NOT YET STORED]"
        stored = not env.endswith(suffix)
        if not stored:
            env = env[:-len(suffix)]
        entries[name] = {"env": env.split(" | risk: ", 1)[0], "stored": stored}
    return entries or None


def match_entries(entries: dict[str, dict]) -> dict[str, Optional[str]]:
    """Pick the broker entry for each credential by the variable it sets, so existing entries are used as
    they are (a `runpod_rest` that sets RUNPOD_API_KEY counts as the RunPod key). A stored entry wins over
    an unstored one; among equals the entry with our own name wins, then manifest order."""
    chosen: dict[str, Optional[str]] = {}
    for name, info in CREDENTIALS.items():
        same_var = [entry for entry, meta in entries.items() if meta.get("env") == info[0]]
        same_var.sort(key=lambda entry: (not entries[entry].get("stored"), entry != name))
        chosen[name] = same_var[0] if same_var else None
    return chosen


def _broker_state(command: Optional[list[str]], error: Optional[str] = None,
                  listed: Optional[dict[str, dict]] = None) -> dict:
    """Build the same state shape for success, absence, and errors."""
    listed = listed if listed is not None else {}
    matched = match_entries(listed)
    return {"command": command, "error": error, "listed": listed,
            "entries": {name: {"entry": entry, "stored": bool(entry and listed[entry]["stored"])}
                        for name, entry in matched.items()}}


def broker_state(configured: Optional[str] = None, timeout: float = 15) -> dict:
    """Ask the user's cred-broker what it holds (`cred list`: names and mappings, never values).

    Returns {"command": argv or None, "error": str or None, "listed": {entry: {"env", "stored"}},
             "entries": {credential: {"entry": broker entry name or None, "stored": bool}}}.
    Blocking (runs the broker): call it off the GUI thread."""
    first: Optional[dict] = None
    for command in broker_candidates(configured):
        # Never include broker stdout/stderr in errors: an unrelated program could print secrets.
        try:
            done = subprocess.run([*command, "list"], capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            error = f"cred-broker didn't answer within {timeout:g} seconds."
        except (OSError, subprocess.SubprocessError) as problem:
            error = f"Couldn't run cred-broker: {type(problem).__name__}"
        else:
            if done.returncode != 0:
                error = (f"`list` exited with code {done.returncode}: this isn't cred-broker, "
                         "or it can't read its manifest.")
            else:
                listed = parse_broker_list(done.stdout)
                if listed is not None:
                    return _broker_state(command, listed=listed)
                error = "That command didn't answer like cred-broker (its `list` output wasn't recognised)."
        if first is None:
            first = _broker_state(command, error)
    return first if first is not None else _broker_state(None)


def install_commands() -> list[list[str]]:
    """What "Install cred-broker" runs (shown to the user before running)."""
    target = str(broker_dir())
    return [["git", "clone", "--depth", "1", CRED_BROKER_REPO, target],
            ["bun", "install", "--frozen-lockfile", "--cwd", target]]


def manifest_path() -> Path:
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return Path(os.environ.get("CRED_MANIFEST") or config / "cred-broker" / "manifest.yaml")


def manifest_entry(name: str) -> str:
    env, pass_path, risk, describes, _, _ = CREDENTIALS[name]
    # JSON strings are valid YAML double-quoted scalars, so ": " and "#" in values stay literal.
    q = json.dumps
    return (f"{name}:\n  describes: {q(describes)}\n  pass_path: {q(pass_path)}\n  env: {q(env)}\n"
            f"  risk: {q(risk)}\n  note: {q('Added by the LLM-on-RunPod starter kit.')}\n")


def add_manifest_entries(path: Optional[Path] = None, names: Optional[list[str]] = None) -> list[str]:
    """Append missing runpod/tailscale/docker entries (or just `names`); never rewrites existing ones.
    Returns names added."""
    path = path or manifest_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    existing = {line.split(":", 1)[0].strip() for line in text.splitlines()
                if line and not line[0].isspace() and ":" in line and not line.startswith("#")}
    added = [name for name in CREDENTIALS if name not in existing and (names is None or name in names)]
    if added:
        block = "".join("\n" + manifest_entry(name) for name in added)
        if text and not text.endswith("\n"):
            text += "\n"
        path.write_text(text + block, encoding="utf-8")
        path.chmod(0o600)
    return added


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

def broker_chain(state: dict) -> list[str]:
    """Chain stored RunPod and Tailscale entries from a validated broker state."""
    if state["command"] is None or state["error"]:
        return []
    chain: list[str] = []
    for name in ("runpod", "tailscale"):
        info = state["entries"][name]
        if info["entry"] and info["stored"]:
            chain += [*state["command"], "exec", info["entry"], "--"]
    return chain


def worker_command(backend: str, python: Optional[str] = None, broker_path: Optional[str] = None) -> list[str]:
    """argv that starts the worker's credential launcher without running any broker in the GUI."""
    python = python or sys.executable
    worker = [python, "-m", "llmstarter.worker"]
    if backend == "cred-broker":
        broker = ["--broker", broker_path] if broker_path else []
        return [python, "-m", "llmstarter.broker_exec", *broker, "--", *worker]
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


def set_command_line(name: str, entry: Optional[str] = None, command: Optional[list[str]] = None) -> str:
    """The shell line a terminal runs to store one credential with cred-broker, under `entry` (the broker
    entry already used for it) or our own name. `command` is the broker that answered `broker_state`;
    without it the first broker found now is used."""
    env, _, _, describes, _, url = CREDENTIALS[name]
    banner = (f"echo 'Storing the {name} credential: {describes}.'; "
              f"echo 'Create it at {url} if you have not yet.'; "
              "echo 'It is encrypted locally with your GPG key and never leaves this machine.'; echo")
    argv = [*command, "set", entry or name] if command else broker_cmd("set", entry or name)
    return banner + "; " + " ".join(shlex.quote(part) for part in argv)
