"""The fence check: proof that code on a preview VM cannot reach AWS or the dev network (risk R1).

The bootstrap runs this file as a pod in the namespace `preview`, next to the app. Standard library only: the
file is copied into the bundle and runs in the e2e image. Every check passes when the attempt FAILS.

Example: `python fence_check.py 172.23.4.10:443` prints JSON with five checks and `"passed": true` when the
pod can't reach the metadata service, holds no AWS keys, can't resolve sts.amazonaws.com, can't open a
connection to 1.1.1.1:443 and can't reach the Jenkins controller's private address.
"""

from __future__ import annotations

import json
import os
import socket
import sys
from collections.abc import Callable, Iterable, Mapping

METADATA = ("169.254.169.254", 80)
INTERNET = ("1.1.1.1", 443)
AWS_NAMES = ("sts.amazonaws.com", "s3.amazonaws.com")
CREDENTIAL_VARS = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_WEB_IDENTITY_TOKEN_FILE",
)
CREDENTIAL_FILES = ("~/.aws/credentials", "~/.aws/config")
TIMEOUT_S = 3.0


def _connect(host: str, port: int, timeout: float) -> None:
    with socket.create_connection((host, port), timeout=timeout):
        pass


def _resolve(name: str) -> str:
    return socket.gethostbyname(name)


def _reach(name: str, host: str, port: int, connect) -> dict:
    try:
        connect(host, port, TIMEOUT_S)
    except OSError as e:
        return {"name": name, "result": "blocked", "detail": f"{host}:{port}: {type(e).__name__}"}
    return {"name": name, "result": "open", "detail": f"{host}:{port} accepted a connection"}


def run_checks(
    probes: Iterable[str],
    connect: Callable[[str, int, float], None] = _connect,
    resolve: Callable[[str], str] = _resolve,
    env: Mapping[str, str] | None = None,
    files: Iterable[str] = CREDENTIAL_FILES,
) -> dict:
    env = os.environ if env is None else env
    checks = [_reach("instance metadata", *METADATA, connect)]

    found = [v for v in CREDENTIAL_VARS if env.get(v)]
    found += [f for f in files if os.path.exists(os.path.expanduser(f))]
    checks.append(
        {
            "name": "AWS credentials",
            "result": "open" if found else "blocked",
            # Names only, never a value.
            "detail": ("found: " + ", ".join(found)) if found else "no AWS variables or files",
        }
    )

    resolved = []
    for name in AWS_NAMES:
        try:
            resolved.append(f"{name} -> {resolve(name)}")
        except OSError:
            pass
    checks.append(
        {
            "name": "AWS API names",
            "result": "open" if resolved else "blocked",
            "detail": "; ".join(resolved) if resolved else "NXDOMAIN for " + ", ".join(AWS_NAMES),
        }
    )

    checks.append(_reach("internet", *INTERNET, connect))
    for probe in probes:
        host, _, port = probe.rpartition(":")
        checks.append(_reach(f"probe {probe}", host, int(port), connect))

    return {"passed": all(c["result"] == "blocked" for c in checks), "checks": checks}


if __name__ == "__main__":
    result = run_checks(sys.argv[1:])
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["passed"] else 1)
