#!/bin/bash
# HTTPS certificate for mikrotik-fleet. Run by deploy.sh; safe to run again.
#
# Browsers warn about ("insecure download") or block files downloaded over plain HTTP, so the
# dashboard serves HTTPS. Two ways to get a certificate:
#
#  1. Your own CA (e.g. Active Directory Certificate Services): put the server certificate
#     (with the full chain, PEM) in certs/tls.crt and its key in certs/tls.key, and create an
#     empty certs/.external. This script then leaves them alone.
#  2. Otherwise this script makes a small private CA once (ca/fleet-ca.crt, valid 10 years) and
#     a server certificate signed by it. Import ca/fleet-ca.crt once into "Trusted Root
#     Certification Authorities" on each Windows PC (or by GPO). The server certificate is
#     renewed automatically when it nears expiry or the names change, with no new import.
#
# Names in the certificate: TLS_NAMES in .env (comma-separated DNS names and IP addresses),
# default: this host's IP addresses, short name and FQDN.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p certs ca
chmod 700 ca

if [ -f certs/.external ]; then
    if [ -s certs/tls.crt ] && [ -s certs/tls.key ]; then
        echo "Using your own certificate in certs/ ($(openssl x509 -in certs/tls.crt -noout -enddate))"
    else
        echo "WARNING: certs/.external is set but there is no certs/tls.crt + tls.key: serving plain HTTP"
    fi
else
    names="$(sed -n 's/^TLS_NAMES=//p' .env 2>/dev/null | tail -1 | tr -d "\"' ")"
    if [ -z "$names" ]; then
        names="$(hostname -I | tr ' ' '\n' | grep -v ':' | grep . | paste -sd, -),$(hostname -s),$(hostname -f)"
    fi
    san="$(echo "$names" | tr ',' '\n' | grep . | sort -u | while read -r n; do
        if [[ "$n" =~ ^[0-9.]+$ ]]; then echo "IP:$n"; else echo "DNS:$n"; fi
    done | paste -sd, -)"

    if [ ! -s ca/fleet-ca.key ]; then
        echo "Creating private CA ca/fleet-ca.crt (import it once into Trusted Root on Windows PCs)"
        openssl req -x509 -new -newkey rsa:3072 -nodes -sha256 -days 3650 \
            -keyout ca/fleet-ca.key -out ca/fleet-ca.crt \
            -subj "/CN=mikrotik-fleet CA $(hostname -s)" \
            -addext "basicConstraints=critical,CA:true,pathlen:0" \
            -addext "keyUsage=critical,keyCertSign,cRLSign" 2>/dev/null
        chmod 600 ca/fleet-ca.key
        rm -f certs/tls.crt
    fi

    if [ ! -s certs/tls.crt ] || [ "$(cat certs/names 2>/dev/null)" != "$san" ] \
        || ! openssl x509 -in certs/tls.crt -noout -checkend $((30*86400)) >/dev/null; then
        echo "Issuing server certificate for $san"
        openssl req -new -newkey rsa:2048 -nodes -sha256 -keyout certs/tls.key -out certs/tls.csr \
            -subj "/CN=mikrotik-fleet" 2>/dev/null
        openssl x509 -req -in certs/tls.csr -CA ca/fleet-ca.crt -CAkey ca/fleet-ca.key \
            -CAcreateserial -out certs/tls.crt -days 397 -sha256 -extfile <(printf '%s\n' \
            "subjectAltName=$san" "basicConstraints=critical,CA:false" \
            "keyUsage=critical,digitalSignature,keyEncipherment" "extendedKeyUsage=serverAuth") 2>/dev/null
        rm -f certs/tls.csr
        echo "$san" > certs/names
    fi
fi

# The CA certificate (public, no key) is offered at /ca.crt for installing on PCs.
if [ -s ca/fleet-ca.crt ]; then cp ca/fleet-ca.crt certs/ca.crt; fi

# The container runs as uid 10001 and needs to read the key.
chown -R 10001:10001 certs && chmod 700 certs
[ ! -f certs/tls.key ] || chmod 600 certs/tls.key
