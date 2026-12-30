"""Read-only checks, against made-up router answers. Never put real router output in here."""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
os.environ.update(DASHBOARD_USER="u", DASHBOARD_PASSWORD="p")

import app as fleet  # noqa: E402
import checks  # noqa: E402

SECRET = "Sup3r-Fake!"
BAD_SCRIPT = (f':local password "{SECRET}"\n/system backup save name=x password={SECRET}\n'
              f'/tool fetch url="http://lists.example.com/{SECRET}/a.rsc"\n/import file-name=a.rsc\n'
              f'/tool fetch url="ftp://bob:{SECRET}/x@files.example.com/b"')
ANSWERS = {
    "/user": [
        {"name": "admin", "group": "full", "address": "", "disabled": "false", "password": SECRET,
         "last-logged-in": "2026-01-02 08:00:00"},
        {"name": "old", "group": "full", "address": "", "disabled": "true",
         "last-logged-in": "2025-05-05 05:05:05"},
        {"name": "fleet", "group": "fleet", "address": "192.0.2.5/32", "disabled": "false"}],
    "/user/active": [{"name": "admin", "when": "2026-01-03 09:00:00", "via": "winbox", "address": "192.0.2.7"}],
    "/user/ssh-keys": [{"user": "admin", "key-type": "ed25519", "bits": "256", "info": "laptop"}],
    "/system/scheduler": [
        {"name": "lists", "interval": "3d", "on-event": BAD_SCRIPT, "disabled": "false"},
        {"name": "nightly", "interval": "1d", "on-event": "do-backup", "disabled": "true"}],
    "/system/script": [{"name": "do-backup", "source": BAD_SCRIPT, "owner": "admin",
                        "comment": f"password={SECRET}"}],
    "/ip/service": [
        {"name": "ssh", "port": "22", "available-from": "192.0.2.0/24", "disabled": "false"},
        {"name": "ftp", "port": "21", "address": "", "disabled": "false"},
        {"name": "telnet", "port": "23", "disabled": "true"},
        {"name": "ssh", "port": "22", "dynamic": "true", "remote": "192.0.2.9:5000"}],
    "/log?.proplist=time,topics,message": [
        {"time": "2026-01-04 10:00:00", "topics": "system,info,account", "message": m} for m in (
            "user fleet logged in from 192.0.2.5 via rest-api", "user bob logged in from 192.0.2.8 via ssh")] + [
        {"time": f"t{i}", "topics": "system,info", "message": f"line {i}"} for i in range(150)] + [
        {"time": "t150", "topics": "system,error,critical", "message": f'x password="{SECRET} y" z'},
        {"time": "t151", "topics": "script,info", "message": f"get ftp://bob:{SECRET}@h.example/x"}],
}


class FakeResponse:
    status_code, content = 200, b"x"

    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


class Checks(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def fake(method, url, **kw):
            self.calls.append((method, url))
            if "192.0.2.99" in url:
                raise fleet.requests.ConnectionError("no route")
            if "192.0.2.50" in url and ("/log" in url or "/active" in url):
                raise fleet.requests.ConnectionError("not here")
            return FakeResponse(ANSWERS[url.split("/rest", 1)[1]])

        p = mock.patch.object(fleet.requests, "request", fake)
        p.start()
        self.addCleanup(p.stop)
        rows = [{"host": "r1", "address": "192.0.2.1", "actions": True},
                {"host": "down", "address": "192.0.2.99", "actions": True},
                {"host": "basic", "address": "192.0.2.50", "actions": True},
                {"host": "switch", "address": "192.0.2.3", "actions": False}]
        p = mock.patch.object(fleet, "_rows", rows)
        p.start()
        self.addCleanup(p.stop)
        self.http = fleet.app.test_client()

    def run_check(self, name, hosts=("r1",), auth=("u", "p")):
        return self.http.post(f"/api/check/{name}", json={"hosts": list(hosts)}, auth=auth)

    def entries(self, name):
        r = self.run_check(name).get_json()["results"][0]
        self.assertIsNone(r["error"])
        return r["entries"]

    def test_only_get_and_no_secret_leaves(self):
        for name in checks.CHECKS:
            r = self.run_check(name)
            self.assertEqual(r.status_code, 200, name)
            self.assertNotIn(SECRET, json.dumps(r.get_json(), ensure_ascii=False), name)
            self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertEqual({m for m, _ in self.calls}, {"GET"})

    def test_login_and_unknown_check(self):
        self.assertEqual(self.run_check("users", auth=None).status_code, 401)
        self.assertEqual(self.run_check("reboot").status_code, 400)
        self.assertEqual(self.calls, [])

    def test_one_router_down_does_not_stop_the_rest(self):
        res = self.run_check("users", ["r1", "down", "switch", "nope"]).get_json()["results"]
        self.assertEqual([bool(r["error"]) for r in res], [False, True, True, True])

    def test_users(self):
        e = {x["key"]: x for x in self.entries("users")}
        self.assertTrue(e["admin"]["warn"])
        self.assertTrue(e["old"]["off"])
        self.assertFalse(e["old"]["warn"] or e["fleet"]["warn"])

    def test_last_login_is_the_newest_known(self):
        e = {x["key"]: x["parts"] for x in self.entries("users")}
        self.assertIn("last login 2026-01-03 09:00:00", e["admin"])  # open session beats last-logged-in
        self.assertIn("logged in now via winbox from 192.0.2.7", e["admin"])
        self.assertIn("last login 2026-01-04 10:00:00", e["fleet"])  # only in the log
        self.assertIn("last login 2025-05-05 05:05:05", e["old"])
        basic = self.run_check("users", ["basic"]).get_json()["results"][0]
        self.assertIsNone(basic["error"])
        self.assertIn("last login 2026-01-02 08:00:00", basic["entries"][0]["parts"])

    def test_scripts_are_summarised(self):
        job, nightly = self.entries("schedules")
        self.assertEqual(len(job["warn"]), 3)
        self.assertIn("uses http://lists.example.com", job["parts"])
        self.assertIn("runs script do-backup", nightly["parts"])

    def test_password_mark(self):
        for text, marked in [("password=abc", True), (':local pass "abc"', True), ("password=$pw", False),
                             ('set password=""', False), ("/system reboot", False)]:
            self.assertEqual("contains a password or key" in checks.summarize(text)[1], marked, text)

    def test_services_skip_connections(self):
        e = self.entries("services")
        self.assertEqual([x["key"] for x in e], ["ssh", "ftp", "telnet"])
        self.assertEqual([len(x["warn"]) for x in e], [0, 2, 0])

    def test_logs(self):
        e = self.entries("log")
        self.assertEqual((len(e), e[0]["key"]), (100, "t151"))
        e = self.entries("log-important")  # without the dashboard's own logins
        self.assertEqual([x["key"] for x in e], ["t150", "2026-01-04 10:00:00"])
        self.assertIn("user bob", e[1]["parts"][0])


if __name__ == "__main__":
    unittest.main()
