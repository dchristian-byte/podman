"""Container health check: works whether the app serves HTTPS or plain HTTP."""
import ssl
import sys
import urllib.request

ctx = ssl._create_unverified_context()  # localhost only; the cert names the host's address
for url in ("https://127.0.0.1:8000/healthz", "http://127.0.0.1:8000/healthz"):
    try:
        urllib.request.urlopen(url, timeout=4, context=ctx if url.startswith("https") else None)
        sys.exit(0)
    except Exception:
        pass
sys.exit(1)
