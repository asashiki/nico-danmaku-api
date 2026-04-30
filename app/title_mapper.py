import json
import re
import time
from typing import Any, Dict, Optional, Tuple

import requests

from .config import BANGUMI_CACHE_MINUTES, BANGUMI_LOOKUP_ENABLED, BANGUMI_USER_AGENT, DATA_DIR, TITLE_ALIASES_PATH

BANGUMI_CACHE_PATH = DATA_DIR / "bangumi_title_cache.json"


def load_aliases() -> dict[str, Any]:
    if not TITLE_ALIASES_PATH.exists():
        return {}
    try:
        return json.loads(TITLE_ALIASES_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_aliases(aliases: dict[str, Any]) -> None:
    try:
        TITLE_ALIASES_PATH.write_text(json.dumps(aliases, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def load_bangumi_cache() -> dict[str, Any]:
    if not BANGUMI_CACHE_PATH.exists():
        return {}
    try:
        return json.loads(BANGUMI_CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_bangumi_cache(cache: dict[str, Any]) -> None:
    try:
        BANGUMI_CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def normalize_for_lookup(s: str) -> str:
    s = s.strip()
    s = re.sub(r"\[[^\]]+\]|\([^\)]+\)|【[^】]+】", " ", s)
    s = re.sub(r"\.(mkv|mp4|avi|mov|webm|flv)$", "", s, flags=re.I)
    s = re.sub(r"\b(1080p|2160p|720p|web-dl|bdrip|bluray|hevc|h265|h264|aac|chs|cht|jpn)\b", " ", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" -_　")
    return s


def compact_key(s: str) -> str:
    return re.sub(r"\s+", "", s.strip()).replace("！", "!").replace("？", "?").lower()


CN_NUM_MAP = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "七": 7, "八": 8, "九": 9, "十": 10,
}


def _cn_num_to_int(value: str) -> Optional[int]:
    value = str(value or "").strip()
    if value.isdigit():
        return int(value)
    if value in CN_NUM_MAP:
        return CN_NUM_MAP[value]
    if len(value) == 2 and value[0] == "十" and value[1] in CN_NUM_MAP:
        return 10 + CN_NUM_MAP[value[1]]
    if len(value) == 2 and value[0] in CN_NUM_MAP and value[1] == "十":
        return CN_NUM_MAP[value[0]] * 10
    if len(value) == 3 and value[0] in CN_NUM_MAP and value[1] == "十" and value[2] in CN_NUM_MAP:
        return CN_NUM_MAP[value[0]] * 10 + CN_NUM_MAP[value[2]]
    return None


def parse_title_season_episode(text: str) -> Tuple[str, Optional[int], Optional[int]]:
    """Return (title, season, episode), preserving S2/S4 in file names."""
    raw = normalize_for_lookup(text)

    m = re.search(r"(.+?)[ ._-]+[Ss](\d{1,2})[Ee]0*(\d{1,3})(?:\D|$)", raw)
    if m:
        title = m.group(1).strip(" -_　.[]【】()")
        season = int(m.group(2))
        ep = int(m.group(3))
        if 1 <= ep <= 300:
            return title, season, ep

    m = re.search(r"(.+?)(?:第\s*([0-9一二三四五六七八九十]+)\s*[季期]|([0-9一二三四五六七八九十]+)\s*[季期]).*?(?:第\s*)?0*(\d{1,3})\s*[话話集回]", raw, flags=re.I)
    if m:
        title = m.group(1).strip(" -_　.[]【】()")
        season = _cn_num_to_int(m.group(2) or m.group(3) or "")
        ep = int(m.group(4))
        if 1 <= ep <= 300:
            return title, season, ep

    m = re.search(r"(.+?)(?:season\s*(\d{1,2})|([2-9])(?:nd|rd|th)\s*season).*?(?:ep(?:isode)?\.?\s*)?0*(\d{1,3})(?:\D|$)", raw, flags=re.I)
    if m:
        title = m.group(1).strip(" -_　.[]【】()")
        season = int(m.group(2) or m.group(3))
        ep = int(m.group(4))
        if 1 <= ep <= 300:
            return title, season, ep

    patterns = [
        r"(.+?)第\s*0*(\d{1,3})\s*[话話集回]",
        r"(.+?)[\s._-]+(?:第)?0*(\d{1,3})(?:[话話集回])?(?:\D|$)",
    ]
    for p in patterns:
        m = re.search(p, raw)
        if m:
            title = m.group(1).strip(" -_　.[]【】()")
            try:
                ep = int(m.group(2))
            except Exception:
                ep = None
            if ep is not None and 1 <= ep <= 300:
                return title, None, ep
    return raw, None, None



def parse_title_episode(text: str) -> Tuple[str, Optional[int]]:
    title, _season, episode = parse_title_season_episode(text)
    return title, episode

def _entry_to_meta(query_title: str, entry: Any) -> Dict[str, Any]:
    if isinstance(entry, str):
        return {"titleJp": entry, "episodeCount": 0, "type": "tvseries", "aliases": []}
    if isinstance(entry, dict):
        return {
            "titleJp": entry.get("titleJp") or entry.get("title_jp") or entry.get("title") or query_title,
            "episodeCount": int(entry.get("episodeCount") or entry.get("episode_count") or entry.get("eps") or 0),
            "type": entry.get("type") or "tvseries",
            "aliases": entry.get("aliases") or [],
            "imageUrl": entry.get("imageUrl") or entry.get("image_url") or "",
            "summary": entry.get("summary") or "",
            "bangumiId": entry.get("bangumiId") or entry.get("bangumi_id") or entry.get("id"),
        }
    return {"titleJp": query_title, "episodeCount": 0, "type": "tvseries", "aliases": []}


def find_alias_meta(title: str) -> Optional[Dict[str, Any]]:
    aliases = load_aliases()
    if title in aliases:
        return _entry_to_meta(title, aliases[title])
    key = compact_key(title)
    for k, v in aliases.items():
        meta = _entry_to_meta(k, v)
        keys = [k, meta.get("titleJp", ""), *(meta.get("aliases") or [])]
        if any(compact_key(x) == key for x in keys if x):
            return meta
    return None


def score_bangumi_subject(query: str, item: Dict[str, Any]) -> float:
    q = compact_key(query)
    name = str(item.get("name") or "")
    name_cn = str(item.get("name_cn") or "")
    score = 0.0
    if compact_key(name_cn) == q:
        score += 100
    elif q and q in compact_key(name_cn):
        score += 60
    if compact_key(name) == q:
        score += 90
    elif q and q in compact_key(name):
        score += 45
    try:
        rank = int(item.get("rank") or 0)
        if rank > 0:
            score += max(0, 20 - min(rank, 5000) / 250)
    except Exception:
        pass
    try:
        total = int((item.get("rating") or {}).get("total") or 0)
        score += min(20, total / 500)
    except Exception:
        pass
    if int(item.get("type") or 0) == 2:
        score += 20
    return score


def _subject_to_meta(query_title: str, item: Dict[str, Any]) -> Dict[str, Any]:
    title_jp = str(item.get("name") or query_title)
    title_cn = str(item.get("name_cn") or query_title)
    eps = int(item.get("eps") or 0)
    if eps <= 0:
        eps = 1
    images = item.get("images") or {}
    aliases = [title_cn, title_jp]
    for kv in item.get("infobox") or []:
        if not isinstance(kv, dict):
            continue
        key = str(kv.get("key") or "")
        value = kv.get("value")
        if key in ("别名", "中文名", "英文名"):
            if isinstance(value, list):
                for v in value:
                    if isinstance(v, dict) and v.get("v"):
                        aliases.append(str(v["v"]))
                    elif isinstance(v, str):
                        aliases.append(v)
            elif isinstance(value, str):
                aliases.append(value)
    aliases = [x for i, x in enumerate(aliases) if x and x not in aliases[:i]]
    return {
        "titleJp": title_jp,
        "episodeCount": eps,
        "type": "tvseries" if eps != 1 else "movie",
        "aliases": aliases,
        "imageUrl": images.get("common") or images.get("large") or images.get("medium") or "",
        "summary": item.get("summary") or "",
        "bangumiId": item.get("id"),
    }


def search_bangumi(title: str) -> Optional[Dict[str, Any]]:
    if not BANGUMI_LOOKUP_ENABLED:
        return None
    cache = load_bangumi_cache()
    key = compact_key(title)
    cached = cache.get(key)
    if cached and int(time.time()) - int(cached.get("ts") or 0) < BANGUMI_CACHE_MINUTES * 60:
        return cached.get("meta")
    try:
        resp = requests.post(
            "https://api.bgm.tv/v0/search/subjects",
            headers={"User-Agent": BANGUMI_USER_AGENT, "Content-Type": "application/json"},
            json={"keyword": title, "sort": "match", "filter": {"type": [2]}},
            timeout=10,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        items = data.get("data") or []
        if not items:
            return None
        items.sort(key=lambda x: score_bangumi_subject(title, x), reverse=True)
        best = items[0]
        if score_bangumi_subject(title, best) < 40:
            return None
        meta = _subject_to_meta(title, best)
        cache[key] = {"ts": int(time.time()), "meta": meta}
        save_bangumi_cache(cache)
        aliases = load_aliases()
        aliases.setdefault(title, meta)
        save_aliases(aliases)
        return meta
    except Exception:
        return None


def get_anime_meta(title: str) -> Dict[str, Any]:
    meta = find_alias_meta(title)
    if meta:
        return meta
    meta = search_bangumi(title)
    if meta:
        return meta
    return {"titleJp": title, "episodeCount": 0, "type": "tvseries", "aliases": []}


def map_to_japanese(title: str) -> str:
    return get_anime_meta(title).get("titleJp") or title
