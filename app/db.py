import json
import sqlite3
import time
from typing import Any, Dict, List, Optional

from .config import DB_PATH


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS animes (
                anime_id INTEGER PRIMARY KEY,
                title_query TEXT,
                title_jp TEXT NOT NULL,
                episode_count INTEGER DEFAULT 0,
                type TEXT DEFAULT 'tvseries',
                image_url TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_animes_title_jp
                ON animes(title_jp);
            CREATE TABLE IF NOT EXISTS episodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title_query TEXT,
                title_jp TEXT,
                episode_no INTEGER,
                episode_title TEXT,
                nico_id TEXT NOT NULL UNIQUE,
                nico_title TEXT,
                confidence REAL DEFAULT 0,
                source TEXT DEFAULT 'auto',
                candidate_json TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_episodes_title_episode
                ON episodes(title_query, episode_no);
            CREATE TABLE IF NOT EXISTS comment_cache (
                nico_id TEXT PRIMARY KEY,
                raw_json TEXT NOT NULL,
                xml TEXT NOT NULL,
                json_output TEXT NOT NULL,
                comment_count INTEGER DEFAULT 0,
                video_duration INTEGER DEFAULT 0,
                fetched_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS search_cache (
                cache_key TEXT PRIMARY KEY,
                result_json TEXT NOT NULL,
                fetched_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS external_episode_map (
                external_episode_id INTEGER PRIMARY KEY,
                anime_id INTEGER DEFAULT 0,
                bangumi_id INTEGER DEFAULT 0,
                anime_title TEXT DEFAULT '',
                episode_title TEXT DEFAULT '',
                episode_no INTEGER DEFAULT 0,
                title_jp TEXT DEFAULT '',
                source_json TEXT DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_external_episode_anime
                ON external_episode_map(anime_id, episode_no);
            """
        )


def row_to_dict(row: sqlite3.Row | None) -> Optional[Dict[str, Any]]:
    return dict(row) if row else None


def get_episode_by_id(episode_id: int) -> Optional[Dict[str, Any]]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM episodes WHERE id = ?", (episode_id,)).fetchone()
    return row_to_dict(row)


def get_episode_by_nico_id(nico_id: str) -> Optional[Dict[str, Any]]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM episodes WHERE nico_id = ?", (nico_id,)).fetchone()
    return row_to_dict(row)


def find_episode(title_query: str, episode_no: Optional[int]) -> Optional[Dict[str, Any]]:
    with connect() as conn:
        if episode_no is None:
            row = conn.execute(
                "SELECT * FROM episodes WHERE title_query = ? ORDER BY updated_at DESC LIMIT 1",
                (title_query,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM episodes WHERE title_query = ? AND episode_no = ? ORDER BY updated_at DESC LIMIT 1",
                (title_query, episode_no),
            ).fetchone()
    return row_to_dict(row)


def upsert_episode(
    *,
    title_query: str,
    title_jp: str,
    episode_no: Optional[int],
    nico_id: str,
    nico_title: str = "",
    episode_title: str = "",
    confidence: float = 0,
    source: str = "auto",
    candidate: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    now = int(time.time())
    candidate_json = json.dumps(candidate or {}, ensure_ascii=False)
    with connect() as conn:
        existing = conn.execute("SELECT * FROM episodes WHERE nico_id = ?", (nico_id,)).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE episodes
                SET title_query = ?, title_jp = ?, episode_no = ?, episode_title = ?,
                    nico_title = ?, confidence = ?, source = ?, candidate_json = ?, updated_at = ?
                WHERE nico_id = ?
                """,
                (title_query, title_jp, episode_no, episode_title, nico_title, confidence, source, candidate_json, now, nico_id),
            )
            row = conn.execute("SELECT * FROM episodes WHERE nico_id = ?", (nico_id,)).fetchone()
        else:
            cur = conn.execute(
                """
                INSERT INTO episodes
                (title_query, title_jp, episode_no, episode_title, nico_id, nico_title,
                 confidence, source, candidate_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (title_query, title_jp, episode_no, episode_title, nico_id, nico_title, confidence, source, candidate_json, now, now),
            )
            row = conn.execute("SELECT * FROM episodes WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def list_episodes(limit: int = 200) -> List[Dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM episodes ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_comment_cache(nico_id: str, max_age_seconds: int) -> Optional[Dict[str, Any]]:
    now = int(time.time())
    with connect() as conn:
        row = conn.execute("SELECT * FROM comment_cache WHERE nico_id = ?", (nico_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    if now - int(data["fetched_at"]) > max_age_seconds:
        return None
    return data


def set_comment_cache(*, nico_id: str, raw_json: Dict[str, Any], xml: str, json_output: Dict[str, Any], comment_count: int, video_duration: int = 0) -> None:
    now = int(time.time())
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO comment_cache
            (nico_id, raw_json, xml, json_output, comment_count, video_duration, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(nico_id) DO UPDATE SET
                raw_json = excluded.raw_json,
                xml = excluded.xml,
                json_output = excluded.json_output,
                comment_count = excluded.comment_count,
                video_duration = excluded.video_duration,
                fetched_at = excluded.fetched_at
            """,
            (nico_id, json.dumps(raw_json, ensure_ascii=False), xml, json.dumps(json_output, ensure_ascii=False), comment_count, video_duration, now),
        )


def get_search_cache(cache_key: str, max_age_seconds: int) -> Optional[Any]:
    now = int(time.time())
    with connect() as conn:
        row = conn.execute("SELECT * FROM search_cache WHERE cache_key = ?", (cache_key,)).fetchone()
    if not row:
        return None
    data = dict(row)
    if now - int(data["fetched_at"]) > max_age_seconds:
        return None
    return json.loads(data["result_json"])


def set_search_cache(cache_key: str, result: Any) -> None:
    now = int(time.time())
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO search_cache(cache_key, result_json, fetched_at)
            VALUES (?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                result_json = excluded.result_json,
                fetched_at = excluded.fetched_at
            """,
            (cache_key, json.dumps(result, ensure_ascii=False), now),
        )


def get_anime_by_id(anime_id: int) -> Optional[Dict[str, Any]]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM animes WHERE anime_id = ?", (anime_id,)).fetchone()
    return row_to_dict(row)


def find_anime_by_title(title: str) -> Optional[Dict[str, Any]]:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM animes WHERE title_query = ? OR title_jp = ? ORDER BY updated_at DESC LIMIT 1",
            (title, title),
        ).fetchone()
    return row_to_dict(row)


def upsert_anime(
    *,
    anime_id: int,
    title_query: str,
    title_jp: str,
    episode_count: int = 0,
    type: str = "tvseries",
    image_url: str = "",
    summary: str = "",
) -> Dict[str, Any]:
    now = int(time.time())
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO animes
            (anime_id, title_query, title_jp, episode_count, type, image_url, summary, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(anime_id) DO UPDATE SET
                title_query = excluded.title_query,
                title_jp = excluded.title_jp,
                episode_count = excluded.episode_count,
                type = excluded.type,
                image_url = excluded.image_url,
                summary = excluded.summary,
                updated_at = excluded.updated_at
            """,
            (anime_id, title_query, title_jp, episode_count, type, image_url, summary, now, now),
        )
        row = conn.execute("SELECT * FROM animes WHERE anime_id = ?", (anime_id,)).fetchone()
    return dict(row)


def upsert_external_episode_mapping(
    *,
    external_episode_id: int,
    anime_id: int = 0,
    bangumi_id: int = 0,
    anime_title: str = "",
    episode_title: str = "",
    episode_no: int = 0,
    title_jp: str = "",
    source: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    now = int(time.time())
    source_json = json.dumps(source or {}, ensure_ascii=False)
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO external_episode_map
            (external_episode_id, anime_id, bangumi_id, anime_title, episode_title,
             episode_no, title_jp, source_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(external_episode_id) DO UPDATE SET
                anime_id = excluded.anime_id,
                bangumi_id = excluded.bangumi_id,
                anime_title = excluded.anime_title,
                episode_title = excluded.episode_title,
                episode_no = excluded.episode_no,
                title_jp = excluded.title_jp,
                source_json = excluded.source_json,
                updated_at = excluded.updated_at
            """,
            (
                external_episode_id,
                anime_id,
                bangumi_id,
                anime_title,
                episode_title,
                episode_no,
                title_jp,
                source_json,
                now,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM external_episode_map WHERE external_episode_id = ?",
            (external_episode_id,),
        ).fetchone()
    return dict(row)


def get_external_episode_mapping(external_episode_id: int) -> Optional[Dict[str, Any]]:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM external_episode_map WHERE external_episode_id = ?",
            (external_episode_id,),
        ).fetchone()
    return row_to_dict(row)


def list_external_episode_mappings(limit: int = 200) -> List[Dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM external_episode_map ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]
