"""mikrotik-fleet: MikroTik version dashboard.

Status (RouterOS version, firmware, model, CPU, RAM, temperature, ping, problems) comes from the
Zabbix API. The latest RouterOS version comes from MikroTik's public upgrade feed.
Update / firmware / reboot buttons talk to each router directly over the RouterOS REST API.
"""
import ipaddress
import json
import os
import posixpath
import re
import secrets
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import wraps

import paramiko
import requests
import urllib3
from flask import Flask, Response, abort, jsonify, render_template, request, send_from_directory

from checks import CHECKS, run_check

env = os.environ.get

# Zabbix
ZABBIX_URL = env("ZABBIX_URL", "").rstrip("/")
ZABBIX_PUBLIC_URL = (env("ZABBIX_PUBLIC_URL") or ZABBIX_URL).rstrip("/")
ZABBIX_TOKEN = env("ZABBIX_TOKEN", "")
ZABBIX_VERIFY_TLS = env("ZABBIX_VERIFY_TLS", "true").lower() in ("1", "true", "yes")
ZABBIX_HOST_GROUPS = [g.strip() for g in env("ZABBIX_HOST_GROUPS", "").split(",") if g.strip()]
ZABBIX_TEMPLATE_MATCH = env("ZABBIX_TEMPLATE_MATCH", "mikrotik")

# Routers (actions only)
ROUTERS_FILE = env("ROUTERS_FILE", "/app/routers.json")
FLEET_USER = env("FLEET_USER", "fleet")
FLEET_PASSWORD = env("FLEET_PASSWORD", "")
VERIFY_TLS = env("VERIFY_TLS", "false").lower() in ("1", "true", "yes")
ROUTER_TIMEOUT = float(env("ROUTER_TIMEOUT", "15"))

# Upgrade feed
DEFAULT_CHANNEL = env("ROUTEROS_CHANNEL", "stable")
UPGRADE_FEED = env("UPGRADE_FEED", "https://upgrade.mikrotik.com/routeros/NEWESTa7.{channel}")

def _read_version():
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")) as f:
            return f.read().strip()
    except OSError:
        return "dev"


APP_VERSION = _read_version()
GIT_COMMIT = env("GIT_COMMIT", "unknown")
STARTED = None  # set at import below

REFRESH_SECONDS = int(env("REFRESH_SECONDS", "60"))
DASHBOARD_USER = env("DASHBOARD_USER", "")
DASHBOARD_PASSWORD = env("DASHBOARD_PASSWORD", "")


def parse_nets(text):
    """Comma-separated addresses and networks. Anything unclear is left out, so sign-in stays on."""
    nets = []
    for item in filter(None, (x.strip() for x in text.split(","))):
        try:
            net = ipaddress.ip_network(item)
            if net.prefixlen < 8:
                raise ValueError("covers too much")
            nets.append(net)
        except ValueError as e:
            print(f"DASHBOARD_NO_LOGIN_FROM: ignored {item!r}: {e}", flush=True)
    return nets


NO_LOGIN_FROM = parse_nets(env("DASHBOARD_NO_LOGIN_FROM", ""))

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

app = Flask(__name__)
_lock = threading.Lock()
_rows = []  # last snapshot
_meta = {"updated": None, "error": None}
_actions = {}  # zabbix host name -> last action text
_latest_cache = {}  # channel -> (fetched_at, version)
_router_info = {}  # zabbix host name -> what the router itself reports (channel, versions)

SEVERITY = ["Not classified", "Information", "Warning", "Average", "High", "Disaster"]


# ---------------------------------------------------------------- helpers
def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def no_login_needed():
    """True if the visitor's address is in DASHBOARD_NO_LOGIN_FROM. Uses the address of the
    connection itself, never a header such as X-Forwarded-For, which a visitor can make up."""
    try:
        ip = ipaddress.ip_address(request.remote_addr or "")
    except ValueError:
        return False
    return any(ip in net for net in NO_LOGIN_FROM)


def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if DASHBOARD_USER and DASHBOARD_PASSWORD and not no_login_needed():
            a = request.authorization
            if not (
                a is not None
                and secrets.compare_digest(a.username or "", DASHBOARD_USER)
                and secrets.compare_digest(a.password or "", DASHBOARD_PASSWORD)
            ):
                return Response("Authentication required", 401,
                                {"WWW-Authenticate": 'Basic realm="mikrotik-fleet"'})
        return fn(*args, **kwargs)
    return wrapper


