import hashlib
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import Body, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from . import db, upstream, ai_resolver
from .config import (
    ADMIN_TOKEN,
    APP_VERSION,
    AUTO_MATCH_MIN_SCORE,
    COMMENT_CACHE_MINUTES,
    DANMU_OUTPUT_FORMAT,
    MAX_DEBUG_EVENTS,
    REQUEST_FILE_LOG_ENABLED,
    REQUEST_LOG_MAX_BYTES,
    REQUEST_LOG_PATH,
    SEARCH_CACHE_MINUTES,
    MINIMAX_ENABLED,
    MINIMAX_API_KEY,
    MINIMAX_MODEL,
    MINIMAX_MIN_CONFIDENCE,
)
from .converters import flatten_comments, to_bilibili_xml, to_dandan_json
from .nico import extract_nico_id_from_url_or_text, fetch_comment_json, get_last_nico_search_debug, search_candidates, search_candidates_debug
from .title_mapper import get_anime_meta, map_to_japanese, parse_title_episode, parse_title_season_episode
from .episode_planner import build_episode_plan, detect_season_number

app = FastAPI(title="Nico Danmaku API", version=APP_VERSION)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

SYNTHETIC_EPISODE_BASE = 1000
LAST_ANIME_CONTEXT: Dict[str, Any] = {}
LAST_BANGUMI_RESPONSE: Dict[str, Any] = {}
LAST_SEARCH_RESPONSE: Dict[str, Any] = {}
LAST_MATCH_RESPONSE: Dict[str, Any] = {}
RAW_PLAYER_EVENTS: List[Dict[str, Any]] = []
UPSTREAM_EVENTS: List[Dict[str, Any]] = []
# MAX_DEBUG_EVENTS imported from config.


def _first_present(*values: Any) -> Any:
    for v in values:
        if v is not None and v != "":
            return v
    return None


def _as_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(value)
    except Exception:
        return default


def _get_path(obj: Any, *path: str) -> Any:
    cur = obj
    for key in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def extract_episode_no_from_title(title: str) -> int:
    text = str(title or "")
    patterns = [
        r"第\s*(\d{1,4})\s*[話话集回]",
        r"[Ee][Pp](?:isode)?\.?\s*(\d{1,4})",
        r"[Ee](\d{1,4})",
        r"#\s*(\d{1,4})",
        r"\b(\d{1,4})\s*[話话集回]\b",
    ]
    for pattern in patterns:
        m = re.search(pattern, text)
        if m:
            return _as_int(m.group(1), 0)
    return 0


