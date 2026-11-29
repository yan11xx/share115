import os
print("HTTP_PROXY", os.environ.get("HTTP_PROXY"))
print("HTTPS_PROXY", os.environ.get("HTTPS_PROXY"))
try:
    import requests
    r = requests.get("https://webapi.115.com", timeout=12)
    print("STATUS", r.status_code)
except Exception as exc:
    print("ERR", type(exc).__name__, str(exc)[:300])
