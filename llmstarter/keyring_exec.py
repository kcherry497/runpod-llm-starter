"""Run a command with credentials from the OS keyring in its environment (the keyring twin of
`cred exec`). Usage: python -m llmstarter.keyring_exec -- <command…>"""
from __future__ import annotations

import os
import sys

from .creds import CREDENTIALS, KEYRING_SERVICE


def main(argv: list[str]) -> int:
    if "--" not in argv or argv.index("--") == len(argv) - 1:
        print("usage: python -m llmstarter.keyring_exec -- <command…>", file=sys.stderr)
        return 2
    command = argv[argv.index("--") + 1:]
    import keyring
    env = dict(os.environ)
    for name, info in CREDENTIALS.items():
        try:
            value = keyring.get_password(KEYRING_SERVICE, name)
        except Exception:
            value = None
        if value:
            env[info[0]] = value
    os.execvpe(command[0], command, env)      # replaces this process; value lives only in the child env
    return 127


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