def stable_anime_id(title_jp: str) -> int:
    digest = hashlib.md5(title_jp.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % 900_000_000 + 10_000_000


def synthetic_episode_id(anime_id: int, episode_no: int) -> int:
    return anime_id * SYNTHETIC_EPISODE_BASE + episode_no


def decode_synthetic_episode_id(episode_id: int) -> Tuple[Optional[int], Optional[int]]:
    if episode_id < 10_000_000 * SYNTHETIC_EPISODE_BASE:
        return None, None
    anime_id = episode_id // SYNTHETIC_EPISODE_BASE
    episode_no = episode_id % SYNTHETIC_EPISODE_BASE
    if episode_no <= 0 or episode_no > 999:
        return None, None
    return anime_id, episode_no


def normalize_title_piece(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()



def _clip_text(value: str, max_len: int = 500) -> str:
    value = str(value)
    if len(value) <= max_len:
        return value
    return value[:max_len] + "...<省略>"


def _redact_debug_value(value: Any, depth: int = 0) -> Any:
    if depth > 5:
        return "<过深，已省略>"
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            key_lower = key.lower()
            if any(x in key_lower for x in ("token", "cookie", "authorization", "password", "session")):
                out[key] = "<已隐藏>"
            elif key_lower in ("path", "filepath", "filename", "file", "file_name") and isinstance(v, str):
                out[key] = v.replace("\\", "/").split("/")[-1]
            else:
                out[key] = _redact_debug_value(v, depth + 1)
        return out
    if isinstance(value, list):
        return [_redact_debug_value(x, depth + 1) for x in value[:60]] + (["<列表过长，已省略>"] if len(value) > 60 else [])
    if isinstance(value, str):
        return _clip_text(value)
    return value


def _compact_payload(payload: Any) -> Any:
    payload = _redact_debug_value(payload)
    if isinstance(payload, dict):
        out = dict(payload)
        if isinstance(out.get("comments"), list):
            out["comments"] = f"<{len(out['comments'])} comments 省略>"
        if isinstance(out.get("commentList"), list):
            out["commentList"] = f"<{len(out['commentList'])} comments 省略>"
        return out
    return payload


def _append_event(buf: List[Dict[str, Any]], event: Dict[str, Any]) -> None:
    event = {"ts": int(time.time()), **event}
    buf.append(event)
    del buf[:-MAX_DEBUG_EVENTS]


def admin_denied(request: Request) -> Optional[JSONResponse]:
    if not ADMIN_TOKEN:
        return None
    supplied = request.headers.get("X-Admin-Token") or request.query_params.get("admin_token") or request.query_params.get("adminToken")
    if supplied == ADMIN_TOKEN:
        return None
    return JSONResponse({"success": False, "errorCode": 401, "errorMessage": "admin token required"}, status_code=401)


def record_player_event(request: Optional[Request], *, route: str, payload: Any = None, note: str = "") -> None:
    if not request:
        return
    _append_event(RAW_PLAYER_EVENTS, {
        "kind": "player_request",
        "route": route,
        "method": request.method,
        "path": request.url.path,
        "query": str(request.url.query),
        "body": _compact_payload(payload),
        "note": note,
    })


def record_upstream_event(*, route: str, path: str, params: Any = None, body: Any = None, response: Any = None, note: str = "") -> None:
    if response is None:
        try:
            err = upstream.get_last_error()
        except Exception:
            err = None
        if err:
            response = {"__upstreamError": err}
    _append_event(UPSTREAM_EVENTS, {
        "kind": "dandanplay_upstream",
        "route": route,
        "path": path,
        "params": _compact_payload(params),
        "body": _compact_payload(body),
        "response": _compact_payload(response),
        "note": note,
    })


def _safe_json_loads(text: str) -> Any:
    try:
        return json.loads(text)
    except Exception:
        return text


def _decode_source_json(row: Optional[Dict[str, Any]]) -> Any:
    if not row:
        return None
    return _safe_json_loads(str(row.get("source_json") or "{}"))


def _episode_debug_summary(episode_id: int, mapping: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not mapping:
        return {"episodeId": episode_id, "status": "没有本地 episodeId 映射"}
    anime_title = str(mapping.get("anime_title") or "")
    episode_no = int(mapping.get("episode_no") or 0)
    title_jp = str(mapping.get("title_jp") or "") or map_to_japanese(anime_title)
    plan = build_episode_plan(mapping, fallback_title=anime_title, fallback_episode=episode_no or None) if anime_title else {}
    return {
        "episodeId": episode_id,
        "animeTitleFromDandanplay": anime_title,
        "episodeTitleFromDandanplay": mapping.get("episode_title"),
        "episodeNoFromDandanplay": episode_no,
        "titleJpUsedForNico": plan.get("searchTitleJp") or title_jp,
        "seasonNumberParsed": plan.get("seasonNumber"),
        "targetEpisodeNumbersForNico": plan.get("targetEpisodeNumbers"),
        "queryTitlesForNico": plan.get("queryTitles"),
        "extraQueriesForNico": plan.get("extraQueries"),
    }


def get_episode_id_from_item(item: Dict[str, Any]) -> int:
    return _as_int(_first_present(item.get("episodeId"), item.get("commentId"), item.get("id")), 0)


def get_anime_id_from_item(item: Dict[str, Any], parent: Optional[Dict[str, Any]] = None) -> int:
    parent = parent or {}
    return _as_int(_first_present(
        item.get("animeId"), item.get("bangumiId"), item.get("subjectId"),
        parent.get("animeId"), parent.get("bangumiId"), parent.get("id"), parent.get("subjectId")
    ), 0)


def get_anime_title_from_item(item: Dict[str, Any], parent: Optional[Dict[str, Any]] = None) -> str:
    parent = parent or {}
    # Prefer a season-specific title over a generic series title. Dandanplay often has
    # both in different fields; losing this is exactly what causes S2/S3 to fall back
    # to S1 on NicoNico.
    candidates = [
        parent.get("animeTitle"), parent.get("bangumiTitle"), parent.get("title"), parent.get("animeName"), parent.get("name"),
        item.get("animeTitle"), item.get("bangumiTitle"), item.get("animeName"), item.get("title"), item.get("name"),
    ]
    candidates = [normalize_title_piece(x) for x in candidates if x]
    if not candidates:
        return ""
    def richness(s: str) -> Tuple[int, int]:
        season = 1 if detect_season_number(s) else 0
        special = 1 if any(k in s for k in ("死灭", "死滅", "回游", "第", "Season", "season", "期", "季", "2nd", "3rd")) else 0
        return (season + special, len(s))
    return sorted(candidates, key=richness, reverse=True)[0]

def get_episode_title_from_item(item: Dict[str, Any]) -> str:
    return normalize_title_piece(_first_present(item.get("episodeTitle"), item.get("title"), item.get("name"), item.get("subTitle")) or "")


def infer_episode_no(item: Dict[str, Any], episode_title: str, index: int = 0) -> int:
    for key in ("episodeNumber", "episodeNo", "episode", "sort", "sortNumber", "number", "episodeIndex"):
        ep = _as_int(item.get(key), 0)
        if ep > 0:
            return ep
    ep = extract_episode_no_from_title(episode_title)
    if ep > 0:
        return ep
    return index if index > 0 else 0


def remember_anime_context(title_query: str = "", title_jp: str = "", episode_count: int = 0, anime_id: int = 0) -> None:
    global LAST_ANIME_CONTEXT
    LAST_ANIME_CONTEXT = {
        "ts": int(time.time()),
        "anime_id": int(anime_id or 0),
        "title_query": title_query,
        "title_jp": title_jp or title_query,
        "episode_count": int(episode_count or 0),
    }


def ensure_anime(title_query: str) -> Dict[str, Any]:
    meta = get_anime_meta(title_query)
    title_jp = str(meta.get("titleJp") or title_query)
    anime_id = _as_int(meta.get("bangumiId"), 0) or stable_anime_id(title_jp)
    anime = db.upsert_anime(
        anime_id=anime_id,
        title_query=title_query,
        title_jp=title_jp,
        episode_count=int(meta.get("episodeCount") or 0),
        type=str(meta.get("type") or "tvseries"),
        image_url=str(meta.get("imageUrl") or ""),
        summary=str(meta.get("summary") or ""),
    )
    remember_anime_context(title_query, title_jp, int(meta.get("episodeCount") or 0), anime_id)
    return anime


def anime_result(anime: Dict[str, Any], *, include_episodes: bool = False) -> Dict[str, Any]:
    episode_count = int(anime.get("episode_count") or 0)
    aid = int(anime["anime_id"])
    title = anime.get("title_query") or anime.get("title_jp") or "NicoNico"
    result = {
        "id": aid,
        "animeId": aid,
        "bangumiId": aid,
        "animeTitle": title,
        "title": title,
        "type": anime.get("type") or "tvseries",
        "typeDescription": "TV动画" if (anime.get("type") or "tvseries") == "tvseries" else "动画",
        "episodeCount": episode_count,
        "episode_count": episode_count,
        "totalEpisodes": episode_count,
        "imageUrl": anime.get("image_url") or "",
        "cover": anime.get("image_url") or "",
        "summary": anime.get("summary") or "",
        "source": "niconico",
    }
    if include_episodes:
        result["episodes"] = [make_placeholder_episode(anime, i) for i in range(1, episode_count + 1)]
    return result


def make_placeholder_episode(anime: Dict[str, Any], episode_no: int) -> Dict[str, Any]:
    eid = synthetic_episode_id(int(anime["anime_id"]), episode_no)
    aid = int(anime["anime_id"])
    title = f"第{episode_no}話"
    return {
        "id": eid,
        "episodeId": eid,
        "commentId": eid,
        "animeId": aid,
        "bangumiId": aid,
        "animeTitle": anime.get("title_query") or anime.get("title_jp"),
        "episodeTitle": title,
        "title": title,
        "episodeNumber": episode_no,
        "episodeNo": episode_no,
        "sort": episode_no,
        "type": "tvseries",
        "shift": 0,
        "source": "niconico",
        "nicoId": None,
        "nicoTitle": None,
        "confidence": 0,
    }


def make_match_result(ep: Dict[str, Any], *, override_episode_id: Optional[int] = None, anime_id: Optional[int] = None) -> Dict[str, Any]:
    episode_no = ep.get("episode_no")
    episode_title = ep.get("episode_title") or (f"第{episode_no}話" if episode_no else "NicoNico")
    eid = int(override_episode_id or ep["id"])
    aid = int(anime_id or ep.get("anime_id") or ep.get("id") or 0)
    return {
        "episodeId": eid,
        "commentId": eid,
        "animeId": aid,
        "bangumiId": aid,
        "animeTitle": ep.get("title_query") or ep.get("title_jp") or ep.get("nico_title") or "NicoNico",
        "episodeTitle": episode_title,
        "episodeNumber": int(episode_no or 0),
        "type": "tvseries",
        "shift": 0,
        "source": "niconico",
        "nicoId": ep.get("nico_id"),
        "nicoTitle": ep.get("nico_title"),
        "confidence": ep.get("confidence", 0),
    }


def store_external_episode_item(item: Dict[str, Any], *, parent: Optional[Dict[str, Any]] = None, index: int = 0) -> Optional[Dict[str, Any]]:
    if not isinstance(item, dict):
        return None
    eid = get_episode_id_from_item(item)
    if not eid:
        return None
    parent = parent if isinstance(parent, dict) else {}
    anime_title = get_anime_title_from_item(item, parent)
    episode_title = get_episode_title_from_item(item)
    episode_no = infer_episode_no(item, episode_title, index=index)
    anime_id = get_anime_id_from_item(item, parent)
    bangumi_id = _as_int(_first_present(item.get("bangumiId"), parent.get("bangumiId"), item.get("animeId"), parent.get("animeId"), parent.get("id")), anime_id)
    title_jp = map_to_japanese(anime_title) if anime_title else ""
    try:
        return db.upsert_external_episode_mapping(
            external_episode_id=eid,
            anime_id=anime_id,
            bangumi_id=bangumi_id,
            anime_title=anime_title,
            episode_title=episode_title,
            episode_no=episode_no,
            title_jp=title_jp,
            source={"item": item, "parent": parent, "index": index},
        )
    except Exception:
        return None


def _payload_parent(payload: Dict[str, Any]) -> Dict[str, Any]:
    for key in ("bangumi", "anime", "subject", "data"):
        value = payload.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _episode_lists_from_payload(payload: Dict[str, Any]) -> List[Tuple[Dict[str, Any], List[Dict[str, Any]]]]:
    result: List[Tuple[Dict[str, Any], List[Dict[str, Any]]]] = []
    parent = _payload_parent(payload)
    for key in ("episodes", "matches", "relateds", "related", "episodeList", "items"):
        value = payload.get(key)
        if isinstance(value, list):
            result.append((parent, [x for x in value if isinstance(x, dict)]))
    for key in ("episodes", "matches", "relateds", "episodeList", "items"):
        value = parent.get(key)
        if isinstance(value, list):
            result.append((parent, [x for x in value if isinstance(x, dict)]))
    for key in ("animes", "results", "bangumis"):
        items = payload.get(key)
        if isinstance(items, list):
            for anime_item in items:
                if not isinstance(anime_item, dict):
                    continue
                eps = anime_item.get("episodes") or anime_item.get("episodeList") or []
                if isinstance(eps, list):
                    result.append((anime_item, [x for x in eps if isinstance(x, dict)]))
    return result


def collect_upstream_episode_mappings(payload: Optional[Dict[str, Any]]) -> int:
    if not isinstance(payload, dict):
        return 0
    count = 0
    for parent, episodes in _episode_lists_from_payload(payload):
        for idx, item in enumerate(episodes, 1):
            if store_external_episode_item(item, parent=parent, index=idx):
                count += 1
    return count


def remember_upstream_bangumi_payload(payload: Optional[Dict[str, Any]]) -> None:
    global LAST_BANGUMI_RESPONSE
    if isinstance(payload, dict):
        LAST_BANGUMI_RESPONSE = payload
        collect_upstream_episode_mappings(payload)
        # Also update a light context from the bangumi itself.
        parent = _payload_parent(payload)
        title = get_anime_title_from_item({}, parent)
        eps = parent.get("episodes") or payload.get("episodes") or []
        episode_count = len(eps) if isinstance(eps, list) else _as_int(parent.get("episodeCount"), 0)
        if title:
            remember_anime_context(title, map_to_japanese(title), episode_count, get_anime_id_from_item({}, parent))


def first_upstream_anime_ids(payload: Optional[Dict[str, Any]], limit: int = 5) -> List[int]:
    ids: List[int] = []
    if not isinstance(payload, dict):
        return ids
    for key in ("animes", "results", "bangumis"):
        items = payload.get(key)
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                aid = _as_int(_first_present(item.get("animeId"), item.get("bangumiId"), item.get("id")), 0)
                if aid and aid not in ids:
                    ids.append(aid)
                if len(ids) >= limit:
                    return ids
    return ids


def prefetch_upstream_bangumis(payload: Optional[Dict[str, Any]], request: Optional[Request] = None, max_count: int = 5) -> None:
    for aid in first_upstream_anime_ids(payload, limit=max_count):
        data = upstream.get_json(f"/api/v2/bangumi/{aid}", request=request)
        if data:
            remember_upstream_bangumi_payload(data)


def is_known_title(title: str) -> bool:
    meta = get_anime_meta(title)
    if int(meta.get("episodeCount") or 0) > 0:
        return True
    mapped = str(meta.get("titleJp") or "")
    return bool(mapped and mapped != title)


def match_nico_by_text(text: str) -> Dict[str, Any]:
    title_query, season_no, episode_no = parse_title_season_episode(text)
    title_jp = map_to_japanese(title_query)
    ai_meta = ai_resolver.resolve_metadata(text, title_query, season_no, episode_no) if (MINIMAX_ENABLED and MINIMAX_API_KEY) else {"enabled": False}
    anime = ensure_anime(title_query)
    if episode_no is None:
        return {
            "isMatched": False,
            "matches": [],
            "candidates": [],
            "animes": [anime_result(anime, include_episodes=True)],
            "parsed": {"title": title_query, "titleJp": title_jp, "season": season_no, "episode": episode_no, "rawText": text, "aiMetadata": ai_meta},
        }

    # Build a pseudo mapping from the player filename so S2E2 / S4E20 is not
    # collapsed into just "title + episode".  This is the main v14 fix.
    pseudo_mapping = {
        "anime_title": title_query,
        "title_jp": title_jp,
        "episode_title": f"S{season_no}E{episode_no}" if season_no else f"第{episode_no}話",
        "episode_no": episode_no,
        "source_json": json.dumps({
            "rawText": text,
            "fileName": text,
            "parsedSeason": season_no,
            "parsedEpisode": episode_no,
        }, ensure_ascii=False),
    }
    plan = ai_resolver.make_search_plan_from_ai(ai_meta, title_jp, episode_no, season_no) or build_episode_plan(pseudo_mapping, fallback_title=title_query, fallback_episode=episode_no)
    return match_nico_by_metadata(
        title_query=title_query,
        title_jp=title_jp,
        episode_no=episode_no,
        episode_title=str(pseudo_mapping["episode_title"]),
        search_plan=plan,
    )


def match_nico_by_metadata(*, title_query: str, title_jp: str, episode_no: int, episode_title: str = "", search_plan: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    title_query = normalize_title_piece(title_query or title_jp)
    title_jp = normalize_title_piece(title_jp or map_to_japanese(title_query))
    search_plan = search_plan or {}

    search_title = normalize_title_piece(search_plan.get("searchTitleJp") or title_jp)
    query_titles = search_plan.get("queryTitles") or [search_title]
    query_episode_numbers = search_plan.get("queryEpisodeNumbers") or [episode_no]
    target_episode_numbers = search_plan.get("targetEpisodeNumbers") or [episode_no]
    weak_episode_numbers = search_plan.get("weakAbsoluteEpisodeCandidates") or []
    context = {
        "requiredTitle": search_plan.get("seriesTitleJp") or search_title,
        "seasonNumber": search_plan.get("seasonNumber"),
        "targetEpisodeNumbers": target_episode_numbers,
        "weakEpisodeNumbers": weak_episode_numbers,
        "seasonEpisode": search_plan.get("seasonEpisode") or episode_no,
        "episodeTitle": episode_title,
    }
    ai_rerank = {"enabled": False, "reason": "not run"}
    # Use the search title as part of the local cache identity so S1E2 and S2E2 do not collide.
    local_cache_title = f"{title_query} | {search_title}"
    existing = db.find_episode(local_cache_title, episode_no)
    if existing:
        return {"isMatched": True, "matches": [make_match_result(existing)], "candidates": [], "parsed": {"title": title_query, "titleJp": search_title, "episode": episode_no, "episodeTitle": episode_title, "searchPlan": search_plan, "aiRerank": ai_rerank}}

    cache_key = f"v16:search:{search_title}:{episode_no}:{json.dumps(target_episode_numbers, ensure_ascii=False)}:{episode_title}:{json.dumps(query_titles, ensure_ascii=False)}"
    cached = db.get_search_cache(cache_key, SEARCH_CACHE_MINUTES * 60)
    if cached is None:
        candidates = search_candidates(
            search_title,
            episode_no,
            limit=20,
            context=context,
            query_titles=query_titles,
            episode_numbers=query_episode_numbers,
            extra_queries=search_plan.get("extraQueries") or [],
        )
        db.set_search_cache(cache_key, candidates)
    else:
        candidates = cached
        print("\n========== NICO SEARCH DEBUG ==========")
        print(f"inputTitleJp: {search_title}")
        print(f"episode: {episode_no}")
        print("source: search_cache")
        for i, c in enumerate(candidates[:10], 1):
            print(f"  {i:02d}. score={c.get('_score')} id={c.get('contentId')} title={c.get('title')} reasons={c.get('_scoreReasons')}")
        print("=======================================\n")
    if not candidates:
        return {"isMatched": False, "matches": [], "candidates": [], "parsed": {"title": title_query, "titleJp": search_title, "episode": episode_no, "episodeTitle": episode_title, "searchPlan": search_plan, "aiRerank": ai_rerank}}
    ai_rerank = ai_resolver.rerank_candidates({
        "titleQuery": title_query,
        "searchTitleJp": search_title,
        "episodeNo": episode_no,
        "episodeTitle": episode_title,
        "searchPlan": search_plan,
    }, candidates)
    selected_id = ai_rerank.get("selectedContentId") if isinstance(ai_rerank, dict) else None
    try:
        ai_conf = float(ai_rerank.get("confidence") or 0) if isinstance(ai_rerank, dict) else 0
    except Exception:
        ai_conf = 0
    if selected_id and ai_conf >= MINIMAX_MIN_CONFIDENCE:
        for c in candidates:
            if str(c.get("contentId")) == str(selected_id):
                c["_score"] = max(float(c.get("_score") or 0), 999 + ai_conf)
                c["_aiSelected"] = True
                c["_aiReason"] = ai_rerank.get("reason")
                candidates = [c] + [x for x in candidates if str(x.get("contentId")) != str(selected_id)]
                break
    best = candidates[0]
    score = float(best.get("_score") or 0)
    # A weak or negative score usually means Nico did not have a reliable official candidate.
    if score < AUTO_MATCH_MIN_SCORE:
        return {"isMatched": False, "matches": [], "candidates": candidates[:10], "parsed": {"title": title_query, "titleJp": search_title, "episode": episode_no, "episodeTitle": episode_title, "searchPlan": search_plan, "aiRerank": ai_rerank}}
    ep = db.upsert_episode(
        title_query=local_cache_title,
        title_jp=search_title,
        episode_no=episode_no,
        nico_id=best["contentId"],
        nico_title=best.get("title", ""),
        episode_title=episode_title or f"第{episode_no}話",
        confidence=score,
        source="v16-minimax-resolver",
        candidate={"best": best, "all": candidates[:10], "searchPlan": search_plan, "aiRerank": ai_rerank},
    )
    return {"isMatched": True, "matches": [make_match_result(ep)], "candidates": candidates[:10], "parsed": {"title": title_query, "titleJp": search_title, "episode": episode_no, "episodeTitle": episode_title, "searchPlan": search_plan, "aiRerank": ai_rerank}}


def hydrate_external_episode_mapping(episode_id: int, request: Optional[Request] = None) -> Optional[Dict[str, Any]]:
    mapping = db.get_external_episode_mapping(int(episode_id))
    if mapping and mapping.get("anime_title") and int(mapping.get("episode_no") or 0) > 0:
        return mapping
    # Ask Dandanplay about this exact episodeId. We only use its metadata/relateds, not its comments.
    params = {"chConvert": "1", "withRelated": "true"}
    payload = upstream.get_json(f"/api/v2/comment/{episode_id}", params=params, request=request)
    record_upstream_event(route="hydrate_episode_from_comment", path=f"/api/v2/comment/{episode_id}", params=params, response=payload, note="用于反查 episodeId 的弹弹play评论接口返回。不会使用中文字幕，只用元数据/relateds。")
    if payload:
        collect_upstream_episode_mappings(payload)
        mapping = db.get_external_episode_mapping(int(episode_id))
        if mapping and mapping.get("anime_title") and int(mapping.get("episode_no") or 0) > 0:
            return mapping
        # Some response shapes put relateds beside comments and may not include the current item.
        # Store a best-effort item if the payload itself exposes anime/episode fields.
        pseudo = {
            "episodeId": episode_id,
            "animeTitle": _first_present(payload.get("animeTitle"), payload.get("bangumiTitle"), _get_path(payload, "bangumi", "animeTitle"), _get_path(payload, "bangumi", "title")),
            "episodeTitle": _first_present(payload.get("episodeTitle"), payload.get("title")),
            "episodeNumber": _first_present(payload.get("episodeNumber"), payload.get("episodeNo")),
        }
        if pseudo.get("animeTitle"):
            store_external_episode_item(pseudo, parent=_payload_parent(payload), index=0)
            mapping = db.get_external_episode_mapping(int(episode_id))
            if mapping and mapping.get("anime_title") and int(mapping.get("episode_no") or 0) > 0:
                return mapping
    return mapping


def resolve_synthetic_episode(episode_id: int) -> Optional[Dict[str, Any]]:
    anime_id, episode_no = decode_synthetic_episode_id(episode_id)
    if anime_id is None or episode_no is None:
        return None
    anime = db.get_anime_by_id(anime_id)
    if not anime:
        return None
    title_query = anime.get("title_query") or anime.get("title_jp") or ""
    title_jp = anime.get("title_jp") or map_to_japanese(title_query)
    result = match_nico_by_metadata(title_query=title_query, title_jp=title_jp, episode_no=episode_no)
    if not result.get("matches"):
        return None
    return db.get_episode_by_id(result["matches"][0]["episodeId"])


def resolve_external_episode_id(episode_id: int, request: Optional[Request] = None) -> Optional[Dict[str, Any]]:
    mapping = hydrate_external_episode_mapping(episode_id, request=request)
    if mapping and mapping.get("anime_title") and int(mapping.get("episode_no") or 0) > 0:
        anime_title = str(mapping.get("anime_title") or "")
        episode_no = int(mapping.get("episode_no") or 0)
        episode_title = str(mapping.get("episode_title") or "")
        title_jp = str(mapping.get("title_jp") or "") or map_to_japanese(anime_title)
        plan = build_episode_plan(mapping, fallback_title=anime_title, fallback_episode=episode_no)
        result = match_nico_by_metadata(title_query=anime_title, title_jp=title_jp, episode_no=episode_no, episode_title=episode_title, search_plan=plan)
        if result.get("matches"):
            return db.get_episode_by_id(result["matches"][0]["episodeId"])
        return None

    # Final fallback inherited from v7, but heavily restricted. Use only recent single-series context.
    ctx = LAST_ANIME_CONTEXT or {}
    if ctx and int(time.time()) - int(ctx.get("ts") or 0) <= 30 * 60:
        episode_count = int(ctx.get("episode_count") or 0)
        episode_no = int(episode_id) % 1000 or int(episode_id) % 100
        if episode_count and 1 <= episode_no <= episode_count:
            title = ctx.get("title_jp") or ctx.get("title_query")
            if title:
                result = match_nico_by_metadata(title_query=ctx.get("title_query") or title, title_jp=title, episode_no=episode_no)
                if result.get("matches"):
                    return db.get_episode_by_id(result["matches"][0]["episodeId"])
    return None


def get_comment_payload_for_nico_id(nico_id: str) -> Dict[str, Any]:
    cached = db.get_comment_cache(nico_id, COMMENT_CACHE_MINUTES * 60)
    if cached:
        return {"xml": cached["xml"], "json": json.loads(cached["json_output"]), "count": cached["comment_count"], "videoDuration": cached.get("video_duration", 0), "cached": True}
    raw = fetch_comment_json(nico_id)
    comments = flatten_comments(raw)
    json_output = to_dandan_json(comments)
    xml = to_bilibili_xml(comments)
    db.set_comment_cache(nico_id=nico_id, raw_json=raw, xml=xml, json_output=json_output, comment_count=len(json_output.get("comments", [])), video_duration=0)
    return {"xml": xml, "json": json_output, "count": len(json_output.get("comments", [])), "videoDuration": 0, "cached": False}


def output_comment(payload: Dict[str, Any], fmt: Optional[str]):
    fmt = (fmt or DANMU_OUTPUT_FORMAT or "json").lower()
    if fmt == "xml":
        return Response(payload["xml"], media_type="application/xml; charset=utf-8")
    data = dict(payload["json"])
    data.setdefault("relateds", [])
    return JSONResponse(data)


def ok(data: Dict[str, Any]) -> JSONResponse:
    return JSONResponse({"success": True, **data})


def fail(message: str, status_code: int = 200) -> JSONResponse:
    return JSONResponse({"success": False, "errorCode": 1, "errorMessage": message}, status_code=status_code)


@app.on_event("startup")
def startup() -> None:
    db.init_db()


@app.middleware("http")
async def log_requests(request: Request, call_next):
    started = time.time()
    if "/admin/" in request.url.path:
        denied = admin_denied(request)
        if denied is not None:
            return denied
    response = await call_next(request)
    elapsed = int((time.time() - started) * 1000)
    line = {"ts": int(time.time()), "method": request.method, "path": request.url.path, "query": str(request.url.query), "status": response.status_code, "elapsed_ms": elapsed}
    if REQUEST_FILE_LOG_ENABLED:
        try:
            if REQUEST_LOG_PATH.exists() and REQUEST_LOG_PATH.stat().st_size > REQUEST_LOG_MAX_BYTES:
                REQUEST_LOG_PATH.replace(REQUEST_LOG_PATH.with_suffix(".log.1"))
            with REQUEST_LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
        except Exception:
            pass
    return response


@app.get("/")
@app.get("/{token}")
def root(token: Optional[str] = None):
    return {"name": "nico-danmaku-api", "version": APP_VERSION, "message": "MiniMax-assisted NicoNico Japanese comment API"}


@app.get("/health")
@app.get("/{token}/health")
def health(token: Optional[str] = None):
    return {"success": True, "status": "ok"}


@app.get("/favicon.ico")
def favicon():
    return Response(status_code=204)


@app.get("/api/logs")
@app.get("/{token}/api/logs")
def logs(token: Optional[str] = None, limit: int = 120):
    if not REQUEST_LOG_PATH.exists():
        return {"success": True, "logs": []}
    lines = REQUEST_LOG_PATH.read_text(encoding="utf-8", errors="ignore").splitlines()[-limit:]
    return {"success": True, "logs": lines}


@app.post("/api/v2/match")
@app.post("/{token}/api/v2/match")
async def match(request: Request, token: Optional[str] = None, payload: Dict[str, Any] = Body(default={})):
    global LAST_MATCH_RESPONSE
    record_player_event(request, route="match", payload=payload, note="播放器自动匹配请求。重点看 body 里有没有 fileName/title/hash/duration。")
    try:
        upstream_payload = await upstream.post_json_from_request("/api/v2/match", request, payload)
        record_upstream_event(route="match", path="/api/v2/match", body=payload, response=upstream_payload, note="弹弹play官方 /match 原始返回。重点看 matches 里的 animeTitle/episodeTitle/episodeId。")
        if upstream_payload:
            LAST_MATCH_RESPONSE = upstream_payload
            collect_upstream_episode_mappings(upstream_payload)
            return JSONResponse(upstream_payload)
    except Exception:
        pass
    text = ""
    if isinstance(payload, dict):
        for key in ("fileName", "filename", "file", "path", "title", "animeTitle", "keyword"):
            if payload.get(key):
                text = str(payload[key])
                break
    text = text or request.query_params.get("fileName") or request.query_params.get("keyword") or ""
    if not text:
        return fail("missing fileName/keyword")
    try:
        return ok(match_nico_by_text(text))
    except Exception as e:
        return fail(str(e))


@app.get("/api/v2/search/anime")
@app.get("/{token}/api/v2/search/anime")
def search_anime(keyword: str = Query(...), token: Optional[str] = None, request: Request = None):
    global LAST_SEARCH_RESPONSE
    record_player_event(request, route="search_anime", payload={"keyword": keyword}, note="播放器搜索番剧。重点看 keyword 是否含季数/副标题。")
    try:
        upstream_payload = upstream.get_json("/api/v2/search/anime", params={"keyword": keyword}, request=request)
        record_upstream_event(route="search_anime", path="/api/v2/search/anime", params={"keyword": keyword}, response=upstream_payload, note="弹弹play官方番剧搜索原始返回。重点看 animes 里是否有多季候选。")
        if upstream_payload is not None:
            LAST_SEARCH_RESPONSE = upstream_payload
            collect_upstream_episode_mappings(upstream_payload)
            prefetch_upstream_bangumis(upstream_payload, request=request, max_count=5)
            return JSONResponse(upstream_payload)

        title_query, _episode_no = parse_title_episode(keyword)
        if not is_known_title(title_query):
            return ok({"animes": [], "results": []})
        anime = ensure_anime(title_query)
        item = anime_result(anime, include_episodes=True)
        return ok({"animes": [item], "results": [item]})
    except Exception as e:
        return fail(str(e))


@app.get("/api/v2/bangumi/")
@app.get("/{token}/api/v2/bangumi/")
def bangumi_empty(token: Optional[str] = None, request: Request = None):
    record_player_event(request, route="bangumi_empty", payload=None, note="播放器请求了空 bangumiId；这通常解释了为什么自定义源点开封面是空的。")
    # Some players lose the id when clicking a custom source. Return the latest real upstream bangumi detail.
    if LAST_BANGUMI_RESPONSE:
        return JSONResponse(LAST_BANGUMI_RESPONSE)
    return ok({"bangumi": None, "anime": None, "episodes": []})


@app.get("/api/v2/bangumi/{anime_id}")
@app.get("/{token}/api/v2/bangumi/{anime_id}")
def bangumi_detail(anime_id: int, token: Optional[str] = None, request: Request = None):
    record_player_event(request, route="bangumi_detail", payload={"anime_id": anime_id}, note="播放器请求番剧详情/集数列表。")
    upstream_payload = upstream.get_json(f"/api/v2/bangumi/{anime_id}", request=request)
    record_upstream_event(route="bangumi_detail", path=f"/api/v2/bangumi/{anime_id}", response=upstream_payload, note="弹弹play官方番剧详情。这里最重要：episodes 里每个 episodeId 对应哪一季哪一集。")
    if upstream_payload is not None:
        remember_upstream_bangumi_payload(upstream_payload)
        return JSONResponse(upstream_payload)
    anime = db.get_anime_by_id(anime_id)
    if not anime:
        return fail(f"anime not found: {anime_id}")
    episode_count = int(anime.get("episode_count") or 0)
    episodes = [make_placeholder_episode(anime, i) for i in range(1, episode_count + 1)]
    result = anime_result(anime)
    result["episodes"] = episodes
    return ok({"anime": result, "episodes": episodes, "bangumi": result})


@app.get("/api/v2/search/episodes")
@app.get("/{token}/api/v2/search/episodes")
def search_episodes(keyword: Optional[str] = None, anime: Optional[str] = None, animeId: Optional[int] = None, anime_id: Optional[int] = None, bangumiId: Optional[int] = None, episode: Optional[int] = None, token: Optional[str] = None, request: Request = None):
    try:
        params: Dict[str, Any] = {}
        for k, v in {"keyword": keyword, "anime": anime, "animeId": animeId, "anime_id": anime_id, "bangumiId": bangumiId, "episode": episode}.items():
            if v is not None:
                params[k] = v
        record_player_event(request, route="search_episodes", payload=params, note="播放器搜索具体集数。")
        upstream_payload = upstream.get_json("/api/v2/search/episodes", params=params, request=request)
        record_upstream_event(route="search_episodes", path="/api/v2/search/episodes", params=params, response=upstream_payload, note="弹弹play官方集数搜索原始返回。")
        if upstream_payload is not None:
            collect_upstream_episode_mappings(upstream_payload)
            return JSONResponse(upstream_payload)
        text = keyword or anime or ""
        if not text:
            return fail("missing keyword/anime/animeId")
        result = match_nico_by_text(text)
        return ok({"episodes": result.get("matches", []), "matches": result.get("matches", []), "parsed": result.get("parsed")})
    except Exception as e:
        return fail(str(e))


@app.get("/api/v2/comment/nico/{nico_id}")
@app.get("/{token}/api/v2/comment/nico/{nico_id}")
def comment_by_nico_id(nico_id: str, token: Optional[str] = None, format: Optional[str] = None):
    try:
        if not db.get_episode_by_nico_id(nico_id):
            db.upsert_episode(title_query=nico_id, title_jp=nico_id, episode_no=None, nico_id=nico_id, nico_title=nico_id, confidence=100, source="manual-url")
        return output_comment(get_comment_payload_for_nico_id(nico_id), format)
    except Exception as e:
        return fail(str(e))


@app.get("/api/v2/comment/{episode_id}")
@app.get("/{token}/api/v2/comment/{episode_id}")
@app.get("/api/v2/extcomment/{episode_id}")
@app.get("/{token}/api/v2/extcomment/{episode_id}")
def comment_by_episode_id(episode_id: int, request: Request, token: Optional[str] = None, format: Optional[str] = None, duration: Optional[bool] = None, withRelated: Optional[bool] = None, chConvert: Optional[int] = None):
    record_player_event(request, route="comment", payload={"episode_id": episode_id, "format": format, "duration": duration, "withRelated": withRelated, "chConvert": chConvert}, note="播放器请求最终弹幕。这个 episodeId 是后续所有匹配的核心。")
    try:
        ep = db.get_episode_by_id(episode_id)
        if not ep:
            ep = resolve_synthetic_episode(episode_id)
        if not ep:
            ep = resolve_external_episode_id(episode_id, request=request)
        if not ep:
            return JSONResponse({"success": True, "count": 0, "comments": [], "relateds": []})
        return output_comment(get_comment_payload_for_nico_id(ep["nico_id"]), format)
    except Exception as e:
        return fail(str(e))


@app.get("/api/v2/comment")
@app.get("/{token}/api/v2/comment")
@app.get("/api/v2/extcomment")
@app.get("/{token}/api/v2/extcomment")
def comment_by_url(token: Optional[str] = None, url: Optional[str] = None, q: Optional[str] = None, keyword: Optional[str] = None, format: Optional[str] = None):
    try:
        value = url or q or keyword or ""
        nico_id = extract_nico_id_from_url_or_text(value)
        if not nico_id and value:
            result = match_nico_by_text(value)
            if result.get("matches"):
                ep_id = result["matches"][0]["episodeId"]
                ep = db.get_episode_by_id(ep_id) or resolve_synthetic_episode(ep_id)
                nico_id = ep["nico_id"] if ep else None
        if not nico_id:
            return fail("missing or invalid url/q/keyword")
        if not db.get_episode_by_nico_id(nico_id):
            db.upsert_episode(title_query=value or nico_id, title_jp=value or nico_id, episode_no=None, nico_id=nico_id, nico_title=nico_id, confidence=100, source="manual-url")
        return output_comment(get_comment_payload_for_nico_id(nico_id), format)
    except Exception as e:
        return fail(str(e))


@app.get("/admin/debug/raw")
@app.get("/{token}/admin/debug/raw")
def admin_debug_raw(token: Optional[str] = None, limit: int = 30):
    return ok({
        "playerRequests": RAW_PLAYER_EVENTS[-limit:],
        "howToRead": [
            "先看 route=match/comment/search_anime。",
            "match.body 里如果有 fileName/title/hash/duration，就说明播放器给了这些原始信息。",
            "comment.body.episode_id 是播放器最后要弹幕的 episodeId。"
        ]
    })


@app.get("/admin/debug/upstream")
@app.get("/{token}/admin/debug/upstream")
def admin_debug_upstream(token: Optional[str] = None, limit: int = 20):
    return ok({
        "upstreamEvents": UPSTREAM_EVENTS[-limit:],
        "howToRead": [
            "看 route=match 的 response.matches：弹弹play官方到底匹配到了哪部、哪一集。",
            "看 route=bangumi_detail 的 response.episodes：episodeId 对应的完整集数列表。",
            "如果官方返回有正确季度但 internal 后续丢了，就是我们解析问题；如果官方也错，就是自动匹配上游已经错。"
        ]
    })


@app.get("/admin/debug/simple/{episode_id}")
@app.get("/{token}/admin/debug/simple/{episode_id}")
def admin_debug_simple_episode(episode_id: int, request: Request, token: Optional[str] = None):
    mapping_before = db.get_external_episode_mapping(episode_id)
    mapping = hydrate_external_episode_mapping(episode_id, request=request)
    source = _decode_source_json(mapping)
    summary = _episode_debug_summary(episode_id, mapping)
    nico_debug = None
    if mapping and mapping.get("anime_title") and int(mapping.get("episode_no") or 0) > 0:
        anime_title = str(mapping.get("anime_title") or "")
        episode_no = int(mapping.get("episode_no") or 0)
        episode_title = str(mapping.get("episode_title") or "")
        title_jp = str(mapping.get("title_jp") or "") or map_to_japanese(anime_title)
        plan = build_episode_plan(mapping, fallback_title=anime_title, fallback_episode=episode_no)
        nico_debug = search_candidates_debug(
            plan.get("searchTitleJp") or title_jp,
            episode_no,
            limit=12,
            print_debug=False,
            context={
                "requiredTitle": plan.get("seriesTitleJp") or plan.get("searchTitleJp") or title_jp,
                "seasonNumber": plan.get("seasonNumber"),
                "targetEpisodeNumbers": plan.get("targetEpisodeNumbers") or [episode_no],
                "weakEpisodeNumbers": plan.get("weakAbsoluteEpisodeCandidates") or [],
                "seasonEpisode": episode_no,
                "episodeTitle": episode_title,
            },
            query_titles=plan.get("queryTitles") or [plan.get("searchTitleJp") or title_jp],
            episode_numbers=plan.get("queryEpisodeNumbers") or [episode_no],
            extra_queries=plan.get("extraQueries") or [],
        )
    return ok({
        "episodeId": episode_id,
        "step1_mappingBeforeHydrate": mapping_before,
        "step2_mappingAfterHydrate": mapping,
        "step3_easySummary": summary,
        "step4_rawDandanplaySourceForThisEpisode": source,
        "step5_nicoSearchChosen": (nico_debug or {}).get("chosen"),
        "step6_nicoTopCandidates": (nico_debug or {}).get("candidates", [])[:8] if nico_debug else [],
        "step7_nicoQueries": (nico_debug or {}).get("queries", []) if nico_debug else [],
        "howToRead": [
            "先看 step3_easySummary：animeTitleFromDandanplay 是不是你点开的那一季。",
            "再看 titleJpUsedForNico/queryTitlesForNico：发去 Nico 的日文标题是否正确。",
            "最后看 step5/6：如果前面都对但 chosen 错，就是 Nico 候选排序问题。",
            "如果 step3 里已经是错误季数，就是播放器/弹弹play元数据或我们的保存解析阶段出问题。"
        ]
    })


@app.get("/admin/episode/{episode_id}")
@app.get("/{token}/admin/episode/{episode_id}")
def admin_episode(episode_id: int, token: Optional[str] = None):
    mapping = db.get_external_episode_mapping(episode_id)
    ep = db.get_episode_by_id(episode_id)
    nico_ep = None
    if mapping and mapping.get("anime_title") and int(mapping.get("episode_no") or 0) > 0:
        title_jp = mapping.get("title_jp") or map_to_japanese(mapping.get("anime_title") or "")
        cached = db.find_episode(mapping.get("anime_title") or "", int(mapping.get("episode_no") or 0))
        nico_ep = cached
        return ok({"externalEpisode": mapping, "localEpisode": ep, "resolvedNicoEpisode": nico_ep, "wouldSearch": {"titleQuery": mapping.get("anime_title"), "titleJp": title_jp, "episodeNo": mapping.get("episode_no"), "episodeTitle": mapping.get("episode_title")}})
    return ok({"externalEpisode": mapping, "localEpisode": ep, "resolvedNicoEpisode": nico_ep})


@app.get("/admin/debug/last")
@app.get("/{token}/admin/debug/last")
def admin_debug_last(token: Optional[str] = None):
    return ok({"lastNicoSearch": get_last_nico_search_debug(), "lastAiResolver": ai_resolver.get_last_ai_debug()})


@app.get("/admin/debug/ai")
@app.get("/{token}/admin/debug/ai")
def admin_debug_ai(token: Optional[str] = None):
    return ok({"minimaxEnabled": bool(MINIMAX_ENABLED and MINIMAX_API_KEY), "model": MINIMAX_MODEL, "minConfidence": MINIMAX_MIN_CONFIDENCE, "lastAiResolver": ai_resolver.get_last_ai_debug()})


@app.get("/admin/debug/search")
@app.get("/{token}/admin/debug/search")
def admin_debug_search(title: str, episode: Optional[int] = None, token: Optional[str] = None, limit: int = 20):
    title_jp = map_to_japanese(title)
    debug = search_candidates_debug(title_jp, episode, limit=limit, print_debug=True)
    return ok({
        "input": {"title": title, "titleJp": title_jp, "episode": episode},
        "nicoSearch": debug,
    })


@app.get("/admin/debug/episode/{episode_id}")
@app.get("/{token}/admin/debug/episode/{episode_id}")
def admin_debug_episode(episode_id: int, request: Request, token: Optional[str] = None, limit: int = 20):
    mapping_before = db.get_external_episode_mapping(episode_id)
    local_ep_before = db.get_episode_by_id(episode_id)
    mapping = hydrate_external_episode_mapping(episode_id, request=request)
    debug = None
    would_search = None
    cached_local_match = None
    if mapping and mapping.get("anime_title") and int(mapping.get("episode_no") or 0) > 0:
        anime_title = str(mapping.get("anime_title") or "")
        episode_no = int(mapping.get("episode_no") or 0)
        episode_title = str(mapping.get("episode_title") or "")
        title_jp = str(mapping.get("title_jp") or "") or map_to_japanese(anime_title)
        plan = build_episode_plan(mapping, fallback_title=anime_title, fallback_episode=episode_no)
        cached_local_match = db.find_episode(f"{anime_title} | {plan.get('searchTitleJp') or title_jp}", episode_no)
        would_search = {
            "titleQueryFromDandanplay": anime_title,
            "rawTitleJpFromMapping": title_jp,
            "episodeNoFromDandanplay": episode_no,
            "episodeTitleFromDandanplay": episode_title,
            "searchPlan": plan,
        }
        debug = search_candidates_debug(
            plan.get("searchTitleJp") or title_jp,
            episode_no,
            limit=limit,
            print_debug=True,
            context={
                "requiredTitle": plan.get("seriesTitleJp") or plan.get("searchTitleJp") or title_jp,
                "seasonNumber": plan.get("seasonNumber"),
                "targetEpisodeNumbers": plan.get("targetEpisodeNumbers") or [episode_no],
                "weakEpisodeNumbers": plan.get("weakAbsoluteEpisodeCandidates") or [],
                "seasonEpisode": episode_no,
                "episodeTitle": episode_title,
            },
            query_titles=plan.get("queryTitles") or [plan.get("searchTitleJp") or title_jp],
            episode_numbers=plan.get("queryEpisodeNumbers") or [episode_no],
            extra_queries=plan.get("extraQueries") or [],
        )
    return ok({
        "episodeId": episode_id,
        "externalMappingBeforeHydrate": mapping_before,
        "externalMappingAfterHydrate": mapping,
        "localEpisodeBeforeHydrate": local_ep_before,
        "cachedLocalMatchForSameTitleEpisode": cached_local_match,
        "wouldSearch": would_search,
        "nicoSearch": debug,
        "note": "重点看 wouldSearch 里的 titleJp/episodeNo 是否正确；再看 nicoSearch.queries 和 nicoSearch.chosen 是否选到了正确的 so 号。",
    })


@app.get("/admin/mappings")
@app.get("/{token}/admin/mappings")
def admin_mappings(token: Optional[str] = None, limit: int = 200):
    return ok({"episodes": db.list_episodes(limit=limit), "externalEpisodes": db.list_external_episode_mappings(limit=limit), "lastBangumiAvailable": bool(LAST_BANGUMI_RESPONSE), "lastSearchAvailable": bool(LAST_SEARCH_RESPONSE), "rawPlayerEvents": RAW_PLAYER_EVENTS[-20:], "upstreamEvents": UPSTREAM_EVENTS[-10:]})


@app.post("/admin/mappings")
@app.post("/{token}/admin/mappings")
def admin_add_mapping(payload: Dict[str, Any] = Body(...), token: Optional[str] = None):
    try:
        title = str(payload.get("title") or payload.get("title_query") or payload.get("keyword") or "").strip()
        nico_id = str(payload.get("nicoId") or payload.get("nico_id") or "").strip()
        if not title or not nico_id:
            return fail("missing title/nicoId")
        meta = get_anime_meta(title)
        anime = ensure_anime(title)
        ep = db.upsert_episode(
            title_query=title,
            title_jp=str(payload.get("titleJp") or payload.get("title_jp") or meta.get("titleJp") or map_to_japanese(title)),
            episode_no=payload.get("episode") or payload.get("episode_no"),
            nico_id=nico_id,
            nico_title=str(payload.get("nicoTitle") or payload.get("nico_title") or nico_id),
            episode_title=str(payload.get("episodeTitle") or payload.get("episode_title") or ""),
            confidence=100,
            source="manual",
            candidate=payload,
        )
        return ok({"episode": ep, "match": make_match_result(ep, anime_id=anime["anime_id"])})
    except Exception as e:
        return fail(str(e))

@app.get("/admin/debug/config")
@app.get("/{token}/admin/debug/config")
def admin_debug_config(token: Optional[str] = None):
    return ok({
        "version": APP_VERSION,
        "adminProtected": bool(ADMIN_TOKEN),
        "dandanplay": upstream.debug_auth_state(),
        "minimax": {
            "enabled": bool(MINIMAX_ENABLED and MINIMAX_API_KEY),
            "model": MINIMAX_MODEL,
            "minConfidence": MINIMAX_MIN_CONFIDENCE,
        },
        "notes": [
            "ADMIN_TOKEN 为空时 /admin/* 不受保护，仅适合本地调试。",
            "v0.16 主线是 MiniMax 元数据归一化 + Nico 候选重排；Dandanplay upstream 默认可以关闭。",
            "如果 lastAiResolver 为空，先检查 MINIMAX_API_KEY 是否已配置。",
        ],
    })
