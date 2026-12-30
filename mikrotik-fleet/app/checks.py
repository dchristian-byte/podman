"""Read-only checks: ask several routers the same question and compare the answers side by side.

Three rules keep this safe:
- Only the menus listed in CHECKS can be read, and only with GET, which RouterOS maps to "print".
  The browser sends the name of a check, never a path or a command.
- Only the fields picked below leave this module. Anything else a router returns is dropped.
- Script and schedule text is never returned, because it can hold passwords (so do the
  dashboard's own scheduled jobs when BACKUP_PASSWORD is set). It is summarised instead.
"""
import re

LOG_LINES = 100  # newest lines shown per router

HIDDEN = "••••"
_SECRET = re.compile(
    r"""([\w-]*(?:pass|secret|psk|pre-shared|token|api-?key|private-?key|community)[\w-]*)\s*[=:]\s*"""
    r"""(?:\\?"(?:[^"\\]|\\.)*(?:"|$)|'[^']*(?:'|$)|[^\s;,\]]+)""", re.I)
_URL_LOGIN = re.compile(r"://\S*@")


def redact(text):
    """Best effort for free text (names, comments, log lines). Scripts are never shown at all."""
    text = _URL_LOGIN.sub(f"://{HIDDEN}@", str(text or ""))
    return _SECRET.sub(lambda m: f"{m.group(1)}={HIDDEN}", text)


def _yes(v):
    return str(v).lower() in ("true", "yes")


def _entry(key, parts, warn=(), off=False):
    """One line in one router's cell. warn = things worth a second look, off = disabled."""
    return {"key": redact(key) or "(no name)", "parts": [redact(p) for p in parts if p],
            "warn": [redact(w) for w in warn if w], "off": bool(off)}


# ---------------------------------------------------------------- script text -> summary
# A literal password in a script: password=x, or :local password "x". Not password=$variable.
_LITERAL = re.compile(
    r"""[\w-]*(?:pass|secret|psk|pre-shared|token|api-?key|private-?key|community)[\w-]*"""
    r"""(?:\s*=\s*|\s+(?=\\?"))(?!\\?"{2}|\$|\\?"\$)\S""", re.I)
_URL = re.compile(r"""\b(?:https?|s?ftp|tftp)://[^\s"';\]]*""", re.I)
_PLAIN_HOST = re.compile(r"[A-Za-z0-9.-]+(?::\d{1,5})?")
_RUNS_SCRIPT = re.compile(r"""(?:/?system[ /]script[ /]run\s+)?"?([\w.-]+)"?;?""")
_DOES = [
    (r"\bfetch\b", "downloads a file"),
    (r"(?:^|[/;{\[\s])import\b", "imports a file (runs it as commands)"),
    (r"\bsystem[ /]+backup[ /]+save\b", "saves a backup"),
    (r"(?:^|[/;{\[\s])export\b", "exports the configuration"),
    (r"\bpackage[ /]+update\b", "checks or installs RouterOS updates"),
    (r"\brouterboard[ /]+upgrade\b", "upgrades firmware"),
    (r"\bsystem[ /]+reboot\b", "reboots the router"),
    (r"\be-mail[ /]+send\b", "sends e-mail"),
    (r"(?:^|[/;{\[\s])user[ /]+(?:add|set|remove|enable|disable|ssh-keys)\b", "changes router users"),
    (r"\bfirewall\b", "touches the firewall"),
]
_DOES = [(re.compile(p, re.I | re.M), t) for p, t in _DOES]


def _url_host(url):
    """Protocol and host only. Paths and logins can hold secrets, so an odd URL is not shown."""
    proto, rest = url.split("://", 1)
    host = re.split(r"[/?#\\]", rest, maxsplit=1)[0]
    if "@" in url or not _PLAIN_HOST.fullmatch(host):
        return f"{proto.lower()} address not shown"
    return f"{proto.lower()}://{host}"


def summarize(source):
    """(parts, warnings) describing what a script does, without quoting any of it."""
    source = source or ""
    does = [t for rx, t in _DOES if rx.search(source)]
    urls = sorted({_url_host(u) for u in _URL.findall(source)})
    parts = does + [f"uses {u}" for u in urls]
    warn = []
    if "downloads a file" in does and "imports a file (runs it as commands)" in does:
        warn.append("downloads and imports: whoever controls the source can run commands here")
    if any(u.startswith("http:") or u.startswith("http address") for u in urls):
        warn.append("uses plain HTTP")
    if _LITERAL.search(source) or any("@" in u for u in _URL.findall(source)):
        warn.append("contains a password or key")
    return parts, warn


# ---------------------------------------------------------------- one reader per check
_TIME = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d")
_LOGGED = re.compile(r"user (.+) logged (in|out) (?:from (\S+) )?via (\S+)")


def _optional(api, path):
    """A second source that may be missing: the check still works without it."""
    try:
        return api.get(path) or []
    except Exception:
        return []


