import os
from pathlib import Path
from dotenv import load_dotenv

APP_VERSION = "0.16.0-minimax-resolver"
ROOT_DIR = Path(__file__).resolve().parents[1]
load_dotenv(ROOT_DIR / ".env")

DATA_DIR = Path(os.getenv("DATA_DIR", str(ROOT_DIR / "data"))).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)

HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "9321"))
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")

# Optional Japanese egress proxy for NicoNico requests only.
# Examples: socks5h://127.0.0.1:7890, http://127.0.0.1:7890
NICO_PROXY_URL = os.getenv("NICO_PROXY_URL", "").strip() or None

SEARCH_CACHE_MINUTES = int(os.getenv("SEARCH_CACHE_MINUTES", "60"))
COMMENT_CACHE_MINUTES = int(os.getenv("COMMENT_CACHE_MINUTES", "360"))
DANMU_OUTPUT_FORMAT = os.getenv("DANMU_OUTPUT_FORMAT", "json").lower()
AUTO_MATCH_MIN_SCORE = float(os.getenv("AUTO_MATCH_MIN_SCORE", "50"))

DB_PATH = DATA_DIR / "nico_danmaku.sqlite3"
REQUEST_LOG_PATH = DATA_DIR / "requests.log"
REQUEST_FILE_LOG_ENABLED = os.getenv("REQUEST_FILE_LOG_ENABLED", "1").lower() not in ("0", "false", "no")
REQUEST_LOG_MAX_BYTES = int(os.getenv("REQUEST_LOG_MAX_BYTES", str(5 * 1024 * 1024)))
MAX_DEBUG_EVENTS = int(os.getenv("MAX_DEBUG_EVENTS", "80"))

TITLE_ALIASES_PATH = DATA_DIR / "title_aliases.json"
BANGUMI_LOOKUP_ENABLED = os.getenv("BANGUMI_LOOKUP_ENABLED", "1").lower() not in ("0", "false", "no")
BANGUMI_CACHE_MINUTES = int(os.getenv("BANGUMI_CACHE_MINUTES", "10080"))
BANGUMI_USER_AGENT = os.getenv("BANGUMI_USER_AGENT", "nico-danmaku-api-local/0.15 (self-hosted)")

# Dandanplay metadata upstream. Optional but recommended after you receive credentials.
DANDANPLAY_PROXY_ENABLED = os.getenv("DANDANPLAY_PROXY_ENABLED", "1").lower() not in ("0", "false", "no")
DANDANPLAY_BASE_URL = os.getenv("DANDANPLAY_BASE_URL", "https://api.dandanplay.net").rstrip("/")
DANDANPLAY_APP_ID = os.getenv("DANDANPLAY_APP_ID", "").strip()
DANDANPLAY_APP_SECRET = os.getenv("DANDANPLAY_APP_SECRET", "").strip()
DANDANPLAY_AUTH_MODE = os.getenv("DANDANPLAY_AUTH_MODE", "signature").strip().lower()  # signature | secret | none
UPSTREAM_TIMEOUT_SECONDS = int(os.getenv("UPSTREAM_TIMEOUT_SECONDS", "12"))

# Protect /admin/* in public deployments. If empty, admin pages are open (local-dev mode).
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "").strip()


# MiniMax AI resolver.  Main metadata/rerank path for v0.16.
MINIMAX_ENABLED = os.getenv("MINIMAX_ENABLED", "1").lower() not in ("0", "false", "no")
MINIMAX_API_KEY = os.getenv("MINIMAX_API_KEY", "").strip()
MINIMAX_BASE_URL = os.getenv("MINIMAX_BASE_URL", "https://api.minimax.io/v1").rstrip("/")
MINIMAX_MODEL = os.getenv("MINIMAX_MODEL", "MiniMax-M2.7-highspeed").strip()
MINIMAX_TIMEOUT_SECONDS = int(os.getenv("MINIMAX_TIMEOUT_SECONDS", "30"))
MINIMAX_MIN_CONFIDENCE = float(os.getenv("MINIMAX_MIN_CONFIDENCE", "0.70"))
MINIMAX_RERANK_ENABLED = os.getenv("MINIMAX_RERANK_ENABLED", "1").lower() not in ("0", "false", "no")
MINIMAX_METADATA_ENABLED = os.getenv("MINIMAX_METADATA_ENABLED", "1").lower() not in ("0", "false", "no")
MINIMAX_CACHE_MINUTES = int(os.getenv("MINIMAX_CACHE_MINUTES", "10080"))
MINIMAX_DEBUG_PROMPT = os.getenv("MINIMAX_DEBUG_PROMPT", "0").lower() not in ("0", "false", "no")
