# mikrotik-fleet

Dashboard for MikroTik devices: RouterOS version, latest available version, RouterBOARD firmware,
reachability, uptime, CPU/RAM/disk, sensors and open Zabbix problems, with one-click RouterOS
update, firmware upgrade and reboot.

- **Status** comes from the **Zabbix API** (the "MikroTik ... by SNMP" templates already collect it).
- **Latest RouterOS version** comes from MikroTik's upgrade feed
  (`https://upgrade.mikrotik.com/routeros/NEWESTa7.<channel>`), cached for an hour.
- **Update / Firmware / Reboot** buttons go straight to the router over the RouterOS REST API
  (`www-ssl`) as a limited `fleet` user, at the address of the Zabbix SNMP interface
  (usually the tunnel address) unless `routers.json` overrides it.

Runs as one Podman container, published on host port `FLEET_HOST_PORT` (default 8090).

## Columns

| Column    | Source (Zabbix item key)                                                     |
|-----------|------------------------------------------------------------------------------|
| Device    | Zabbix host name (links to its problems in Zabbix), `system.name`, address   |
| Model     | `system.hw.model`, `system.hw.serialnumber`                                  |
| Version   | Router's own `installed-version` (REST, every 5 min); Zabbix `system.sw.os` until then (SwOS: `system.descr`) |
| Latest    | MikroTik upgrade feed for the router's own update channel (or `channel` in routers.json); orange when newer |
| Firmware  | Router's `current-firmware`, orange when older than its `upgrade-firmware` (Zabbix `system.hw.firmware` until read) |
| Reach     | `icmpping`, `icmppingsec`, `zabbix[host,snmp,available]`                     |
| Uptime    | `system.net.uptime`                                                          |
| Load      | average `system.cpu.util[*]`, `vm.memory.util`, highest `vfs.fs.pused[*]`    |
| Sensors   | every `sensor.*` item (temperature, voltage, PSU, fans)                      |
| Problems  | triggers in PROBLEM state for the host, colored by severity                  |

Which hosts are shown: every enabled host linked to a template whose name contains
`ZABBIX_TEMPLATE_MATCH` (default `mikrotik`), or the hosts in `ZABBIX_HOST_GROUPS` if set.
SwOS switches are shown with their SwOS version; their buttons are disabled (SwOS has no REST API).
CHR has no RouterBOARD firmware, so its Firmware column shows n/a.

## Actions

Every action asks for confirmation first. Select several rows to act on all of them at once.

- **Update**: `/system/package/update/check-for-updates`, then `/system/package/update/install`.
  The router downloads the newest version for its own channel and reboots to install it.
- **Firmware**: `/system/routerboard/upgrade`, then `/system/reboot`. Do this after the RouterOS
  update once Zabbix shows the new version (firmware turns orange).
- **Reboot**: `/system/reboot`.

### Read-only checks

Pick a check, select routers (none selected = all) and press **Run check**. The answers are lined
up side by side, one column per router.

| Check | Reads | Marked for a second look |
|---|---|---|
| Users | `/user`, `/user/active`, logins in `/log` | full rights with no address limit |
| SSH keys | `/user/ssh-keys` | |
| Schedules | `/system/scheduler` | downloads and imports, plain HTTP, password in the text |
| Scripts | `/system/script` | same as schedules |
| Services | `/ip/service` | no address limit, unencrypted service enabled |
| Log | `/log`, newest 100 lines | warnings and errors |

Checks change nothing: the browser sends only the name of a check, and `app/checks.py` maps it to a
fixed menu read with GET. Results are not stored. The text of scripts and schedules can hold
passwords, so it stays on the server and only a summary is shown (what it does, which hosts it
contacts). The last login is the newest of the router's own value (which can lag), its open sessions
and its log. Names, comments and log lines are shown with anything like `password=...` blanked out;
that is best effort, so still treat a log as private. The marks are hints from simple text matching,
not a security audit.

Tests (made-up data, no router needed), from this folder:
`pip install -r app/requirements.txt && python -m unittest discover tests`

### Backups

Every **Update** and **Firmware** (clicked or scheduled) first saves on the router a binary
`.backup` (full restore, same device only) and a text `.rsc` export (readable, secrets hidden).
If the backup fails, the update is not started. **Back up** on a row, or **Back up selected**,
takes one on demand.

The dashboard copies files named `fleet-*` off each router over SFTP into
`/root/podman/mikrotik-fleet/backups/<device>/` on podman and deletes them from the router to
save flash space. On podman each file gets the router's name in front, for example
`820-Mikrotik_fleet-20261208-185500-pre-update.backup`. Backups made by scheduled jobs are collected within 5 minutes. Each row shows
the latest backup with download links, and **all N** lists every kept set. `BACKUP_KEEP` (default
20) sets how many are kept per device. Set `BACKUP_PASSWORD` to encrypt the `.backup` files; you
then need that password to restore. A backup may take up to `BACKUP_WAIT_SECONDS` (default 600)
on the router; routers with large address lists export slowly. Before starting, the dashboard checks
free space on the router (1.5x its last backup, plus `UPDATE_MIN_FREE_MB`, default 20, for an update's
download) and on podman, and stops with a clear message if there is not enough. On models with a
`flash` directory (small flash, e.g. hEX S) it checks free memory instead of free disk, because
RouterOS keeps files outside `flash` in RAM there.

