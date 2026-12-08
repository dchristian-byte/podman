# Changelog

Version numbers are in `VERSION`. Bump it in every change:
third number for fixes, second for new features, first for big breaking changes.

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
