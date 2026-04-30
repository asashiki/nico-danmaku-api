import html
import json
import math
import random
import re
import string
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import requests

from .config import NICO_PROXY_URL

SEARCH_API = "https://snapshot.search.nicovideo.jp/api/v2/snapshot/video/contents/search"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,text/plain,*/*;q=0.8",
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    "Referer": "https://www.nicovideo.jp/",
    "Origin": "https://www.nicovideo.jp",
    "X-Frontend-Id": "6",
    "X-Frontend-Version": "0",
    "X-Niconico-Language": "ja-jp",
}

BAD_WORDS = [
    "pv", "ＰＶ", "PV", "予告", "特報", "番宣", "cm", "CM", "op", "OP", "ed", "ED",
    "切り抜き", "まとめ", "mad", "MAD", "生放送", "ラジオ", "インタビュー",
    "サービスシーン", "雑談", "リアクション", "同時視聴", "解説", "振り返る", "実況", "批評",
    "シーン集", "感想", "考察", "うろ覚え", "供養", "ジャンプ批評会",
]
PAY_OR_ALT_WORDS = ["dアニメストア", "ニコニコ支店", "有料", "会員限定", "プレミアム"]

LAST_NICO_SEARCH_DEBUG: Optional[Dict[str, Any]] = None


class NicoError(RuntimeError):
    pass


def make_session() -> requests.Session:
    session = requests.Session()
    if NICO_PROXY_URL:
        session.proxies.update({"http": NICO_PROXY_URL, "https": NICO_PROXY_URL})
    return session


def normalize_text(s: str) -> str:
    s = str(s or "").lower().replace("！", "!").replace("？", "?")
    s = re.sub(r"\s+", "", s)
    return s


def normalize_for_required_title(s: str) -> str:
    text = str(s or "")
    text = re.sub(r"第\s*\d+\s*[期季]", " ", text)
    text = re.sub(r"\d+\s*[期季]", " ", text)
    text = re.sub(r"season\s*\d+|s\d+|\d+(?:st|nd|rd|th)\s*season", " ", text, flags=re.I)
    text = re.sub(r"[\s　]+", "", text)
    return normalize_text(text)


def build_search_queries(title: str, episode: Optional[int], *, episode_numbers: Optional[List[int]] = None, extra_queries: Optional[List[str]] = None, query_titles: Optional[List[str]] = None) -> List[str]:
    titles = query_titles or [title]
    nums: List[int] = []
    if episode_numbers:
        for n in episode_numbers:
            try:
                n = int(n)
            except Exception:
                continue
            if n > 0 and n not in nums:
                nums.append(n)
    if episode is not None and int(episode) > 0 and int(episode) not in nums:
        nums.append(int(episode))
    queries: List[str] = []
    for q in extra_queries or []:
        if q:
            queries.append(q)
    if not nums:
        queries.extend([t.strip() for t in titles if t and t.strip()])
    else:
        for t in titles:
            t = (t or "").strip()
            if not t:
                continue
            for n in nums:
                queries.extend([f"{t} 第{n}話", f"{t} {n}話", f"{t} 第{n:02d}話", f"{t} {n:02d}", f"{t} #{n:02d}", f"{t} #{n}"])
            queries.append(t)
    result, seen = [], set()
    for q in queries:
        q = re.sub(r"\s+", " ", q).strip()
        if q and q not in seen:
            seen.add(q)
            result.append(q)
    return result


def _search_params(q: str, limit: int = 20) -> Dict[str, str]:
    return {
        "q": q,
        "targets": "title,tags,description",
        "fields": "contentId,title,description,tags,startTime,viewCounter,commentCounter,mylistCounter,thumbnailUrl,lengthSeconds",
        "_sort": "-commentCounter",
        "_limit": str(limit),
        "_context": "asashiki-nico-danmaku-api-local",
    }


def search_nico_once(session: requests.Session, q: str, limit: int = 20) -> List[Dict[str, Any]]:
    params = _search_params(q, limit=limit)
    url = SEARCH_API + "?" + urlencode(params)
    r = session.get(url, headers=HEADERS, timeout=30)
    if r.status_code != 200:
        raise NicoError(f"Nico search failed: HTTP {r.status_code}: {r.text[:500]}")
    data = r.json()
    if data.get("meta", {}).get("status") != 200:
        raise NicoError(f"Nico search meta error: {data.get('meta')}")
    return data.get("data", [])


def extract_episode_numbers_from_title(title: str) -> List[int]:
    text = str(title or "")
    patterns = [
        r"#\s*0*(\d{1,4})(?!\d)",
        r"第\s*0*(\d{1,4})\s*[話话集回]",
        r"score\s*0*(\d{1,4})(?!\d)",
        r"満足度\s*0*(\d{1,4})(?!\d)",
        r"episode\s*0*(\d{1,4})(?!\d)",
        r"\bep\.?\s*0*(\d{1,4})(?!\d)",
        r"\b0*(\d{1,4})\s*[話话集回]",
    ]
    nums: List[int] = []
    for pat in patterns:
        for m in re.finditer(pat, text, flags=re.I):
            try:
                n = int(m.group(1))
                if 1 <= n <= 999 and n not in nums:
                    nums.append(n)
            except Exception:
                pass
    return nums


ROMAN_SEASON = {1: ["Ⅰ"], 2: ["Ⅱ", "II"], 3: ["Ⅲ", "III"], 4: ["Ⅳ", "IV"], 5: ["Ⅴ", "V"], 6: ["Ⅵ", "VI"]}


def detect_any_season_number_in_title(title: str) -> Optional[int]:
    raw = str(title or "")
    t = normalize_text(raw)
    pats = [
        r"第\s*([1-9]\d*)\s*[期季]",
        r"([1-9]\d*)\s*[期季]",
        r"season\s*([1-9]\d*)",
        r"([1-9]\d*)(?:st|nd|rd|th)\s*season",
    ]
    for pat in pats:
        m = re.search(pat, raw, flags=re.I)
        if m:
            try:
                return int(m.group(1))
            except Exception:
                pass
    ordinal = {"firstseason": 1, "1stseason": 1, "secondseason": 2, "2ndseason": 2, "thirdseason": 3, "3rdseason": 3, "fourthseason": 4, "4thseason": 4, "fifthseason": 5, "5thseason": 5}
    for k, v in ordinal.items():
        if k in t:
            return v
    # Japanese roman numerals used in many official titles: ダンまちⅤ, Ⅳ, Ⅱ...
    for n, vals in ROMAN_SEASON.items():
        for v in vals:
            if n >= 2 and v and v in raw:
                return n
    if "死滅回游" in raw or "死灭回游" in raw:
        return 3
    return None


def title_has_season(title: str, season_number: Optional[int]) -> bool:
    if not season_number:
        return False
    n = int(season_number)
    t = normalize_text(title)
    candidates = [f"第{n}期", f"{n}期", f"season{n}", f"s{n}", f"第{n}季", f"{n}季", f"{n}thseason"]
    if n == 1:
        candidates.extend(["firstseason", "1stseason", "第1期", "1期"])
    if n == 2:
        candidates.extend(["secondseason", "2ndseason"])
    if n == 3:
        candidates.extend(["thirdseason", "3rdseason", "死滅回游", "死灭回游"])
    if n == 4:
        candidates.extend(["fourthseason", "4thseason"])
    if n == 5:
        candidates.extend(["fifthseason", "5thseason"])
    for v in ROMAN_SEASON.get(n, []):
        if v and v in str(title or ""):
            return True
    return any(normalize_text(x) in t for x in candidates)


def _int_value(v: Any) -> int:
    try:
        return int(v or 0)
    except Exception:
        return 0


def _contains_badword(haystack: str, word: str) -> bool:
    h = str(haystack or "")
    w = str(word or "")
    if not w:
        return False
    # Avoid matching OP inside TOP, ED inside MEDALIST, etc.
    if w.isascii() and len(w) <= 3:
        return re.search(r"(?<![A-Za-z0-9])" + re.escape(w) + r"(?![A-Za-z0-9])", h, flags=re.I) is not None
    return w.lower() in h.lower()


def score_candidate(item: Dict[str, Any], title: str, episode: Optional[int], *, context: Optional[Dict[str, Any]] = None) -> float:
    context = context or {}
    content_id = str(item.get("contentId", ""))
    raw_title = str(item.get("title", ""))
    tags = str(item.get("tags", ""))
    desc = str(item.get("description", ""))
    text = raw_title + " " + tags + " " + desc
    normalized_raw_title = normalize_text(raw_title)
    base_title = context.get("requiredTitle") or title
    required_key = normalize_for_required_title(base_title)
    title_jp_key = normalize_for_required_title(title)
    score = 0.0
    reasons: List[str] = []
    title_match = False
    for key in [required_key, title_jp_key]:
        if key and len(key) >= 2 and key in normalized_raw_title:
            title_match = True
            break
    if title_match:
        score += 60
        reasons.append("title_match:+60")
    else:
        score -= 250
        reasons.append("title_mismatch:-250")
    if content_id.startswith("so"):
        score += 25
        reasons.append("so:+25")
    elif content_id.startswith("sm"):
        score -= 20
        reasons.append("sm:-20")
    lower_text = text.lower()
    lower_title = raw_title.lower()
    severe_bad = False
    for w in BAD_WORDS:
        if _contains_badword(raw_title, w):
            severe_bad = True
            score -= 85
            reasons.append(f"badword_title:{w}:-85")
        elif _contains_badword(text, w):
            # Tags/description can contain generic words like シーン集 even when the title is official.
            score -= 15
            reasons.append(f"badword_meta:{w}:-15")
    for w in PAY_OR_ALT_WORDS:
        if w.lower() in lower_text:
            score -= 8
            reasons.append(f"alt:{w}:-8")
    season_number = context.get("seasonNumber")
    if season_number:
        try:
            season_number = int(season_number)
        except Exception:
            season_number = None
    if season_number:
        cand_season = detect_any_season_number_in_title(raw_title)
        if title_has_season(raw_title, season_number):
            score += 120
            reasons.append(f"season{season_number}_match:+120")
        elif cand_season and cand_season != season_number:
            score -= 180
            reasons.append(f"season_mismatch:{cand_season}!={season_number}:-180")
        else:
            score -= 105
            reasons.append(f"season{season_number}_missing:-105")
    target_nums: List[int] = []
    for n in context.get("targetEpisodeNumbers") or []:
        try:
            n = int(n)
            if n > 0 and n not in target_nums:
                target_nums.append(n)
        except Exception:
            pass
    weak_nums: List[int] = []
    for n in context.get("weakEpisodeNumbers") or []:
        try:
            n = int(n)
            if n > 0 and n not in target_nums and n not in weak_nums:
                weak_nums.append(n)
        except Exception:
            pass
    if episode is not None and int(episode) > 0 and int(episode) not in target_nums:
        target_nums.append(int(episode))
    candidate_nums = extract_episode_numbers_from_title(raw_title)
    if candidate_nums:
        if any(n in target_nums for n in candidate_nums):
            score += 120
            reasons.append(f"episode_exact:{candidate_nums}:+120")
        elif any(n in weak_nums for n in candidate_nums):
            score += 70
            reasons.append(f"episode_weak:{candidate_nums}:+70")
        else:
            score -= 85
            reasons.append(f"episode_mismatch:{candidate_nums}:-85")
    elif target_nums:
        score -= 15
        reasons.append("episode_unknown:-15")
    comment_count = _int_value(item.get("commentCounter"))
    view_count = _int_value(item.get("viewCounter"))
    if comment_count > 0:
        score += min(10, math.log10(comment_count + 1) * 2.5)
    if view_count > 0:
        score += min(5, math.log10(view_count + 1))
    if "アニメ" in tags or "アニメ" in raw_title:
        score += 3
    duration = item.get("lengthSeconds")
    if isinstance(duration, (int, float)):
        duration = int(duration)
        if 18 * 60 <= duration <= 35 * 60:
            score += 8
        elif duration < 8 * 60:
            score -= 30
            reasons.append("too_short:-30")
    if severe_bad and not title_match:
        score -= 100
        reasons.append("severe_unrelated:-100")
    item["_scoreReasons"] = reasons
    item["_candidateEpisodeNumbers"] = candidate_nums
    return score


def summarize_candidate(item: Dict[str, Any], score: Optional[float] = None) -> Dict[str, Any]:
    return {
        "contentId": item.get("contentId"),
        "title": item.get("title"),
        "score": round(float(score if score is not None else item.get("_score") or 0), 3),
        "commentCounter": item.get("commentCounter"),
        "viewCounter": item.get("viewCounter"),
        "lengthSeconds": item.get("lengthSeconds"),
        "startTime": item.get("startTime"),
        "tags": item.get("tags"),
        "thumbnailUrl": item.get("thumbnailUrl"),
        "episodeNumbersInTitle": item.get("_candidateEpisodeNumbers"),
        "scoreReasons": item.get("_scoreReasons"),
    }


def print_nico_search_debug(record: Dict[str, Any]) -> None:
    try:
        print("\n========== NICO SEARCH DEBUG ==========")
        print(f"inputTitleJp: {record.get('title')}")
        print(f"episode: {record.get('episode')}")
        if record.get("context"):
            print("search context:")
            ctx = record.get("context") or {}
            print(f"  requiredTitle={ctx.get('requiredTitle')}")
            print(f"  seasonNumber={ctx.get('seasonNumber')}")
            print(f"  targetEpisodeNumbers={ctx.get('targetEpisodeNumbers')}")
            print(f"  weakEpisodeNumbers={ctx.get('weakEpisodeNumbers')}")
        print("queries sent to NicoNico:")
        for i, q in enumerate(record.get("queries", []), 1):
            print(f"  {i}. {q.get('query')}  status={q.get('status')} count={q.get('rawCount')} error={q.get('error')}")
        print("top candidates after scoring:")
        for i, c in enumerate(record.get("candidates", [])[:10], 1):
            print(f"  {i:02d}. score={c.get('score')} id={c.get('contentId')} comments={c.get('commentCounter')} views={c.get('viewCounter')} len={c.get('lengthSeconds')} nums={c.get('episodeNumbersInTitle')}")
            print(f"      title={c.get('title')}")
            if c.get("scoreReasons"):
                print(f"      reasons={'; '.join(c.get('scoreReasons')[:8])}")
        chosen = record.get("chosen")
        if chosen:
            print(f"CHOSEN: score={chosen.get('score')} id={chosen.get('contentId')} title={chosen.get('title')}")
        else:
            print("CHOSEN: None")
        print("=======================================\n")
    except Exception:
        pass


def get_last_nico_search_debug() -> Optional[Dict[str, Any]]:
    return LAST_NICO_SEARCH_DEBUG


def search_candidates_debug(title: str, episode: Optional[int], limit: int = 20, *, print_debug: bool = True, context: Optional[Dict[str, Any]] = None, query_titles: Optional[List[str]] = None, episode_numbers: Optional[List[int]] = None, extra_queries: Optional[List[str]] = None) -> Dict[str, Any]:
    global LAST_NICO_SEARCH_DEBUG
    session = make_session()
    context = context or {}
    query_texts = build_search_queries(title, episode, episode_numbers=episode_numbers, extra_queries=extra_queries, query_titles=query_titles)
    query_records: List[Dict[str, Any]] = []
    all_items: List[Dict[str, Any]] = []
    for q in query_texts:
        params = _search_params(q, limit=limit)
        url = SEARCH_API + "?" + urlencode(params)
        rec: Dict[str, Any] = {"query": q, "url": url, "params": params, "status": None, "error": None, "rawCount": 0, "results": []}
        try:
            r = session.get(url, headers=HEADERS, timeout=30)
            rec["status"] = r.status_code
            if r.status_code != 200:
                rec["error"] = r.text[:1000]
            else:
                data = r.json()
                if data.get("meta", {}).get("status") != 200:
                    rec["error"] = data.get("meta")
                else:
                    items = data.get("data", []) or []
                    rec["rawCount"] = len(items)
                    rec["results"] = [summarize_candidate(x) for x in items[:20]]
                    all_items.extend(items)
        except Exception as e:
            rec["error"] = repr(e)
        query_records.append(rec)
    seen, candidates = set(), []
    for item in all_items:
        cid = item.get("contentId")
        if not cid or cid in seen:
            continue
        seen.add(cid)
        new_item = dict(item)
        new_item["_score"] = score_candidate(new_item, title, episode, context=context)
        candidates.append(new_item)
    candidates.sort(key=lambda x: x["_score"], reverse=True)
    summarized = [summarize_candidate(x) for x in candidates[:30]]
    record = {"title": title, "episode": episode, "context": context, "queryTitles": query_titles or [title], "episodeNumbers": episode_numbers, "extraQueries": extra_queries, "queries": query_records, "candidateCount": len(candidates), "candidates": summarized, "chosen": summarized[0] if summarized else None}
    LAST_NICO_SEARCH_DEBUG = record
    if print_debug:
        print_nico_search_debug(record)
    return record


def search_candidates(title: str, episode: Optional[int], limit: int = 20, *, context: Optional[Dict[str, Any]] = None, query_titles: Optional[List[str]] = None, episode_numbers: Optional[List[int]] = None, extra_queries: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    record = search_candidates_debug(title, episode, limit=limit, print_debug=True, context=context, query_titles=query_titles, episode_numbers=episode_numbers, extra_queries=extra_queries)
    candidates: List[Dict[str, Any]] = []
    for c in record.get("candidates", []):
        candidates.append({"contentId": c.get("contentId"), "title": c.get("title"), "commentCounter": c.get("commentCounter"), "viewCounter": c.get("viewCounter"), "lengthSeconds": c.get("lengthSeconds"), "startTime": c.get("startTime"), "tags": c.get("tags"), "thumbnailUrl": c.get("thumbnailUrl"), "_score": c.get("score", 0), "_scoreReasons": c.get("scoreReasons"), "_candidateEpisodeNumbers": c.get("episodeNumbersInTitle")})
    return candidates

def action_track_id() -> str:
    rand = "".join(random.choice(string.ascii_letters + string.digits) for _ in range(10))
    return f"{rand}_{int(time.time())}"


def recursive_find_nvcomment(obj: Any) -> Optional[Dict[str, Any]]:
    if isinstance(obj, dict):
        if isinstance(obj.get("nvComment"), dict):
            return obj["nvComment"]
        comment = obj.get("comment")
        if isinstance(comment, dict) and isinstance(comment.get("nvComment"), dict):
            return comment["nvComment"]
        for value in obj.values():
            found = recursive_find_nvcomment(value)
            if found:
                return found
    if isinstance(obj, list):
        for item in obj:
            found = recursive_find_nvcomment(item)
            if found:
                return found
    return None


def extract_json_object_from_pos(text: str, start_pos: int) -> Optional[str]:
    brace_pos = text.find("{", start_pos)
    if brace_pos == -1:
        return None
    depth, in_str, escaped = 0, False, False
    for i in range(brace_pos, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[brace_pos:i + 1]
    return None


def extract_nvcomment_from_text(text: str) -> Optional[Dict[str, Any]]:
    variants = [text, html.unescape(text), html.unescape(html.unescape(text))]
    for s in variants:
        m = re.search(r'id=["\']js-initial-watch-data["\'][^>]*data-api-data=["\']([^"\']+)["\']', s, flags=re.S)
        if m:
            raw = html.unescape(m.group(1))
            try:
                data = json.loads(raw)
                found = recursive_find_nvcomment(data)
                if found:
                    return found
            except Exception:
                pass
        for sm in re.finditer(r"<script\b[^>]*>(.*?)</script>", s, flags=re.S | re.I):
            body = sm.group(1).strip()
            if "nvComment" not in body:
                continue
            try:
                data = json.loads(html.unescape(body))
                found = recursive_find_nvcomment(data)
                if found:
                    return found
            except Exception:
                pass
        key_pos = s.find('"nvComment"')
        if key_pos != -1:
            obj_text = extract_json_object_from_pos(s, key_pos)
            if obj_text:
                try:
                    found = json.loads(obj_text)
                    if isinstance(found, dict) and found.get("threadKey"):
                        return found
                except Exception:
                    pass
        thread_key_match = re.search(r'"threadKey"\s*:\s*"([^"]+)"', s)
        thread_id_match = re.search(r'"threadIds"\s*:\s*\[\s*\{\s*"id"\s*:\s*"?(\d+)"?', s)
        if thread_key_match and thread_id_match:
            thread_id = thread_id_match.group(1)
            return {
                "server": "https://public.nvcomment.nicovideo.jp",
                "threadKey": thread_key_match.group(1),
                "params": {"targets": [{"id": thread_id, "fork": "owner"}, {"id": thread_id, "fork": "main"}, {"id": thread_id, "fork": "easy"}], "language": "ja-jp"},
            }
    return None


def get_nvcomment(session: requests.Session, nico_id: str) -> Dict[str, Any]:
    url = f"https://www.nicovideo.jp/watch/{nico_id}"

    # For watch page navigation, do NOT send Origin.
    browser_headers = {k: v for k, v in HEADERS.items() if k.lower() != "origin"}
    browser_headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,text/plain,*/*;q=0.8",
        "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
        "Connection": "close",
    })

    last_error = None

    # 1) Try watch page with current and fresh proxied sessions.
    for label, sess in (("current-proxy-session", session), ("fresh-proxy-session", make_session())):
        try:
            r = sess.get(url, headers=browser_headers, timeout=30, allow_redirects=False)
            r.raise_for_status()
            nv = extract_nvcomment_from_text(r.text)
            if nv:
                return nv
            last_error = f"{label}: watch page ok but nvComment not found"
        except requests.exceptions.RequestException as e:
            last_error = f"{label}: {type(e).__name__}: {e}"

    # 2) Fallback: Nico watch API.
    for api_name in ("v3_guest", "v3"):
        api_url = f"https://www.nicovideo.jp/api/watch/{api_name}/{nico_id}?actionTrackId={action_track_id()}&noSideEffect=true"
        for label, sess in (("current-proxy-session", session), ("fresh-proxy-session", make_session())):
            try:
                rr = sess.get(api_url, headers=browser_headers, timeout=30)
                if rr.status_code != 200:
                    last_error = f"{label}: {api_name} HTTP {rr.status_code}: {rr.text[:200]}"
                    continue
                try:
                    data = rr.json()
                except Exception as e:
                    last_error = f"{label}: {api_name} json parse failed: {e}"
                    continue
                nv = recursive_find_nvcomment(data)
                if nv:
                    return nv
                last_error = f"{label}: {api_name} ok but nvComment not found"
            except requests.exceptions.RequestException as e:
                last_error = f"{label}: {api_name}: {type(e).__name__}: {e}"

    raise NicoError(f"Cannot extract nvComment for {nico_id}; last_error={last_error}")


