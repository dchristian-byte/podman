# Gunicorn settings, read automatically from the working directory (/app).
# HTTPS is on when a certificate and key are mounted at /app/certs (deploy.sh makes them).
# Browsers warn about, or block, files downloaded over plain HTTP, so backups need HTTPS.
import os

bind = "0.0.0.0:8000"
workers = 1  # on purpose: the background poller and status cache live in-process
threads = 8
timeout = 180

_cert = os.environ.get("TLS_CERT", "/app/certs/tls.crt")
_key = os.environ.get("TLS_KEY", "/app/certs/tls.key")
if os.path.isfile(_cert) and os.path.isfile(_key):
    certfile, keyfile = _cert, _key
