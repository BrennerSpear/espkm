"""Run with /usr/bin/python3. All ioreg, token and network data are synthetic."""

import importlib.util
import io
import os
import plistlib
import unittest
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "agent", Path(__file__).with_name("espkm-state-agent.py")
)
agent = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(agent)
URL = "https://espkm.test:8443"


class StateAgentTests(unittest.TestCase):
    def test_postponed_annotations(self):
        self.assertEqual(agent.mac_lock_state.__annotations__["return"], "str")

    def test_active_console_only(self):
        active = {"kCGSSessionOnConsoleKey": True}
        locked = {"CGSSessionScreenIsLocked": True}
        background = dict(locked, kCGSSessionOnConsoleKey=False)
        for sessions, expected in (
            ([], "locked"),
            ([background], "locked"),
            ([{"kCGSSessionOnConsoleKey": False}], "locked"),
            ([active, background], "unlocked"),
            ([locked, active], "unlocked"),
            ([active, dict(active, **locked)], "locked"),
        ):
            with self.subTest(sessions=sessions):
                data = plistlib.dumps({"IOConsoleUsers": sessions})
                with patch.object(agent.subprocess, "check_output", return_value=data):
                    self.assertEqual(agent.mac_lock_state(), expected)

    def test_invalid_url_exits_before_poll_or_token_read(self):
        for url in (
            "",
            "http://espkm.test",
            "https:///state",
            "https://:8443",
            "https://[",
            "https://x:bad",
        ):
            with (
                self.subTest(url=url),
                patch.dict(os.environ, ESPKM_AGENT_URL=url),
                patch.object(agent, "mac_lock_state") as poll,
                patch("sys.stderr", io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as caught:
                    agent.main()
                self.assertEqual(caught.exception.code, 2)
                poll.assert_not_called()

    def test_launch_and_one_report(self):
        with (
            patch.dict(os.environ, HOME="/synthetic", ESPKM_AGENT_URL=URL + "/", clear=True),
            patch.object(agent, "mac_lock_state", return_value="unlocked"),
            patch.object(Path, "read_text", autospec=True, return_value="synthetic\n") as read,
            patch.object(agent.OPENER, "open") as send,
            patch.object(agent.time, "sleep", side_effect=StopIteration),
        ):
            # Exercise main under macOS Python 3.9, including its first loop iteration.
            with self.assertRaises(StopIteration):
                agent.main()
        read.assert_called_once_with(Path("/synthetic/.config/espkm/agent-token"), encoding="ascii")
        send.assert_called_once()
        req = send.call_args.args[0]
        self.assertEqual(req.full_url, URL + "/state")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Authorization"), "Bearer synthetic")
        self.assertEqual(req.data, b'{"state": "unlocked"}')

    def test_no_redirect_reaches_second_request(self):
        for code in (301, 302, 303, 307, 308):
            headers = Message()
            headers["Location"] = "https://other.test/state"
            response = urllib.request.addinfourl(io.BytesIO(), headers, URL, code)
            response.msg = "Moved"
            with (
                self.subTest(code=code),
                response,
                patch.object(
                    urllib.request.HTTPSHandler, "https_open", return_value=response
                ) as send,
            ):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    agent.post_state(URL, "synthetic", "locked")
                self.assertEqual(caught.exception.code, code)
                send.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