def fetch_comment_json(nico_id: str) -> Dict[str, Any]:
    session = make_session()
    nv = get_nvcomment(session, nico_id)
    server = nv.get("server") or "https://public.nvcomment.nicovideo.jp"
    endpoint = server if server.endswith("/v1/threads") else server.rstrip("/") + "/v1/threads"
    params = nv.get("params")
    thread_key = nv.get("threadKey")
    if not params or not thread_key:
        raise NicoError("nvComment missing params/threadKey")
    payload = {"params": params, "threadKey": thread_key, "additionals": {}}
    headers = {
        **HEADERS,
        "Content-Type": "application/json",
        "X-Client-Os-Type": "others",
        "Connection": "close",
    }
    try:
        r = session.post(endpoint, headers=headers, json=payload, timeout=30)
    except (requests.exceptions.SSLError, requests.exceptions.ProxyError, requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout):
        # public.nvcomment.nicovideo.jp often works without JP egress.
        # If the JP proxy drops TLS or times out, retry once directly.
        direct_session = requests.Session()
        direct_session.trust_env = False
        r = direct_session.post(endpoint, headers=headers, json=payload, timeout=30)
    if r.status_code != 200:
        raise NicoError(f"Comment API failed: HTTP {r.status_code}: {r.text[:500]}")
    return r.json()


def extract_nico_id_from_url_or_text(value: str) -> Optional[str]:
    if not value:
        return None
    m = re.search(r"(?:watch/)?((?:sm|so|nm)\d+)", value)
    return m.group(1) if m else None
