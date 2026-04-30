import base64
import hashlib
import json
import time
from typing import Any, Dict, Optional

import requests
from fastapi import Request

from .config import (
    APP_VERSION,
    DANDANPLAY_APP_ID,
    DANDANPLAY_APP_SECRET,
    DANDANPLAY_AUTH_MODE,
    DANDANPLAY_BASE_URL,
    DANDANPLAY_PROXY_ENABLED,
    UPSTREAM_TIMEOUT_SECONDS,
)


SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": f"nico-danmaku-api/{APP_VERSION} dandanplay-metadata-proxy",
    "Accept": "application/json, text/plain, */*",
})

LAST_ERROR: Dict[str, Any] | None = None


def _set_error(stage: str, **kwargs: Any) -> None:
    global LAST_ERROR
    LAST_ERROR = {"stage": stage, **kwargs}


def get_last_error() -> Dict[str, Any] | None:
    return LAST_ERROR


def enabled() -> bool:
    return bool(DANDANPLAY_PROXY_ENABLED and DANDANPLAY_BASE_URL)


def _signature(app_id: str, timestamp: int, path: str, app_secret: str) -> str:
    data = f"{app_id}{timestamp}{path.lower()}{app_secret}"
    digest = hashlib.sha256(data.encode("utf-8")).digest()
    return base64.b64encode(digest).decode("ascii")


def _auth_headers(path: str) -> Dict[str, str]:
    h: Dict[str, str] = {}
    if not DANDANPLAY_APP_ID or not DANDANPLAY_APP_SECRET or DANDANPLAY_AUTH_MODE in ("", "none", "off", "0"):
        return h
    h["X-AppId"] = DANDANPLAY_APP_ID
    if DANDANPLAY_AUTH_MODE == "secret":
        h["X-AppSecret"] = DANDANPLAY_APP_SECRET
    else:
        timestamp = int(time.time())
        h["X-Timestamp"] = str(timestamp)
        h["X-Signature"] = _signature(DANDANPLAY_APP_ID, timestamp, path, DANDANPLAY_APP_SECRET)
    return h


def _headers(path: str, request: Optional[Request] = None) -> Dict[str, str]:
    # Do not forward local Host/Cookie blindly.  Only pass Content-Type and app auth.
    h = {
        "User-Agent": f"nico-danmaku-api/{APP_VERSION} dandanplay-metadata-proxy",
        "Accept": "application/json, text/plain, */*",
    }
    if request:
        ct = request.headers.get("content-type")
        if ct:
            h["Content-Type"] = ct
    h.update(_auth_headers(path))
    return h


def _error_from_response(method: str, path: str, url: str, r: requests.Response) -> None:
    _set_error(
        "http",
        method=method,
        path=path,
        url=url,
        status_code=r.status_code,
        text=r.text[:800],
        x_error_message=r.headers.get("X-Error-Message") or r.headers.get("x-error-message"),
        auth_mode=DANDANPLAY_AUTH_MODE,
        has_app_id=bool(DANDANPLAY_APP_ID),
        has_app_secret=bool(DANDANPLAY_APP_SECRET),
    )


def get_json(path: str, params: Optional[Dict[str, Any]] = None, request: Optional[Request] = None) -> Optional[Dict[str, Any]]:
    global LAST_ERROR
    LAST_ERROR = None
    if not enabled():
        _set_error("disabled", base_url=DANDANPLAY_BASE_URL, enabled=DANDANPLAY_PROXY_ENABLED)
        return None
    url = DANDANPLAY_BASE_URL + path
    try:
        r = SESSION.get(url, params=params or {}, headers=_headers(path, request), timeout=UPSTREAM_TIMEOUT_SECONDS)
        if r.status_code < 200 or r.status_code >= 300:
            _error_from_response("GET", path, url, r)
            return None
        try:
            return r.json()
        except Exception as e:
            _set_error("json", method="GET", path=path, url=url, error=repr(e), text=r.text[:800])
            return None
    except Exception as e:
        _set_error("exception", method="GET", path=path, url=url, error=repr(e))
        return None


async def post_json_from_request(path: str, request: Request, fallback_payload: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    global LAST_ERROR
    LAST_ERROR = None
    if not enabled():
        _set_error("disabled", base_url=DANDANPLAY_BASE_URL, enabled=DANDANPLAY_PROXY_ENABLED)
        return None
    url = DANDANPLAY_BASE_URL + path
    try:
        raw = await request.body()
        if not raw and fallback_payload is not None:
            raw = json.dumps(fallback_payload, ensure_ascii=False).encode("utf-8")
        headers = _headers(path, request)
        headers.setdefault("Content-Type", "application/json")
        r = SESSION.post(url, data=raw, headers=headers, timeout=UPSTREAM_TIMEOUT_SECONDS)
        if r.status_code < 200 or r.status_code >= 300:
            _error_from_response("POST", path, url, r)
            return None
        try:
            return r.json()
        except Exception as e:
            _set_error("json", method="POST", path=path, url=url, error=repr(e), text=r.text[:800])
            return None
    except Exception as e:
        _set_error("exception", method="POST", path=path, url=url, error=repr(e))
        return None


def debug_auth_state() -> Dict[str, Any]:
    return {
        "enabled": enabled(),
        "baseUrl": DANDANPLAY_BASE_URL,
        "authMode": DANDANPLAY_AUTH_MODE,
        "hasAppId": bool(DANDANPLAY_APP_ID),
        "hasAppSecret": bool(DANDANPLAY_APP_SECRET),
        "lastError": LAST_ERROR,
    }
