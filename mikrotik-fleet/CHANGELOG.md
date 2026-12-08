# Changelog

Version numbers are in `VERSION`. Bump it in every change:
third number for fixes, second for new features, first for big breaking changes.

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
