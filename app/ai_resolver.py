import json
import re
import time
from typing import Any, Dict, List, Optional

import requests

from . import db
from .config import (
    MINIMAX_API_KEY,
    MINIMAX_BASE_URL,
    MINIMAX_CACHE_MINUTES,
    MINIMAX_DEBUG_PROMPT,
    MINIMAX_ENABLED,
    MINIMAX_MIN_CONFIDENCE,
    MINIMAX_MODEL,
    MINIMAX_RERANK_ENABLED,
    MINIMAX_TIMEOUT_SECONDS,
)

LAST_AI_DEBUG: Dict[str, Any] = {}


def is_enabled() -> bool:
    return bool(MINIMAX_ENABLED and MINIMAX_API_KEY)


def _json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _strip_think(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.S | re.I).strip()


def _extract_json(text: str) -> Dict[str, Any]:
    text = _strip_think(text)
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S | re.I)
    if m:
        text = m.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start:end + 1]
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {"_parseError": "invalid_json", "raw": text[:1000]}


def _chat_json(system: str, user_payload: Dict[str, Any], *, cache_key: str) -> Dict[str, Any]:
    cached = db.get_search_cache(cache_key, MINIMAX_CACHE_MINUTES * 60)
    if isinstance(cached, dict):
        return {**cached, "_cached": True}
    if not is_enabled():
        return {"enabled": False, "reason": "MINIMAX_API_KEY is not configured"}

    payload = {
        "model": MINIMAX_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": _json_dumps(user_payload)},
        ],
        "temperature": 0.1,
        "top_p": 0.9,
        "max_completion_tokens": 1200,
    }
    headers = {"Authorization": f"Bearer {MINIMAX_API_KEY}", "Content-Type": "application/json"}
    url = f"{MINIMAX_BASE_URL}/chat/completions"
    started = time.time()
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=MINIMAX_TIMEOUT_SECONDS)
        elapsed_ms = int((time.time() - started) * 1000)
        if r.status_code != 200:
            return {"enabled": True, "error": "http", "status_code": r.status_code, "text": r.text[:1000], "elapsed_ms": elapsed_ms}
        data = r.json()
        content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        parsed = _extract_json(content)
        parsed["_rawContent"] = content[:1500] if MINIMAX_DEBUG_PROMPT else "<hidden>"
        parsed["_usage"] = data.get("usage")
        parsed["_elapsed_ms"] = elapsed_ms
        db.set_search_cache(cache_key, parsed)
        return parsed
    except Exception as e:
        return {"enabled": True, "error": "exception", "message": str(e)}


METADATA_SYSTEM = """
You are a strict anime metadata normalizer for a NicoNico Japanese danmaku API.
Return ONLY a compact JSON object. No markdown.
Task: Given a player filename/search title and a naive parser result, infer the best Japanese title/search plan.
Rules:
- Preserve season information from S2E5, Season 3, 第三季, 4th Season, etc.
- If the input uses cumulative episode numbers like S1E40, infer it may mean absolute episode 40; also infer season/seasonEpisode if obvious.
- Prefer official Japanese titles used by anime databases/NicoNico.
- Do not invent a NicoNico video id.
- If uncertain, return confidence below 0.7 and multiple queryTitles.
Output JSON schema:
{"canonicalTitleJp":string,"seriesTitleJp":string,"seasonTitleJp":string,"seasonNumber":number|null,"seasonEpisode":number|null,"targetEpisodeNumbers":number[],"weakEpisodeNumbers":number[],"queryTitles":string[],"extraQueries":string[],"episodeTitleKeywords":string[],"confidence":number,"reason":string}
""".strip()


def resolve_metadata(raw_text: str, parsed_title: str, parsed_season: Optional[int], parsed_episode: Optional[int]) -> Dict[str, Any]:
    payload = {
        "rawText": raw_text,
        "naiveParsed": {"title": parsed_title, "season": parsed_season, "episode": parsed_episode},
        "hints": [
            "This is a media file name or player search title.",
            "The goal is to search official NicoNico anime comments, usually Japanese titles and season titles.",
            "Return queryTitles suitable for NicoNico Snapshot Search.",
        ],
    }
    key = "ai:meta:v2:" + re.sub(r"\s+", " ", raw_text.strip()).lower()
    result = _chat_json(METADATA_SYSTEM, payload, cache_key=key)
    global LAST_AI_DEBUG
    LAST_AI_DEBUG = {"type": "metadata", "input": payload, "result": result}
    return result