def vtuple(v):
    """'7.25.2' -> (7, 25, 2); '7.20.6 (long-term)' -> (7, 20, 6). None if there is no version."""
    m = re.search(r"(\d+(?:\.\d+)+)", v or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def newer(a, b):
    """True if version a is newer than version b."""
    ta, tb = vtuple(a), vtuple(b)
    if ta and tb:
        return ta > tb
    return bool(a and b and a != b)


TEMP_UNIT = env("TEMP_UNIT", "F").upper()  # F or C


def fmt_sensor(value, units):
    if units in ("°C", "C") and TEMP_UNIT == "F":
        return f"{round(value * 9 / 5 + 32)}°F"
    return f"{value:g}{units}"


def fmt_uptime(sec):
    try:
        s = int(float(sec))
    except (TypeError, ValueError):
        return None
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    return f"{d}d {h}h" if d else f"{h}h {s // 60}m"


def load_overrides():
    """routers.json: optional per-host settings keyed by Zabbix host name."""
    try:
        with open(ROUTERS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    return data.get("routers", data) if isinstance(data, dict) else {}


# ---------------------------------------------------------------- Zabbix
class Zabbix:
    def __init__(self):
        if not ZABBIX_URL or not ZABBIX_TOKEN:
            raise RuntimeError("ZABBIX_URL and ZABBIX_TOKEN must be set in .env")
        self.url = ZABBIX_URL + "/api_jsonrpc.php"
        self._id = 0

    def call(self, method, params):
        self._id += 1
        r = requests.post(
            self.url,
            json={"jsonrpc": "2.0", "method": method, "params": params, "id": self._id},
            headers={"Authorization": f"Bearer {ZABBIX_TOKEN}"},
            verify=ZABBIX_VERIFY_TLS, timeout=30,
        )
        r.raise_for_status()
        d = r.json()
        if "error" in d:
            e = d["error"]
            raise RuntimeError(f"Zabbix {method}: {e.get('message')} {e.get('data', '')}".strip())
        return d["result"]


ITEM_PREFIXES = [
    "system.sw.os", "system.hw.firmware", "system.hw.model", "system.hw.serialnumber",
    "system.name", "system.descr", "system.net.uptime", "system.hw.uptime", "system.cpu.util",
    "vm.memory.util", "vfs.fs.pused", "sensor.", "icmpping", "zabbix[host,snmp,available]",
]


def select_hosts(zbx):
    params = {
        "output": ["hostid", "host", "name", "description", "status"],
        "selectInterfaces": ["ip", "dns", "useip", "type", "main", "available"],
        "selectHostGroups": ["name"],
        "filter": {"status": "0"},
        "sortfield": "name",
    }
    if ZABBIX_HOST_GROUPS:
        groups = zbx.call("hostgroup.get", {"output": ["groupid"], "filter": {"name": ZABBIX_HOST_GROUPS}})
        params["groupids"] = [g["groupid"] for g in groups]
    else:
        tpls = zbx.call("template.get", {"output": ["templateid"], "search": {"name": ZABBIX_TEMPLATE_MATCH}})
        params["templateids"] = [t["templateid"] for t in tpls]
    if not params.get("groupids") and not params.get("templateids"):
        return []
    return zbx.call("host.get", params)


def latest_version(channel):
    hit = _latest_cache.get(channel)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    try:
        r = requests.get(UPGRADE_FEED.format(channel=channel), timeout=10)
        r.raise_for_status()
        v = r.text.split()[0]
    except Exception as e:
        app.logger.warning("upgrade feed for %s failed: %s", channel, e)
        v = hit[1] if hit else None
    _latest_cache[channel] = (time.time(), v)
    return v


def collect():
    zbx = Zabbix()
    hosts = select_hosts(zbx)
    ids = [h["hostid"] for h in hosts]
    items, triggers = [], []
    if ids:
        items = zbx.call("item.get", {
            "hostids": ids,
            "output": ["hostid", "key_", "name", "lastvalue", "lastclock", "units", "state"],
            "search": {"key_": ITEM_PREFIXES}, "searchByAny": True, "startSearch": True,
            "filter": {"status": "0"},
        })
        triggers = zbx.call("trigger.get", {
            "hostids": ids, "output": ["description", "priority", "lastchange"],
            "selectHosts": ["hostid"], "filter": {"value": "1"},
            "monitored": True, "skipDependent": True, "expandDescription": True,
            "sortfield": "priority", "sortorder": "DESC",
        })

    by_host = {}
    for it in items:
        by_host.setdefault(it["hostid"], []).append(it)
    probs = {}
    for t in triggers:
        for h in t.get("hosts", []):
            probs.setdefault(h["hostid"], []).append(t)

    overrides = load_overrides()
    rows = [build_row(h, by_host.get(h["hostid"], []), probs.get(h["hostid"], []),
                      overrides.get(h["host"], {})) for h in hosts]
    return [r for r in rows if not r["hidden"]]


def build_row(h, items, problems, ov):
    live = [it for it in items if it.get("state") == "0" and it.get("lastclock", "0") != "0"]

    def val(key):
        for it in live:
            if it["key_"] == key or it["key_"].startswith(key + "["):
                return it["lastvalue"]
        return None

    def vals(prefix):
        return [it for it in live if it["key_"].startswith(prefix)]

    iface = next((i for i in h.get("interfaces", []) if i.get("main") == "1"), {})
    addr = iface.get("ip") if iface.get("useip") == "1" else iface.get("dns")
    descr = val("system.descr") or ""
    swos = "SwOS" in descr
    os_version = val("system.sw.os")
    if swos:
        m = re.search(r"SwOS v?([\d.]+)", descr)
        os_version = m.group(1) if m else None

    model = val("system.hw.model") or descr
    model = re.sub(r"^RouterOS\s+", "", model)
    model = re.sub(r"\s+(SwOS\s+)?v?\d+(\.\d+)+\S*$", "", model)

    firmware = None if swos else val("system.hw.firmware")
    # The router's own answer (read every SCHED_REFRESH_SECONDS) beats Zabbix, whose items can be
    # hours old, and its update channel beats the global default: comparing a long-term router
    # against the stable feed showed "update available" on a router that was up to date.
    info = {} if swos else _router_info.get(h["host"], {})
    os_version = info.get("installed") or os_version
    firmware = info.get("firmware") or firmware
    channel = ov.get("channel") or info.get("channel") or DEFAULT_CHANNEL
    fw_target = info.get("upgrade_firmware") or os_version
    latest = None if swos else latest_version(channel)

    cpu = [float(i["lastvalue"]) for i in vals("system.cpu.util")]
    disk = [float(i["lastvalue"]) for i in vals("vfs.fs.pused")]
    sensors = {}
    for it in vals("sensor."):
        sensors[it["name"].split(": ", 1)[-1]] = fmt_sensor(float(it["lastvalue"]), it.get("units", ""))

    mem = val("vm.memory.util")
    ping = val("icmpping")
    rtt = val("icmppingsec")
    snmp = val("zabbix[host,snmp,available]") or iface.get("available")
    address = ov.get("host", addr)

    return {
        "hostid": h["hostid"],
        "name": h["name"],
        "host": h["host"],
        "address": address,
        "identity": val("system.name"),
        "model": model or None,
        "serial": val("system.hw.serialnumber"),
        "os": "SwOS" if swos else "RouterOS",
        "version": os_version,
        "channel": None if swos else channel,
        "latest_version": latest,
        "update_available": bool(latest and os_version and newer(latest, os_version)),
        "firmware": firmware,
        "firmware_upgrade_available": bool(firmware and fw_target and newer(fw_target, firmware)),
        "firmware_target": fw_target,
        "uptime": fmt_uptime(val("system.net.uptime") or val("system.hw.uptime")),
        "cpu": round(sum(cpu) / len(cpu)) if cpu else None,
        "mem": round(float(mem)) if mem else None,
        "disk": round(max(disk)) if disk else None,
        "sensors": sensors,
        "ping": None if ping is None else ping == "1",
        "rtt_ms": round(float(rtt) * 1000, 1) if rtt else None,
        "snmp": {"1": "up", "2": "down"}.get(str(snmp), "unknown"),
        "problems": [{"name": p["description"], "severity": int(p["priority"]),
                      "severity_name": SEVERITY[int(p["priority"])]} for p in problems],
        "actions": bool(not swos and ov.get("actions", True) and address),
        "hidden": bool(ov.get("hide", False)),
        "zabbix_link": f"{ZABBIX_PUBLIC_URL}/zabbix.php?action=problem.view&hostids%5B%5D={h['hostid']}"
                       if ZABBIX_PUBLIC_URL else None,
    }


def refresh():
    try:
        rows = collect()
        with _lock:
            _rows[:] = rows
            _meta.update(updated=_now(), error=None)
    except Exception as e:
        app.logger.error("refresh failed: %s", e)
        with _lock:
            _meta.update(error=str(e))


def _background():
    while True:
        refresh()
        time.sleep(REFRESH_SECONDS)


# ---------------------------------------------------------------- RouterOS actions
class RouterOS:
    def __init__(self, address, ov):
        self.base = f"https://{address}:{ov.get('port', 443)}/rest"
        self.auth = (ov.get("user", FLEET_USER), ov.get("password", FLEET_PASSWORD))
        self.verify = ov.get("verify_tls", VERIFY_TLS)

    def req(self, method, path, body=None, timeout=ROUTER_TIMEOUT):
        r = requests.request(method, self.base + path, auth=self.auth, verify=self.verify,
                             json=body, timeout=timeout)
        if r.status_code >= 400:
            try:
                d = r.json()
                msg = d.get("detail") or d.get("message") or r.text
            except ValueError:
                msg = r.text
            raise RuntimeError(f"HTTP {r.status_code}: {msg}".strip())
        return r.json() if r.content else None

    def post(self, path, body=None, timeout=ROUTER_TIMEOUT):
        return self.req("POST", path, body or {}, timeout)

    def get(self, path):
        return self.req("GET", path)

    def put(self, path, body):
        return self.req("PUT", path, body)

    def delete(self, path):
        return self.req("DELETE", path)


def _fire(api, path, label):
    """Run a command that ends in a reboot. A dropped or timed-out reply means it started."""
    try:
        api.post(path, timeout=90)
        return f"{label}: sent"
    except (requests.ConnectionError, requests.Timeout):
        return f"{label}: sent (router dropped the connection, likely rebooting)"
    except RuntimeError as e:
        if "Session closed" in str(e):
            return f"{label}: sent (session closed, likely rebooting)"
        raise


# ---------------------------------------------------------------- backups
# Before every update or firmware upgrade the router saves a binary backup (.backup, for a full
# restore on the same device) and a text export (.rsc, readable). The dashboard copies files named
# fleet-* off the router over SFTP into BACKUP_DIR/<host>/, then deletes them on the router to save
# flash space.
BACKUP_DIR = env("BACKUP_DIR", "/app/backups")
BACKUP_KEEP = int(env("BACKUP_KEEP", "20"))  # backup sets kept per device
BACKUP_PASSWORD = env("BACKUP_PASSWORD", "")
SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


def _ros_quote(v):
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$") + '"'


def _backup_args():
    return f"password={_ros_quote(BACKUP_PASSWORD)}" if BACKUP_PASSWORD else "dont-encrypt=yes"


def _host_dir(host):
    if not SAFE_NAME.match(host):
        raise ValueError("unsafe host name")
    d = os.path.join(BACKUP_DIR, host)
    os.makedirs(d, exist_ok=True)
    return d


def _local_name(host, base):
    """Name a backup by its router: fleet-20261208-1855-pre-update.backup becomes
    820-Mikrotik_fleet-20261208-1855-pre-update.backup, so a downloaded file says where it came from."""
    return base if base.startswith(host + "_") else f"{host}_{base}"


def _rename_old_backups(host, d):
    """One-time rename of backups saved before 1.5.0 (no router name in front)."""
    for f in os.listdir(d):
        if f.startswith("fleet-") and f.endswith((".backup", ".rsc")):
            new = _local_name(host, f)
            if not os.path.exists(os.path.join(d, new)):
                os.replace(os.path.join(d, f), os.path.join(d, new))


def pull_backups(row):
    """Copy fleet-* backup files off the router, then delete them there. Returns names copied."""
    ov = load_overrides().get(row["host"], {})
    api = RouterOS(row["address"], ov)
    files = [f for f in (api.get("/file") or [])
             if posixpath.basename(f.get("name", "")).startswith("fleet-")
             and f.get("name", "").endswith((".backup", ".rsc"))]
    if not files:
        return []
    dest = _host_dir(row["host"])
    copied = []
    t = paramiko.Transport((row["address"], int(ov.get("ssh_port", 22))))
    try:
        t.banner_timeout = t.auth_timeout = ROUTER_TIMEOUT
        t.connect(username=ov.get("user", FLEET_USER), password=ov.get("password", FLEET_PASSWORD))
        sftp = paramiko.SFTPClient.from_transport(t)
        for f in files:
            base = posixpath.basename(f["name"])
            if not SAFE_NAME.match(base):
                continue
            local = _local_name(row["host"], base)
            tmp = os.path.join(dest, "." + local + ".part")
            sftp.get(f["name"], tmp)
            os.replace(tmp, os.path.join(dest, local))
            api.delete(f"/file/{f['.id']}")
            copied.append(local)
    finally:
        t.close()
    prune_backups(row["host"])
    return copied


def prune_backups(host):
    sets = list_backups(host)
    for b in sets[BACKUP_KEEP:]:
        for f in b["files"]:
            try:
                os.remove(os.path.join(BACKUP_DIR, host, f))
            except OSError:
                pass


def list_backups(host):
    """Backup sets for a device, newest first: [{"name", "files": [...], "time", "size"}]."""
    d = os.path.join(BACKUP_DIR, host)
    if not SAFE_NAME.match(host) or not os.path.isdir(d):
        return []
    _rename_old_backups(host, d)
    sets = {}
    for f in os.listdir(d):
        if f.startswith(".") or not f.endswith((".backup", ".rsc")):
            continue
        st = os.stat(os.path.join(d, f))
        b = sets.setdefault(f.rsplit(".", 1)[0], {"files": [], "mtime": 0, "size": 0})
        b["files"].append(f)
        b["mtime"] = max(b["mtime"], st.st_mtime)
        b["size"] += st.st_size
    out = [{"name": k, "files": sorted(v["files"]), "size": v["size"],
            "time": datetime.fromtimestamp(v["mtime"], timezone.utc).isoformat(timespec="seconds")}
           for k, v in sets.items()]
    return sorted(out, key=lambda b: b["time"], reverse=True)


BACKUP_WAIT = int(env("BACKUP_WAIT_SECONDS", "600"))  # how long a backup + export may take
BACKUP_MIN_FREE_MB = float(env("BACKUP_MIN_FREE_MB", "2"))  # floor for one backup + export
UPDATE_MIN_FREE_MB = float(env("UPDATE_MIN_FREE_MB", "20"))  # extra room for a RouterOS download
LOCAL_MIN_FREE_MB = float(env("LOCAL_MIN_FREE_MB", "200"))  # keep this much free on podman
MB = 1024 * 1024
_busy = set()  # hosts with a backup being written: the background copy leaves them alone


def _wait_for_files(api, names, wait):
    """Wait until every file in names exists on the router and its size has stopped changing."""
    end, last = time.time() + wait, None
    while time.time() < end:
        time.sleep(3)
        sizes = {posixpath.basename(f.get("name", "")): f.get("size")
                 for f in (api.get("/file") or [])}
        now = tuple(sizes.get(n) for n in names)
        if None not in now and now == last:
            return
        last = now
    missing = [n for n, sz in zip(names, last or [None] * len(names)) if sz is None]
    raise RuntimeError(f"router did not finish the backup within {wait}s"
                       + (f" (missing: {', '.join(missing)})" if missing else ""))


def _mb(n):
    return f"{n / MB:.1f} MB"


def _files_in_ram(api):
    """True on small-flash models (e.g. hEX S, 16 MB). They show a "flash" directory, and everything
    outside it, such as our backups and a downloaded RouterOS package, is kept in a RAM disk."""
    return any(f.get("name", "").strip("/") == "flash" and f.get("type") in ("disk", "directory")
               for f in (api.get("/file") or []))


def check_space(row, api, for_update=False):
    """Refuse to start when the router or podman is short of space, instead of failing halfway.
    Checks the place the router writes to: free memory if its files live in RAM, else free disk.
    A backup is estimated at 1.5x this router's last one (at least BACKUP_MIN_FREE_MB); an
    update also needs UPDATE_MIN_FREE_MB on the router for the downloaded package."""
    sets = list_backups(row["host"])
    need = max(sets[0]["size"] * 1.5 if sets else 0, BACKUP_MIN_FREE_MB * MB)
    on_router = need + (UPDATE_MIN_FREE_MB * MB if for_update else 0)
    res = api.get("/system/resource") or {}
    in_ram = _files_in_ram(api)
    kind = "memory" if in_ram else "disk"
    field = "memory" if in_ram else "hdd-space"
    try:
        free = int(res.get(f"free-{field}"))
    except (TypeError, ValueError):
        free = None  # unknown: let the router decide
    if free is not None and free < on_router:
        raise RuntimeError(f"not enough {kind} on the router: {_mb(free)} free of "
                           f"{_mb(int(res.get(f'total-{field}') or 0))}, needs about {_mb(on_router)}"
                           f"{' (backup + RouterOS download)' if for_update else ''}. "
                           + ("Reboot the router to free memory" if in_ram
                              else "Remove old files under Files on the router"))
    local = shutil.disk_usage(_host_dir(row["host"])).free
    if local < need + LOCAL_MIN_FREE_MB * MB:
        raise RuntimeError(f"not enough disk on podman for backups: {_mb(local)} free")


def make_backup(row, reason):
    """Save a backup + export on the router and copy both here. Raises if anything fails.

    Both run as a background job on the router (/execute), not as REST commands: RouterOS ends a
    REST command after about 60 s, and an export of a router with big address lists (RTZR's geo and
    FireHOL lists) takes longer than that on a small CPU."""
    api = RouterOS(row["address"], load_overrides().get(row["host"], {}))
    name = f"fleet-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{reason}"
    check_space(row, api, for_update=(reason == "pre-update"))
    _busy.add(row["host"])
    try:
        api.post("/execute", {"script": f"/system backup save name={name} {_backup_args()}; "
                                        f"/export file={name}"}, timeout=30)
        _wait_for_files(api, [name + ".backup", name + ".rsc"], BACKUP_WAIT)
        copied = pull_backups(row)
    finally:
        _busy.discard(row["host"])
    if not any(c == _local_name(row["host"], name + ".backup") for c in copied):
        raise RuntimeError("backup was saved on the router but could not be copied off it")
    return _local_name(row["host"], name)


UPDATE_WAIT = int(env("UPDATE_WAIT_SECONDS", "300"))  # how long to watch the download


def _pkg_update(api, settle=30):
    """/system/package/update, after any running check has finished."""
    st = api.get("/system/package/update") or {}
    end = time.time() + settle
    while "finding out" in (st.get("status") or "").lower() and time.time() < end:
        time.sleep(2)
        st = api.get("/system/package/update") or {}
    return st


def do_update(api, row):
    """Check, download and install the newest RouterOS on the dashboard's channel.

    Before 1.6.1 this posted check-for-updates and install and reported "sent" whatever the
    router answered, so a router on another channel, a failed check or a failed download looked
    like success. Now the router's own answer is checked at each step, and the install runs as a
    background job on the router so a slow download is not cut off with the HTTP request."""
    st = _pkg_update(api, settle=0)
    note = ""
    want = load_overrides().get(row["host"], {}).get("channel")  # only a deliberate override
    if want and st.get("channel") and st["channel"] != want:
        api.post("/system/package/update/set", {"channel": want})
        note = f"; router channel changed from {st['channel']} to {want}"
    api.post("/system/package/update/check-for-updates", timeout=60)
    st = _pkg_update(api)
    installed, latest = st.get("installed-version"), st.get("latest-version")
    status, channel = st.get("status") or "no status", st.get("channel") or want
    if not latest or not installed or not newer(latest, installed):
        raise RuntimeError(f"router found nothing to install on channel {channel}: {status} "
                           f"(installed {installed or '?'}, latest {latest or '?'}){note}")
    label = f"RouterOS update {installed} -> {latest}"
    api.post("/execute", {"script": "/system package update install"}, timeout=30)
    end, last = time.time() + UPDATE_WAIT, status
    while time.time() < end:
        time.sleep(5)
        try:
            st = api.get("/system/package/update") or {}
        except (requests.ConnectionError, requests.Timeout):
            return f"{label}: downloaded, router is rebooting to install{note}"
        except RuntimeError as e:
            if "Session closed" in str(e):
                return f"{label}: downloaded, router is rebooting to install{note}"
            raise
        last = st.get("status") or last
        low = last.lower()
        if "rebooting" in low:
            return f"{label}: {last}{note}"
        if "please reboot" in low:
            return _fire(api, "/system/reboot", f"{label}: downloaded, reboot") + note
        if any(w in low for w in ("error", "fail", "not enough", "could not", "unable")):
            raise RuntimeError(f"{label}: router reported: {last}{note}")
    raise RuntimeError(f"{label}: router did not reboot within {UPDATE_WAIT}s, "
                       f"last router status: {last}{note}")


def do_action(row, action):
    api = RouterOS(row["address"], load_overrides().get(row["host"], {}))
    if action in ("update", "firmware"):
        try:
            make_backup(row, "pre-" + action)
        except Exception as e:
            raise RuntimeError(f"backup failed, nothing was changed: {e}")
    if action == "reboot":
        return _fire(api, "/system/reboot", "reboot")
    if action == "update":
        return do_update(api, row)
    if action == "firmware":
        api.post("/system/routerboard/upgrade")
        return _fire(api, "/system/reboot", "firmware upgrade + reboot")
    raise ValueError("unknown action")


# ---------------------------------------------------------------- scheduling (on the router)
# Each job is a one-time entry in the router's own /system scheduler, so it runs even if the
# tunnel or this container is down at that time. The entry removes itself before it reboots.
SCHED_PREFIX = "fleet-"
SCHED_BACKUP = (':local d [/system clock get date]; :local b ("fleet-" . $d . "-sched-{action}"); '
                '/system backup save name=$b {backup_args}; /export file=$b; :delay 5s; ')
SCHED_SCRIPTS = {
    "update": ('/system scheduler remove [find name="{name}"]; ' + SCHED_BACKUP +
               '/system package update check-for-updates once; :delay 10s; '
               '/system package update install'),
    "firmware": ('/system scheduler remove [find name="{name}"]; ' + SCHED_BACKUP +
                 '/system routerboard upgrade; :delay 5s; /system reboot'),
    "reboot": '/system scheduler remove [find name="{name}"]; /system reboot',
}
SCHED_REFRESH_SECONDS = int(env("SCHED_REFRESH_SECONDS", "300"))
_sched = {}  # zabbix host name -> {"jobs": [...], "tz": str, "error": str|None, "checked": iso}


def _router_for(row):
    return RouterOS(row["address"], load_overrides().get(row["host"], {}))


def read_schedule(row):
    out = {"jobs": [], "tz": None, "error": None, "checked": _now()}
    try:
        api = _router_for(row)
        for e in api.get("/system/scheduler") or []:
            name = e.get("name", "")
            if name.startswith(SCHED_PREFIX):
                out["jobs"].append({
                    "id": e.get(".id"), "action": name[len(SCHED_PREFIX):],
                    "date": e.get("start-date"), "time": e.get("start-time"),
                    "next_run": e.get("next-run"), "disabled": e.get("disabled") == "true",
                })
        clock = api.get("/system/clock") or {}
        out["tz"] = clock.get("time-zone-name")
    except Exception as e:
        out["error"] = str(e)
    _sched[row["host"]] = out
    return out


def read_router_info(row):
    """Channel, installed RouterOS and firmware as the router reports them (no update check)."""
    info = {}
    try:
        api = _router_for(row)
        pu = api.get("/system/package/update") or {}
        info.update(channel=pu.get("channel"), installed=pu.get("installed-version"))
        try:
            rb = api.get("/system/routerboard") or {}
            info.update(firmware=rb.get("current-firmware"), upgrade_firmware=rb.get("upgrade-firmware"))
        except Exception:
            pass  # CHR and x86 have no routerboard
    except Exception as e:
        app.logger.warning("router info for %s failed: %s", row["host"], e)
        return
    _router_info[row["host"]] = {k: v for k, v in info.items() if v}


def _read_and_collect(row):
    read_schedule(row)
    read_router_info(row)
    if row["host"] in _busy:  # a backup is still being written there
        return
    try:
        pull_backups(row)
    except Exception as e:
        _sched.get(row["host"], {})["backup_error"] = str(e)


def refresh_schedules(rows=None):
    if rows is None:
        with _lock:
            rows = [r for r in _rows if r["actions"]]
    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(_read_and_collect, rows))
    if rows:
        refresh()  # show what the routers reported now, not at the next Zabbix read


def _sched_background():
    time.sleep(20)  # let the first Zabbix read finish
    while True:
        try:
            refresh_schedules()
        except Exception as e:
            app.logger.error("schedule refresh failed: %s", e)
        time.sleep(SCHED_REFRESH_SECONDS)


def schedule_job(row, action, date, tm):
    api = _router_for(row)
    name = SCHED_PREFIX + action
    for e in api.get("/system/scheduler") or []:  # one job per action: replace an older one
        if e.get("name") == name:
            api.delete(f"/system/scheduler/{e['.id']}")
    api.put("/system/scheduler", {
        "name": name,
        "start-date": date,
        "start-time": tm,
        "interval": "0s",
        "on-event": SCHED_SCRIPTS[action].format(name=name, action=action, backup_args=_backup_args()),
        "comment": f"mikrotik-fleet {APP_VERSION}, set {_now()}",
    })
    return f"{action} scheduled for {date} {tm} (router time)"


# ---------------------------------------------------------------- routes
@app.get("/")
@require_auth
def index():
    return render_template("index.html", refresh=REFRESH_SECONDS,
                           version=APP_VERSION, commit=GIT_COMMIT, started=STARTED,
                           visitor=request.remote_addr, no_login=no_login_needed(),
                           checks=[(k, v[0]) for k, v in CHECKS.items()])


@app.get("/api/status")
@require_auth
def api_status():
    with _lock:
        rows = [dict(r, last_action=_actions.get(r["host"]), schedule=_sched.get(r["host"]),
                     backups=list_backups(r["host"]))
                for r in _rows]
        return jsonify(updated=_meta["updated"], error=_meta["error"], rows=rows,
                       version=APP_VERSION, commit=GIT_COMMIT)


@app.post("/api/refresh")
@require_auth
def api_refresh():
    refresh()
    return api_status()


@app.post("/api/action/<action>")
@require_auth
def api_action(action):
    if action not in ("reboot", "update", "firmware"):
        return jsonify(error="unknown action"), 400
    names = (request.get_json(silent=True) or {}).get("hosts") or []
    with _lock:
        rows = {r["host"]: r for r in _rows}

    def run(n):
        row = rows.get(n)
        if not row:
            return n, "error: unknown host"
        if not row["actions"]:
            return n, "error: actions disabled for this device"
        _actions[n] = f"{_now()} {action} running (backup first, this can take a few minutes)…"
        try:
            return n, do_action(row, action)
        except Exception as e:
            return n, f"error: {e}"

    results = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for n, msg in ex.map(run, names):
            results[n] = msg
            _actions[n] = f"{_now()} {msg}"
    return jsonify(results)


@app.post("/api/schedule")
@require_auth
def api_schedule():
    d = request.get_json(silent=True) or {}
    action, date, tm = d.get("action"), d.get("date", ""), d.get("time", "")
    if action not in SCHED_SCRIPTS:
        return jsonify(error="unknown action"), 400
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or not re.fullmatch(r"\d{2}:\d{2}(:\d{2})?", tm):
        return jsonify(error="date must be YYYY-MM-DD and time HH:MM"), 400
    if len(tm) == 5:
        tm += ":00"
    with _lock:
        rows = {r["host"]: r for r in _rows}

    def run(n):
        row = rows.get(n)
        if not row or not row["actions"]:
            return n, "error: actions not available for this device"
        try:
            msg = schedule_job(row, action, date, tm)
        except Exception as e:
            msg = f"error: {e}"
        read_schedule(row)
        return n, msg

    results = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for n, msg in ex.map(run, d.get("hosts") or []):
            results[n] = msg
            _actions[n] = f"{_now()} {msg}"
    return jsonify(results)


@app.post("/api/schedule/cancel")
@require_auth
def api_schedule_cancel():
    d = request.get_json(silent=True) or {}
    with _lock:
        row = next((r for r in _rows if r["host"] == d.get("host")), None)
    if not row or not row["actions"]:
        return jsonify(error="unknown device"), 404
    job_id = str(d.get("id", ""))
    if not re.fullmatch(r"\*[0-9A-Fa-f]+", job_id):
        return jsonify(error="bad job id"), 400
    try:
        api = _router_for(row)
        e = api.get(f"/system/scheduler/{job_id}")
        if not (e or {}).get("name", "").startswith(SCHED_PREFIX):
            return jsonify(error="not a mikrotik-fleet job"), 400
        api.delete(f"/system/scheduler/{job_id}")
        msg = f"cancelled scheduled {e['name'][len(SCHED_PREFIX):]}"
    except Exception as ex:
        msg = f"error: {ex}"
    _actions[row["host"]] = f"{_now()} {msg}"
    read_schedule(row)
    return jsonify({row["host"]: msg})


@app.post("/api/backup")
@require_auth
def api_backup():
    names = (request.get_json(silent=True) or {}).get("hosts") or []
    with _lock:
        rows = {r["host"]: r for r in _rows}

    def run(n):
        row = rows.get(n)
        if not row or not row["actions"]:
            return n, "error: backups not available for this device"
        try:
            return n, "backup saved: " + make_backup(row, "manual")
        except Exception as e:
            return n, f"backup error: {e}"

    results = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for n, msg in ex.map(run, names):
            results[n] = msg
            _actions[n] = f"{_now()} {msg}"
    return jsonify(results)


@app.post("/api/check/<name>")
@require_auth
def api_check(name):
    """Read one thing from several routers (see checks.py). Changes nothing, stores nothing."""
    if name not in CHECKS:
        return jsonify(error="unknown check"), 400
    names = (request.get_json(silent=True) or {}).get("hosts") or []
    with _lock:
        rows = {r["host"]: r for r in _rows}

    def run(n):
        row = rows.get(n)
        if not row or not row["actions"]:
            return n, {"error": "checks not available for this device", "entries": []}
        return n, run_check(name, _router_for(row))

    with ThreadPoolExecutor(max_workers=8) as ex:
        results = [dict(res, host=n) for n, res in ex.map(run, names)]
    resp = jsonify(check=name, label=CHECKS[name][0], layout=CHECKS[name][1], results=results)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/backups/<host>/<filename>")
@require_auth
def download_backup(host, filename):
    if not SAFE_NAME.match(host) or not SAFE_NAME.match(filename) or filename.startswith("."):
        abort(404)
    # Say exactly what the file is, so browsers neither guess nor sniff it.
    mimetype = "text/plain" if filename.endswith(".rsc") else "application/octet-stream"
    resp = send_from_directory(os.path.join(BACKUP_DIR, host), filename, as_attachment=True,
                               mimetype=mimetype)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/ca.crt")
def ca_cert():
    """The private CA that signed this dashboard's HTTPS certificate (public, no login needed),
    for importing into Trusted Root Certification Authorities on Windows PCs."""
    cert_dir = os.path.dirname(env("TLS_CERT", "/app/certs/tls.crt"))
    return send_from_directory(cert_dir, "ca.crt", as_attachment=True,
                               mimetype="application/x-x509-ca-cert",
                               download_name="mikrotik-fleet-ca.crt")


@app.get("/version")
def version():
    return jsonify(version=APP_VERSION, commit=GIT_COMMIT, started=STARTED)


@app.get("/healthz")
def healthz():
    return "ok"


STARTED = _now()
threading.Thread(target=_background, daemon=True).start()
threading.Thread(target=_sched_background, daemon=True).start()