def _logins(api):
    """({user: newest login time}, {user: [open sessions]}).

    A router's own last-logged-in lags: on 7.25.3 it still showed the day before while the user was
    logged in with Winbox. So the open sessions and the log are read as well."""
    newest, active = {}, {}

    def seen(user, when):
        if _TIME.fullmatch(when or ""):
            newest[user] = max(newest.get(user, ""), when)

    for s in _optional(api, "/user/active"):
        user = s.get("name")
        seen(user, s.get("when"))
        src = f" from {s['address']}" if s.get("address") else ""
        active.setdefault(user, []).append(f"logged in now via {s.get('via')}{src}")
    for e in _optional(api, "/log?.proplist=time,topics,message"):
        m = _LOGGED.fullmatch(e.get("message") or "")
        if m and m.group(2) == "in":
            seen(m.group(1), e.get("time"))
    return newest, active


def read_users(api):
    out = []
    newest, active = _logins(api)
    for u in api.get("/user") or []:
        off, src = _yes(u.get("disabled")), u.get("address")
        last = max(u.get("last-logged-in") or "", newest.get(u.get("name"), ""))
        out.append(_entry(
            u.get("name"),
            [f"group {u.get('group')}", f"from {src}" if src else "from any address",
             f"last login {last}" if last else "no login recorded",
             *sorted(set(active.get(u.get("name"), []))), u.get("comment")],
            ["full rights from any address"] if u.get("group") == "full" and not src and not off else [],
            off))
    return out


def read_ssh_keys(api):
    out = []
    for k in api.get("/user/ssh-keys") or []:
        bits = k.get("bits")
        out.append(_entry(k.get("user"), [
            k.get("key-type"), f"{bits} bits" if bits else None,
            k.get("info") or k.get("key-owner") or k.get("comment")]))
    return out


def read_schedules(api):
    out = []
    for s in api.get("/system/scheduler") or []:
        event = (s.get("on-event") or "").strip()
        m = _RUNS_SCRIPT.fullmatch(event)
        parts, warn = ([f"runs script {m.group(1)}"], []) if m else summarize(event)
        interval = s.get("interval")
        out.append(_entry(
            s.get("name"),
            [f"every {interval}" if interval not in (None, "", "0s", "00:00:00") else "no repeat",
             f"next {s['next-run']}" if s.get("next-run") else None,
             f"owner {s['owner']}" if s.get("owner") else None, *parts, s.get("comment")],
            warn, _yes(s.get("disabled"))))
    return out


def read_scripts(api):
    out = []
    for s in api.get("/system/script") or []:
        source = s.get("source") or ""
        parts, warn = summarize(source)
        out.append(_entry(
            s.get("name"),
            [f"{len(source.splitlines())} lines", f"owner {s['owner']}" if s.get("owner") else None,
             f"last run {s['last-started']}" if s.get("last-started") else "no run recorded",
             *parts, s.get("comment")], warn))
    return out


CLEARTEXT = ("telnet", "ftp", "www", "api")


def read_services(api):
    out = []
    for s in api.get("/ip/service") or []:
        # Newer RouterOS also lists open connections and ports of other features as dynamic rows.
        if _yes(s.get("dynamic")) or _yes(s.get("connection")) or s.get("remote"):
            continue
        off = _yes(s.get("disabled"))
        src = s.get("available-from") or s.get("address")  # "address" before the rename
        warn = []
        if not off and not src:
            warn.append("no address limit")
        if not off and s.get("name") in CLEARTEXT:
            warn.append("not encrypted")
        out.append(_entry(s.get("name"), [
            f"port {s.get('port')}", f"from {src}" if src else "from any address"], warn, off))
    return out


def _log_entry(e):
    topics = set((e.get("topics") or "").split(","))
    bad = topics & {"error", "critical", "warning"}
    return _entry(e.get("time"), [e.get("message")], [", ".join(sorted(bad))] if bad else [])


def _read_log(api, keep=lambda e, topics: True):
    rows = [e for e in api.get("/log?.proplist=time,topics,message") or []
            if keep(e, set((e.get("topics") or "").split(",")))]
    return [_log_entry(e) for e in reversed(rows[-LOG_LINES:])]


def read_log(api):
    return _read_log(api)


def read_log_important(api):
    """Without the dashboard's own logins: one every few minutes would push out all the others."""
    def keep(e, topics):
        m = _LOGGED.fullmatch(e.get("message") or "")
        if m and m.group(1) == api.auth[0]:
            return False
        return bool(topics & {"error", "critical", "warning", "account"})
    return _read_log(api, keep)


# name -> (label, layout, reader). "compare" lines routers up by name, "list" shows them as lists.
CHECKS = {
    "users": ("Users", "compare", read_users),
    "ssh-keys": ("SSH keys", "compare", read_ssh_keys),
    "schedules": ("Schedules", "compare", read_schedules),
    "scripts": ("Scripts", "compare", read_scripts),
    "services": ("Services", "compare", read_services),
    "log-important": ("Log: logins, warnings, errors", "list", read_log_important),
    "log": ("Log: everything", "list", read_log),
}


def run_check(name, api):
    try:
        return {"error": None, "entries": CHECKS[name][2](api)}
    except Exception as e:
        return {"error": redact(str(e))[:300], "entries": []}
