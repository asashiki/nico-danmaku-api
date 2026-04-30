import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import DATA_DIR
from .title_mapper import map_to_japanese

SEASON_MAPPINGS_PATH = DATA_DIR / "season_mappings.json"

KANJI_NUM = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "七": 7, "八": 8, "九": 9, "十": 10,
}


def compact(s: str) -> str:
    return re.sub(r"\s+", "", str(s or "")).replace("！", "!").replace("？", "?").lower()


def normalize_title_for_match(s: str) -> str:
    text = str(s or "")
    # Remove common season markers but keep franchise/subtitle words such as 死滅回游.
    text = re.sub(r"第\s*\d+\s*[期季]", " ", text)
    text = re.sub(r"\d+\s*[期季]", " ", text)
    text = re.sub(r"第\s*[一二三四五六七八九十]+\s*季", " ", text)
    text = re.sub(r"[一二三四五六七八九十]+\s*季", " ", text)
    text = re.sub(r"season\s*\d+|s\d+|\d+(?:st|nd|rd|th)\s*season", " ", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _kanji_to_int(ch: str) -> Optional[int]:
    if ch in KANJI_NUM:
        return KANJI_NUM[ch]
    if len(ch) == 2 and ch[0] == "十" and ch[1] in KANJI_NUM:
        return 10 + KANJI_NUM[ch[1]]
    return None


def detect_season_number(text: str) -> Optional[int]:
    s = str(text or "")
    patterns = [
        r"第\s*([2-9]\d*)\s*[期季]",
        r"([2-9]\d*)\s*[期季]",
        r"season\s*([2-9]\d*)",
        r"\bS([2-9]\d*)\b",
        r"\bS([2-9]\d*)[Ee]\d{1,3}",
        r"([2-9]\d*)(?:nd|rd|th)\s*season",
    ]
    for p in patterns:
        m = re.search(p, s, flags=re.I)
        if m:
            try:
                return int(m.group(1))
            except Exception:
                pass
    m = re.search(r"第\s*([一二三四五六七八九十]+)\s*季", s)
    if m:
        n = _kanji_to_int(m.group(1))
        if n and n >= 2:
            return n
    m = re.search(r"([一二三四五六七八九十]+)\s*季", s)
    if m:
        n = _kanji_to_int(m.group(1))
        if n and n >= 2:
            return n
    return None


def collect_strings(obj: Any, limit: int = 200) -> List[str]:
    out: List[str] = []
    seen = set()

    def walk(x: Any):
        if len(out) >= limit:
            return
        if isinstance(x, str):
            v = x.strip()
            if v and len(v) <= 300 and v not in seen:
                seen.add(v)
                out.append(v)
        elif isinstance(x, dict):
            # Prefer descriptive keys first.
            for k in ("animeTitle", "bangumiTitle", "title", "name", "episodeTitle", "subTitle", "summary", "description"):
                if k in x:
                    walk(x[k])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(obj)
    return out


def load_season_mappings() -> Dict[str, Any]:
    if not SEASON_MAPPINGS_PATH.exists():
        return {"works": []}
    try:
        data = json.loads(SEASON_MAPPINGS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {"works": []}


def find_work_mapping(all_text: str, title_jp: str = "") -> Optional[Dict[str, Any]]:
    data = load_season_mappings()
    text_key = compact(all_text + " " + title_jp)
    best = None
    best_len = 0
    for work in data.get("works", []):
        if not isinstance(work, dict):
            continue
        aliases = [work.get("titleJp", ""), *(work.get("aliases") or [])]
        for a in aliases:
            ak = compact(a)
            if ak and ak in text_key and len(ak) > best_len:
                best = work
                best_len = len(ak)
    return best


def get_season_info(work: Optional[Dict[str, Any]], season_number: Optional[int]) -> Optional[Dict[str, Any]]:
    if not work or not season_number:
        return None
    seasons = work.get("seasons") or {}
    return seasons.get(str(season_number)) if isinstance(seasons, dict) else None


def infer_season_from_work(work: Optional[Dict[str, Any]], all_text: str) -> Optional[int]:
    if not work:
        return None
    text_key = compact(all_text)
    seasons = work.get("seasons") or {}
    if not isinstance(seasons, dict):
        return None
    for k, info in seasons.items():
        try:
            sn = int(k)
        except Exception:
            continue
        aliases = []
        if isinstance(info, dict):
            aliases = [info.get("titleJp", ""), info.get("titleCn", ""), *(info.get("aliases") or [])]
        for a in aliases:
            ak = compact(a)
            if ak and ak in text_key:
                return sn
    return None


def has_season_marker(title: str, season_number: Optional[int]) -> bool:
    if not season_number:
        return False
    t = compact(title)
    n = str(season_number)
    return any(x in t for x in [f"第{n}期", f"{n}期", f"season{n}", f"s{n}", f"第{n}季", f"{n}季"])


def enrich_title_with_season(title_jp: str, season_number: Optional[int], season_info: Optional[Dict[str, Any]]) -> str:
    if season_info and season_info.get("titleJp"):
        return str(season_info["titleJp"])
    if season_number and season_number >= 2 and not has_season_marker(title_jp, season_number):
        return f"{title_jp} 第{season_number}期"
    return title_jp


def build_episode_plan(mapping: Dict[str, Any], *, fallback_title: str = "", fallback_episode: int = 0) -> Dict[str, Any]:
    """Build a transparent search plan from the dandanplay episode mapping.

    This does not call NicoNico. It only decides which title and episode numbers should
    be used when searching.
    """
    raw_source = {}
    try:
        raw_source = json.loads(mapping.get("source_json") or "{}") if isinstance(mapping.get("source_json"), str) else {}
    except Exception:
        raw_source = {}

    anime_title = str(mapping.get("anime_title") or fallback_title or "").strip()
    episode_title = str(mapping.get("episode_title") or "").strip()
    episode_no = int(mapping.get("episode_no") or fallback_episode or 0)

    strings = collect_strings({"mapping": mapping, "source": raw_source})
    all_text = " ".join([anime_title, episode_title, *strings])

    # First map the title exactly as reported by Dandanplay. Then search our curated work map.
    title_jp_base = str(mapping.get("title_jp") or "") or map_to_japanese(anime_title)
    work = find_work_mapping(all_text, title_jp_base)

    season_number = detect_season_number(all_text)
    season_number = season_number or infer_season_from_work(work, all_text)
    season_info = get_season_info(work, season_number)

    # Prefer the curated canonical series title when a work mapping exists.
    if work and work.get("titleJp"):
        series_jp = str(work.get("titleJp"))
    else:
        series_jp = normalize_title_for_match(title_jp_base)

    search_title_jp = enrich_title_with_season(series_jp, season_number, season_info)

    target_episode_numbers: List[int] = []
    if episode_no > 0:
        target_episode_numbers.append(episode_no)

    absolute_episode = None
    if season_info and isinstance(season_info, dict):
        exact = (season_info.get("episodeMapping") or {}).get(str(episode_no)) if isinstance(season_info.get("episodeMapping"), dict) else None
        if exact:
            try:
                absolute_episode = int(exact)
            except Exception:
                absolute_episode = None
        elif season_info.get("absoluteOffset") is not None and episode_no:
            try:
                absolute_episode = int(season_info.get("absoluteOffset")) + episode_no
            except Exception:
                absolute_episode = None
    if absolute_episode and absolute_episode not in target_episode_numbers:
        target_episode_numbers.insert(0, absolute_episode)

    # Generic heuristic for later seasons: add common absolute-number candidates, but mark them as weak.
    # These are useful when Nico uses cumulative numbering but no curated mapping exists.
    weak_absolute_candidates: List[int] = []
    if season_number and season_number >= 2 and episode_no:
        for offset in (12, 13, 20, 24, 25, 28, 50):
            cand = offset + episode_no
            if cand not in target_episode_numbers and cand not in weak_absolute_candidates:
                weak_absolute_candidates.append(cand)

    query_titles = [search_title_jp]
    # Keep the query list small; the strict reranker will do the rest.
    # The generic series title is only useful as a fallback.
    if series_jp and series_jp not in query_titles:
        query_titles.append(series_jp)

    query_episode_numbers: List[int] = []
    # Query precise known/curated numbers first. Weak common offsets are used mainly
    # for reranking and only the first few are queried to avoid hammering NicoNico.
    for n in [*target_episode_numbers, *weak_absolute_candidates[:3], episode_no]:
        if n and n not in query_episode_numbers:
            query_episode_numbers.append(n)

    extra_queries: List[str] = []
    # Put the most precise queries first.
    if season_number and episode_no:
        extra_queries.append(f"{series_jp} 第{season_number}期 {episode_no}話")
        extra_queries.append(f"{series_jp} {season_number}期 {episode_no}話")
    if episode_title:
        # Episode title often helps with Nico official titles.
        short_ep_title = re.sub(r"^第\s*\d+\s*[話话集回]\s*", "", episode_title).strip(" -_　「」\"'")
        if short_ep_title and len(short_ep_title) <= 40:
            extra_queries.append(f"{search_title_jp} {short_ep_title}")

    return {
        "animeTitle": anime_title,
        "episodeTitle": episode_title,
        "seasonEpisode": episode_no,
        "seasonNumber": season_number,
        "seriesTitleJp": series_jp,
        "titleJpBase": title_jp_base,
        "searchTitleJp": search_title_jp,
        "workMapping": work,
        "seasonInfo": season_info,
        "absoluteEpisode": absolute_episode,
        "targetEpisodeNumbers": target_episode_numbers,
        "weakAbsoluteEpisodeCandidates": weak_absolute_candidates,
        "queryEpisodeNumbers": query_episode_numbers,
        "queryTitles": query_titles,
        "extraQueries": [q for i, q in enumerate(extra_queries) if q and q not in extra_queries[:i]],
        "allMetadataStrings": strings[:80],
    }
