"""Who can skip the sign-in (DASHBOARD_NO_LOGIN_FROM)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
os.environ.update(DASHBOARD_USER="u", DASHBOARD_PASSWORD="p")

import app as fleet  # noqa: E402


class SignIn(unittest.TestCase):
    def status(self, allowed, addr, path="/api/status", **kw):
        with mock.patch.object(fleet, "NO_LOGIN_FROM", fleet.parse_nets(allowed)):
            return fleet.app.test_client().get(path, environ_base={"REMOTE_ADDR": addr}, **kw).status_code

    def test_default_is_sign_in_for_all(self):
        self.assertEqual(fleet.NO_LOGIN_FROM, [])
        for addr in ("127.0.0.1", "192.0.2.10"):
            self.assertEqual(self.status("", addr), 401)

    def test_only_listed_addresses_skip_it(self):
        allowed = "192.0.2.10, 198.51.100.0/24"
        for addr, want in [("192.0.2.10", 200), ("192.0.2.11", 401), ("198.51.100.77", 200),
                           ("198.51.101.1", 401), ("", 401)]:
            self.assertEqual(self.status(allowed, addr), want, addr)
        self.assertEqual(self.status(allowed, "192.0.2.11", auth=("u", "p")), 200)
        self.assertEqual(self.status(allowed, "192.0.2.11", "/backups/r1/a.rsc"), 401)

    def test_a_header_cannot_fake_the_address(self):
        for name in ("X-Forwarded-For", "X-Real-IP", "Forwarded"):
            self.assertEqual(self.status("192.0.2.10", "203.0.113.5", headers={name: "192.0.2.10"}), 401)

    def test_bad_entries_are_ignored(self):
        with mock.patch("builtins.print"):
            self.assertEqual(fleet.parse_nets("0.0.0.0/0, ::/0, 192.0.2.10/24, lan, ,"), [])

    def test_another_site_cannot_press_buttons(self):
        """A web page can make an allowed PC's browser send a form, but not JSON, without asking."""
        row = {"host": "r1", "address": "192.0.2.1", "actions": True}
        with mock.patch.object(fleet, "NO_LOGIN_FROM", fleet.parse_nets("192.0.2.10")), \
                mock.patch.object(fleet, "_rows", [row]), mock.patch.object(fleet, "do_action") as act:
            r = fleet.app.test_client().post("/api/action/reboot", data='{"hosts":["r1"]}',
                                             content_type="text/plain",
                                             environ_base={"REMOTE_ADDR": "192.0.2.10"})
        self.assertEqual(r.get_json(), {})
        act.assert_not_called()

    def test_footer_shows_the_address(self):
        with mock.patch.object(fleet, "NO_LOGIN_FROM", fleet.parse_nets("192.0.2.10")):
            page = fleet.app.test_client().get("/", environ_base={"REMOTE_ADDR": "192.0.2.10"}).text
        self.assertIn("your address 192.0.2.10 (no sign-in needed)", page)


if __name__ == "__main__":
    unittest.main()
