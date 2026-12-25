#!/usr/bin/env python3
"""Optional macOS LaunchAgent that reports lock state to ESPKM (:8443/state).

Uses only the macOS standard library and ``ioreg`` (no third-party packages,
no Accessibility or Screen Recording permissions). The unlock guard uses this
self-report to reduce accidental typing. Reports can lag or be inaccurate.
"""

from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

POLL_SECONDS = 0.5
HEARTBEAT_SECONDS = 15.0
TIMEOUT_SECONDS = 5.0


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "Redirect refused", headers, fp)


OPENER = urllib.request.build_opener(NoRedirects())


def mac_lock_state() -> str:
    out = subprocess.check_output(["ioreg", "-n", "Root", "-d1", "-a"], timeout=3.0)
    users = plistlib.loads(out).get("IOConsoleUsers", [])
    active = [u for u in users if u.get("kCGSSessionOnConsoleKey") is True]
    if not active or any(u.get("CGSSessionScreenIsLocked") is True for u in active):
        return "locked"
    return "unlocked"


def post_state(url: str, token: str, state: str) -> None:
    req = urllib.request.Request(
        f"{url.rstrip('/')}/state",
        data=json.dumps({"state": state}).encode("ascii"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    req.add_unredirected_header("Authorization", f"Bearer {token}")
    with OPENER.open(req, timeout=TIMEOUT_SECONDS):
        pass


def main() -> None:
    url = os.environ.get("ESPKM_AGENT_URL", "").strip()
    token_path = Path(
        os.environ.get("ESPKM_AGENT_TOKEN_FILE", "~/.config/espkm/agent-token")
    ).expanduser()
    try:
        parsed = urllib.parse.urlparse(url)
        valid = (
            parsed.scheme == "https"
            and parsed.hostname
            and parsed.port != 0
            and parsed.username is None
            and not any(c.isspace() for c in url)
        )
    except ValueError:
        valid = False
    if not valid:
        print(
            "Set ESPKM_AGENT_URL to an HTTPS URL (e.g. https://espkm.tailnet.ts.net:8443).",
            file=sys.stderr,
        )
        sys.exit(2)

    last_state: str | None = None
    last_sent = 0.0
    while True:
        try:
            state = mac_lock_state()
            now = time.monotonic()
            if state != last_state or (now - last_sent) >= HEARTBEAT_SECONDS:
                token = token_path.read_text(encoding="ascii").strip()
                if token:
                    post_state(url, token, state)
                    last_state = state
                    last_sent = now
        except (OSError, subprocess.SubprocessError, urllib.error.URLError, ValueError):
            pass
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