**Update** uses the router's own update channel (or switches it to the `channel` set for that
router in `routers.json`), checks,
and installs only if the router itself sees a newer version. It then watches the download until
the router reboots (`UPDATE_WAIT_SECONDS`, default 300) and shows the router's own error if the
download fails.

**Save backups on your PC:** in Chrome or Edge click **Backup folder…** once and pick a folder,
e.g. `G:\My Drive\OSTS\Claude\Mikrotik`. Every **Back up** you click then also writes its
`.backup` and `.rsc` into `<folder>\backups\<device>\` (Google Drive syncs it from there). The
browser may ask once to allow editing that folder; choose "Allow on every visit". Without a
folder the files download to your Downloads folder. Backups taken before updates or by scheduled
jobs stay on podman only; download them from the row.

To restore: upload the `.backup` to the router (Winbox, Files) and run
`/system backup load name=<file>`, or paste the `.rsc` into a terminal.

### Scheduling

**Schedule…** on a row (or **Schedule selected…** in the toolbar) opens a dialog: pick Update,
Firmware or Reboot, a date and a time. The dashboard writes a one-time entry named
`fleet-update`, `fleet-firmware` or `fleet-reboot` into the router's own `/system scheduler`:

- It runs in the **router's clock and time zone**, so check `/system clock` and NTP on each router.
- It runs even if the tunnel or the dashboard is down at that time.
- It removes itself before rebooting, so it runs once.
- Scheduling the same action again on a router replaces the older job.
- It runs with the `fleet` user's rights, so if a button works now, the scheduled job will too.

Each row lists its scheduled jobs (read from the router every 5 minutes, and right after any
change) with a **cancel** button. The dashboard only lists and cancels entries named `fleet-*`.

Zabbix only shows the new versions after its next poll of the device, so the columns can lag a
few minutes behind an action.

## Files

| File                    | In git | Purpose                                                   |
|-------------------------|--------|-----------------------------------------------------------|
| `compose.yaml`          | yes    | Builds and runs the container                             |
| `Dockerfile`            | yes    | Python 3.13 + Flask + gunicorn                            |
| `app/`                  | yes    | Application                                               |
| `.env.example`          | yes    | Template for `.env` (every setting is explained there)    |
| `routers.example.json`  | yes    | Template for `routers.json`                               |
| `make-cert.sh`          | yes    | Makes the HTTPS certificate (run by `deploy.sh`)          |
| `certs/`, `ca/`         | no     | HTTPS certificate and the private CA; see "HTTPS"         |
| `.env`                  | no     | Port, Zabbix URL and token, router password, login        |
| `routers.json`          | no     | Per-host overrides, keyed by Zabbix host name. Must exist; `{}` is fine |

### routers.json

```json
{
  "routers": {
    "820-Mikrotik":  { "host": "10.11.12.2", "port": 443 },
    "OSTS-Mikrotik": { "channel": "long-term" },
    "SP-swOS":       { "hide": true }
  }
}
```

Keys per host, all optional: `host` (address for the buttons), `port`, `user`, `password`,
`verify_tls`, `channel` (stable / long-term / testing; default is the router's own channel, and Update switches the router to it), `actions: false` (disable buttons),
`hide: true` (leave off the dashboard). Read on every refresh, so no restart needed.

## Sign-in

Everyone signs in with `DASHBOARD_USER` / `DASHBOARD_PASSWORD` from `.env`, except visitors from
the addresses in `DASHBOARD_NO_LOGIN_FROM` (comma-separated addresses and networks, empty by
default). To change it, edit `.env` and run `./deploy.sh`.

- An address listed there gives full use of the dashboard: reboot and update buttons, and the
  backups, which contain passwords. In a whole network that includes every device on it, such as
  phones, cameras and guests, so list single PCs (with fixed addresses) where you can.
- The page footer shows the address the dashboard sees. Check it from a PC outside the list as
  well: if both show the same address, something in between replaces addresses (NAT or a proxy),
  and that address must not be in the list.
- Do not list the address of a router, VPN gateway or reverse proxy that others come through.
- Entries that are not valid, or wider than /8, are ignored and named in `podman logs mikrotik-fleet`.

## Zabbix API token

1. Zabbix: **Users > User groups**: create `fleet-dashboard` with **Read** permission on the host
   groups that hold your MikroTik hosts.
2. **Users > Users**: create user `fleet-dashboard` in that group, role **User role**.
3. **Users > API tokens > Create API token** for that user. Put it in `ZABBIX_TOKEN`.

## Router setup (on each RouterOS device, for the buttons)

```
/user group add name=fleet comment="mikrotik-fleet" \
    policy=read,write,reboot,policy,test,sensitive,ftp,ssh,rest-api,api
