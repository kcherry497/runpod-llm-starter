"""Run a command with stored cred-broker credentials outside the GUI process (the cred-broker twin of
keyring_exec): ask the broker which entries set RUNPOD_API_KEY and TS_API_KEY (`cred list`: names only,
never values), then replace this process with `cred exec <entry> -- … <command>`. Running here instead of
in the console keeps the console's GUI thread from waiting on the broker.
Usage: python -m llmstarter.broker_exec [--broker PATH] -- <command…>
Prints nothing on stdout (the worker's protocol channel); problems go to stderr as one `llmstarter:` line."""
from __future__ import annotations

import os
import sys
from typing import Optional

from . import creds


def main(argv: list[str]) -> int:
    broker_path: Optional[str] = None
    if len(argv) >= 2 and argv[0] == "--":
        command = argv[1:]
    elif len(argv) >= 4 and argv[0] == "--broker" and argv[1] and argv[1] != "--" and argv[2] == "--":
        broker_path = argv[1]
        command = argv[3:]
    else:
        print("usage: python -m llmstarter.broker_exec [--broker PATH] -- <command…>", file=sys.stderr)
        return 2
    state = creds.broker_state(broker_path, timeout=10)
    problem = state["error"]
    if state["command"] is None:
        problem = (f"the cred-broker chosen in the console can't be run ({broker_path})." if broker_path
                   else "cred-broker wasn't found.")
    if problem:
        print(f"llmstarter: {problem} Starting the worker without cred-broker credentials.", file=sys.stderr)
    chain = creds.broker_chain(state) + command
    try:
        os.execvp(chain[0], chain)
    except OSError as error:
        print(f"llmstarter: couldn't start {chain[0]}: {type(error).__name__}", file=sys.stderr)
        return 127
    return 127


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
