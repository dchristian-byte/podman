# Changelog

Version numbers are in `VERSION`. Bump it in every change:
third number for fixes, second for new features, first for big breaking changes.

## 1.9.0
- New: `DASHBOARD_NO_LOGIN_FROM` in `.env` lists addresses or networks that can open the dashboard
  without signing in. Everyone else still signs in. Empty by default, so nothing changes until it
  is set. The page footer shows the address the dashboard sees you come from.

## 1.8.1
- Fix: the Users check could show an old last login. It relied on the router's `last-logged-in`,
  which still showed the day before while the user was logged in with Winbox. It now shows the newest
  of that value, the open sessions (`/user/active`) and the logins in the log, and lists who is
  logged in now.
- Fix: the dashboard's own logins filled "Log: logins, warnings, errors" and hid everyone else's.
  They are left out there; "Log: everything" still has them.

## 1.8.0
- New: **read-only checks**. Pick a check (users, SSH keys, schedules, scripts, services, log),
  select routers or leave none selected for all, and see the answers side by side. Things worth a
  second look are marked, e.g. a full-rights user with no address limit, or a script that downloads
  and imports a file.
- Checks only read: fixed menus, GET requests only, nothing is stored. Script and schedule text is
  never sent to the browser because it can hold passwords; a summary is shown instead.
- No `.env` or router changes needed.

## 1.7.1
- Fix: the 1.7.0 disk check refused Update on every router with 16 MB flash (hEX S), and could refuse
  Back up and Firmware too. These models keep files outside the `flash` directory in RAM, so
  backups and the RouterOS download never use the flash the check was measuring. The dashboard
  now checks free memory on routers that have a `flash` directory, and free disk on all others.

## 1.7.0
- Disk check before every backup (manual, before update, before firmware): the router needs
  about 1.5x its last backup free (at least `BACKUP_MIN_FREE_MB`, default 2 MB), plus
  `UPDATE_MIN_FREE_MB` (default 20 MB) before an update for the RouterOS download; podman needs
  `LOCAL_MIN_FREE_MB` (default 200 MB). If not, nothing is started and the row says how much is
  free and how much is needed.
- Manual backups (Back up, Back up selected) are also saved on the PC you click from. In Chrome or
  Edge, pick a folder once with **Backup folder…** (e.g. `G:\My Drive\OSTS\Claude\Mikrotik`): files
  go to `<folder>\backups\<device>\`, and the browser remembers the folder. Without a folder, or
  in other browsers, the two files download normally.

## 1.6.2
- Fix: a router could show "update available" while it was up to date (seen on SP-Mikrotik).
  Every router was compared against the stable feed (`ROUTEROS_CHANNEL`) unless routers.json
  said otherwise, so a router on long-term was flagged for the newer stable release.
  The dashboard now reads each router's own update channel, installed version and firmware over
  REST every 5 minutes and uses those; Zabbix values are only used until the first read.
  `channel` in routers.json still overrides.
- Firmware is flagged against the router's own `upgrade-firmware` instead of the RouterOS version.
  This also brings back the Firmware button where Zabbix's stale RouterOS version matched the
  old firmware and hid the upgrade.
- Update only switches the router's channel when routers.json sets one for it.
- Version strings with extra text (e.g. `7.20.6 (long-term)`) are compared by their number.

## 1.6.1
- Fix: Update (and Back up) failed on routers with a slow export, e.g. RTZR with its big geo
  and FireHOL address lists: "backup failed ... Read timed out (read timeout=60)". The backup
  and export now run as a background job on the router and the dashboard waits for the files
  (up to `BACKUP_WAIT_SECONDS`, default 600) instead of one 60-second REST call. The 5-minute
  background copy leaves a router alone while its backup is being written.
- Update now checks the router's answer at each step instead of reporting "sent" regardless:
  it sets the router's update channel to the dashboard's channel if they differ, reports
  "nothing to install" if the router's own check finds no newer version, runs the install as a
  background job (a slow download is no longer cut off) and watches it until the router
  reboots (`UPDATE_WAIT_SECONDS`, default 300), reporting any download error.
- The row shows "running" while an action is in progress, and the page shows an error instead
  of freezing on "Sending…" if the request fails.

## 1.6.0
- The dashboard is served over **HTTPS** (same port, `https://10.100.7.5:8090/`). Chrome and Edge
  flagged backup downloads as "insecure download" because they came over plain HTTP; the login
  password also no longer crosses the network in clear text.
- `deploy.sh` runs the new `make-cert.sh`: it makes a private CA once and a server certificate
  signed by it, renewed automatically. Import the CA once on each PC (download it from `/ca.crt`).
  Or drop in a certificate from your own CA. See "HTTPS" in the README.
- Backup downloads are sent with an exact Content-Type (`.backup` binary, `.rsc` text), `nosniff`
  and `no-store`.

## 1.5.0
- Backup files now start with the router's name, e.g.
  `820-Mikrotik_fleet-20261208-185500-pre-update.backup`, so a downloaded file shows where it
  came from. Backups already on podman are renamed the same way the first time they are listed.

## 1.4.1
- Temperatures shown in °F by default (`TEMP_UNIT=C` in `.env` switches back).

## 1.4.0
- Every update and firmware upgrade (now or scheduled) first saves a backup on the router:
  a binary `.backup` and a readable `.rsc` export. If the backup fails, nothing is changed.
- "Back up" per device and "Back up selected" for many.
- Backups are copied off the router over SFTP into `./backups/<device>/` on podman, deleted
  on the router afterwards, and listed on each row with download links. `BACKUP_KEEP` sets
  how many are kept per device (default 20). Optional `BACKUP_PASSWORD` encrypts `.backup`.
- Routers need more rights for this; see "Router setup" in the README.

## 1.3.0
- Scheduling: "Schedule…" per device and "Schedule selected…" for many. Pick update, firmware
  or reboot plus a date and time. The job is stored in the router's own /system scheduler, runs
  once in the router's local time, and removes itself. Scheduled jobs show on each row with a
  cancel button, and as a count in the tiles.

## 1.2.0
- Version number and git commit shown at the bottom of the page and at `/version`.
- `deploy.sh`: pull, stop, rebuild and start in one command.

## 1.1.0
- Dark mode: Theme button cycles Auto / Light / Dark, remembered per browser.

## 1.0.0
- First release: Zabbix-fed dashboard with RouterOS update, firmware upgrade and reboot buttons.