/user add name=fleet group=fleet address=10.100.7.5/32 password="CHANGE-ME"

/certificate add name=fleet-https common-name=fleet-https days-valid=3650 \
    key-usage=digital-signature,key-encipherment,tls-server
/certificate sign fleet-https
/ip service set www-ssl certificate=fleet-https address=10.100.7.5/32 disabled=no
/ip service set ssh disabled=no
```

Already have the `fleet` group from an earlier version? Just widen it:
`/user group set fleet policy=read,write,reboot,policy,test,sensitive,ftp,ssh,rest-api,api`

Why each right: `rest-api,api` for the dashboard, `read,write` to read status and create
scheduler jobs, `reboot` for reboots, `policy,test,sensitive` to save a backup, `ftp,ssh` to copy
the backup off over SFTP. That is close to full admin (only `password`, `sniff`, `romon` are
missing), so keep the user locked to `address=10.100.7.5/32` and use a long password.

The SSH service must accept 10.100.7.5. If `/ip service print` shows an `address` list on `ssh`,
add `10.100.7.5/32` to it. If the input chain drops by default, allow TCP 443 and 22 from
10.100.7.5 above that rule, on the tunnel interface too.

## Deploy (on podman, as root)

First time:
```
cd /root && git clone https://github.com/dchristian-byte/podman.git
cd /root/podman/mikrotik-fleet
cp .env.example .env && vi .env
cp routers.example.json routers.json && vi routers.json      # or: echo '{}' > routers.json
ss -ltnp | grep ':8090 '                                       # must print nothing
./deploy.sh
```

Every update after that:
```
cd /root/podman/mikrotik-fleet && ./deploy.sh
```

`deploy.sh` pulls the latest code, runs `podman compose down`, then
`BUILDAH_FORMAT=docker podman compose up -d --build` with the git commit baked in.
The `down` matters: `up --build` alone can leave the old container running.

The running version shows next to the title, in the page footer (with the git commit) and at
`/version`. Compare it with `VERSION` in the repo to confirm an update took effect.

Open `https://10.100.7.5:8090/` (HTTPS since 1.6.0; see "HTTPS" below). If firewalld is on:
`firewall-cmd --add-port=8090/tcp --permanent && firewall-cmd --reload`.

`BUILDAH_FORMAT=docker` keeps the Dockerfile `HEALTHCHECK` (the OCI format drops it).
The container needs outbound HTTPS to the Zabbix server and to upgrade.mikrotik.com.

## HTTPS

Chrome and Edge warn about ("insecure download", "can't be downloaded securely") or block files
downloaded over plain HTTP, so the dashboard serves HTTPS on its usual port. Plain
`http://10.100.7.5:8090/` no longer answers; use `https://`.

`deploy.sh` runs `make-cert.sh`, which on the first run creates:

- `ca/fleet-ca.crt` + `ca/fleet-ca.key`: a private CA for this dashboard, valid 10 years. The key
  never leaves podman and is not mounted into the container.
- `certs/tls.crt` + `certs/tls.key`: the server certificate, signed by that CA, for the names in
  `TLS_NAMES` (`.env`), or by default podman's IP addresses and host names. It is renewed by
  `deploy.sh` 30 days before it expires or whenever `TLS_NAMES` changes.

Both folders are git-ignored. Trust the CA once on each Windows PC, and the browser shows the
dashboard as secure and downloads backups without a warning:

1. Open `https://10.100.7.5:8090/ca.crt` (click through the one-time certificate warning), or
   copy `/root/podman/mikrotik-fleet/ca/fleet-ca.crt` off podman.
2. Double-click the file > **Install Certificate** > **Current User** (or Local Machine for
   everyone on the PC) > **Place all certificates in the following store** > **Trusted Root
   Certification Authorities** > Finish, and accept the prompt.
3. Restart the browser.

For many PCs, push it by GPO instead: Computer Configuration > Policies > Windows Settings >
Security Settings > Public Key Policies > Trusted Root Certification Authorities > Import.
Firefox uses Windows' store when `security.enterprise_roots.enabled` is true (the default on
Windows).

**Using your own CA instead** (e.g. Active Directory Certificate Services): put the server
certificate with its chain (PEM) in `certs/tls.crt`, its unencrypted key in `certs/tls.key`, run
`touch certs/.external`, then `./deploy.sh`. The script then leaves the certificate alone, and
`/ca.crt` is not offered. The certificate must list the address you browse to (e.g.
`IP:10.100.7.5`) under Subject Alternative Names.

To go back to plain HTTP, remove `certs/tls.crt` and `certs/tls.key`, create `certs/.external`
so they are not made again, and redeploy (backups will warn again).
