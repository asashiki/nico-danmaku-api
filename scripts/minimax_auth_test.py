import os
import requests
from dotenv import load_dotenv

load_dotenv()
base = os.getenv("MINIMAX_BASE_URL", "https://api.minimax.io/v1").rstrip("/")
key = os.getenv("MINIMAX_API_KEY", "")
model = os.getenv("MINIMAX_MODEL", "MiniMax-M2.7-highspeed")
if not key:
    raise SystemExit("MINIMAX_API_KEY is empty")
r = requests.post(
    f"{base}/chat/completions",
    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    json={
        "model": model,
        "messages": [
            {"role": "system", "content": "Return only JSON."},
            {"role": "user", "content": "{\"ping\":true}"},
        ],
        "temperature": 0.1,
        "max_completion_tokens": 80,
    },
    timeout=30,
)
print("status:", r.status_code)
print(r.text[:1000])
