#!/bin/bash
# Update and (re)start mikrotik-fleet. Run on podman as root:  ./deploy.sh
set -euo pipefail
cd "$(dirname "$0")"

git checkout -q main   # always deploy the official copy
git pull --ff-only
export GIT_COMMIT="$(git rev-parse --short HEAD)"
export BUILDAH_FORMAT=docker

[ -f .env ] || { echo "Missing .env (cp .env.example .env and fill it in)"; exit 1; }
[ -f routers.json ] || echo '{}' > routers.json
# Router backups are stored here; the container runs as uid 10001.
mkdir -p backups && chown 10001:10001 backups && chmod 700 backups

./make-cert.sh

# "down" first: "up --build" alone can keep the old container running.
podman compose down
podman compose up -d --build

sleep 3
echo "Deployed version $(cat VERSION) (commit $GIT_COMMIT)"
port="$(sed -n 's/^FLEET_HOST_PORT=//p' .env | tail -1)"
echo "Dashboard: https://$(hostname -I | awk '{print $1}'):${port:-8090}/  (HTTPS since 1.6.0)"
podman exec mikrotik-fleet cat /app/VERSION >/dev/null && echo "Container is running it."