RERANK_SYSTEM = """
You are a strict NicoNico anime episode matcher.
Return ONLY a compact JSON object. No markdown.
Task: Choose the correct NicoNico candidate for the requested anime episode.
Rules:
- Prefer official full episode videos, usually contentId starts with so.
- Reject PV, OP/ED, reaction, commentary, radio, compilation, clip, service-scene collection, MAD, fan videos.
- Season title/season number is more important than view/comment count.
- Episode number systems vary: 第N話, #NN, MISSION:NN, scoreNN, R, absolute numbering.
- If no candidate is reliable, selectedContentId must be null and confidence below 0.65.
Output JSON schema:
{"selectedContentId":string|null,"confidence":number,"reason":string,"expectedTitleJp":string,"expectedEpisodeLabels":string[]}
""".strip()


def rerank_candidates(context: Dict[str, Any], candidates: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not (is_enabled() and MINIMAX_RERANK_ENABLED):
        return {"enabled": False, "reason": "minimax rerank disabled or no key"}
    slim: List[Dict[str, Any]] = []
    for c in candidates[:18]:
        slim.append({
            "contentId": c.get("contentId"),
            "title": c.get("title"),
            "commentCounter": c.get("commentCounter"),
            "viewCounter": c.get("viewCounter"),
            "lengthSeconds": c.get("lengthSeconds"),
            "scoreBeforeAI": c.get("_score"),
            "reasonsBeforeAI": c.get("_scoreReasons"),
        })
    payload = {"request": context, "candidates": slim}
    key = "ai:rerank:v2:" + _json_dumps({"ctx": context, "ids": [x.get("contentId") for x in slim]})
    result = _chat_json(RERANK_SYSTEM, payload, cache_key=key)
    global LAST_AI_DEBUG
    LAST_AI_DEBUG = {"type": "rerank", "input": payload, "result": result}
    return result


def make_search_plan_from_ai(ai: Dict[str, Any], fallback_title_jp: str, fallback_episode: Optional[int], fallback_season: Optional[int] = None) -> Optional[Dict[str, Any]]:
    if not ai or ai.get("error") or ai.get("enabled") is False:
        return None
    try:
        confidence = float(ai.get("confidence") or 0)
    except Exception:
        confidence = 0
    if confidence < MINIMAX_MIN_CONFIDENCE:
        return None
    season_episode = ai.get("seasonEpisode") or fallback_episode
    try:
        season_episode = int(season_episode) if season_episode else None
    except Exception:
        season_episode = fallback_episode
    season_number = ai.get("seasonNumber") or fallback_season
    try:
        season_number = int(season_number) if season_number else None
    except Exception:
        season_number = fallback_season
    canonical = str(ai.get("canonicalTitleJp") or fallback_title_jp or "").strip()
    series = str(ai.get("seriesTitleJp") or canonical).strip()
    season_title = str(ai.get("seasonTitleJp") or canonical or fallback_title_jp).strip()
    query_titles = [x for x in ai.get("queryTitles") or [] if isinstance(x, str) and x.strip()]
    if season_title and season_title not in query_titles:
        query_titles.insert(0, season_title)
    if series and series not in query_titles:
        query_titles.append(series)
    target_nums: List[int] = []
    for n in ai.get("targetEpisodeNumbers") or []:
        try:
            n = int(n)
            if 1 <= n <= 999 and n not in target_nums:
                target_nums.append(n)
        except Exception:
            pass
    if season_episode and season_episode not in target_nums:
        target_nums.append(int(season_episode))
    weak_nums: List[int] = []
    for n in ai.get("weakEpisodeNumbers") or []:
        try:
            n = int(n)
            if 1 <= n <= 999 and n not in target_nums and n not in weak_nums:
                weak_nums.append(n)
        except Exception:
            pass
    extra_queries = [x for x in ai.get("extraQueries") or [] if isinstance(x, str) and x.strip()]
    query_episode_numbers = list(dict.fromkeys([*(target_nums or []), *weak_nums[:3], *([fallback_episode] if fallback_episode else [])]))
    return {
        "source": "minimax",
        "aiConfidence": confidence,
        "aiReason": ai.get("reason"),
        "animeTitle": canonical,
        "episodeTitle": " / ".join([x for x in ai.get("episodeTitleKeywords") or [] if isinstance(x, str)])[:80],
        "seasonEpisode": season_episode,
        "seasonNumber": season_number,
        "seriesTitleJp": series or season_title,
        "titleJpBase": canonical or season_title,
        "searchTitleJp": season_title or canonical or fallback_title_jp,
        "workMapping": None,
        "seasonInfo": None,
        "absoluteEpisode": target_nums[0] if target_nums else None,
        "targetEpisodeNumbers": target_nums or ([fallback_episode] if fallback_episode else []),
        "weakAbsoluteEpisodeCandidates": weak_nums,
        "queryEpisodeNumbers": query_episode_numbers,
        "queryTitles": query_titles or [season_title or canonical or fallback_title_jp],
        "extraQueries": list(dict.fromkeys(extra_queries)),
        "allMetadataStrings": [],
    }


def get_last_ai_debug() -> Dict[str, Any]:
    return LAST_AI_DEBUG
