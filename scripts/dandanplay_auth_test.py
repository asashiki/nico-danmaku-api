import base64
import hashlib
import json
import os
import sys
import time
import urllib.request

APP_ID = os.getenv("DANDANPLAY_APP_ID", "")
APP_SECRET = os.getenv("DANDANPLAY_APP_SECRET", "")
BASE_URL = os.getenv("DANDANPLAY_BASE_URL", "https://api.dandanplay.net").rstrip("/")
MODE = os.getenv("DANDANPLAY_AUTH_MODE", "signature").lower()
PATH = "/api/v2/search/anime"
QUERY = "keyword=%E5%A4%A9%E6%B0%94%E4%B9%8B%E5%AD%90"

headers = {"Accept": "application/json", "User-Agent": "nico-danmaku-api auth-test"}
if APP_ID and APP_SECRET:
    headers["X-AppId"] = APP_ID
    if MODE == "secret":
        headers["X-AppSecret"] = APP_SECRET
    else:
        ts = str(int(time.time()))
        raw = f"{APP_ID}{ts}{PATH.lower()}{APP_SECRET}"
        sig = base64.b64encode(hashlib.sha256(raw.encode()).digest()).decode()
        headers["X-Timestamp"] = ts
        headers["X-Signature"] = sig

req = urllib.request.Request(f"{BASE_URL}{PATH}?{QUERY}", headers=headers)
try:
    with urllib.request.urlopen(req, timeout=12) as resp:
        print("HTTP", resp.status)
        print(resp.read().decode("utf-8")[:1000])
except urllib.error.HTTPError as e:
    print("HTTP", e.code)
    print("X-Error-Message:", e.headers.get("X-Error-Message"))
    print(e.read().decode("utf-8", "ignore")[:1000])
    sys.exit(1)
except Exception as e:
    print("ERROR", repr(e))
    sys.exit(1)
