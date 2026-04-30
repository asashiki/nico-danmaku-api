import hashlib
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Tuple
from xml.sax.saxutils import escape

COLOR_MAP = {
    "white": 0xFFFFFF,
    "red": 0xFF0000,
    "pink": 0xFF8080,
    "orange": 0xFFC000,
    "yellow": 0xFFFF00,
    "green": 0x00FF00,
    "cyan": 0x00FFFF,
    "blue": 0x0000FF,
    "purple": 0xC000FF,
    "black": 0x000000,
}


def flatten_comments(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    root = data.get("data", data)
    threads = root.get("threads", [])
    comments: List[Dict[str, Any]] = []
    for thread in threads:
        fork = thread.get("fork")
        for c in thread.get("comments", []):
            item = dict(c)
            item["_fork"] = fork
            comments.append(item)
    comments.sort(key=lambda x: (x.get("vposMs", 0) or 0, x.get("no", 0) or 0))
    return comments


def parse_commands(commands: Any) -> Tuple[int, int, int]:
    mode = 1
    size = 25
    color = 0xFFFFFF
    if not isinstance(commands, list):
        commands = []
    for cmd in commands:
        cmd = str(cmd).lower()
        if cmd == "ue":
            mode = 5
        elif cmd == "shita":
            mode = 4
        elif cmd == "big":
            size = 36
        elif cmd == "small":
            size = 18
        elif cmd in COLOR_MAP:
            color = COLOR_MAP[cmd]
        elif re.fullmatch(r"#[0-9a-f]{6}", cmd):
            color = int(cmd[1:], 16)
    return mode, size, color


def posted_at_to_timestamp(value: Any) -> int:
    if isinstance(value, (int, float)):
        v = int(value)
        return v // 1000 if v > 10_000_000_000 else v
    if isinstance(value, str):
        try:
            return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
        except Exception:
            pass
    return int(time.time())


def user_hash(user_id: Any) -> str:
    if user_id is None:
        return "00000000"
    return hashlib.md5(str(user_id).encode("utf-8")).hexdigest()[:8]


def nico_comment_to_p(comment: Dict[str, Any], index: int) -> str:
    vpos_ms = comment.get("vposMs", 0) or 0
    time_sec = float(vpos_ms) / 1000.0
    mode, size, color = parse_commands(comment.get("commands", []))
    timestamp = posted_at_to_timestamp(comment.get("postedAt"))
    uid = user_hash(comment.get("userId"))
    danmaku_id = comment.get("id") or comment.get("no") or index
    return f"{time_sec:.3f},{mode},{size},{color},{timestamp},0,{uid},{danmaku_id}"


def nico_comment_to_dandan_p(comment: Dict[str, Any], index: int) -> str:
    """Dandanplay JSON p format: time,mode,color,userHash,... (no font-size field)."""
    vpos_ms = comment.get("vposMs", 0) or 0
    time_sec = float(vpos_ms) / 1000.0
    mode, _size, color = parse_commands(comment.get("commands", []))
    uid = user_hash(comment.get("userId"))
    return f"{time_sec:.3f},{mode},{color},{uid},0"


def to_dandan_json(comments: List[Dict[str, Any]], *, video_duration: int = 0) -> Dict[str, Any]:
    items = []
    for i, c in enumerate(comments, 1):
        body = c.get("body", "")
        if not body:
            continue
        items.append({"p": nico_comment_to_dandan_p(c, i), "m": str(body)})
    return {"success": True, "count": len(items), "comments": items, "videoDuration": video_duration}


def to_bilibili_xml(comments: List[Dict[str, Any]]) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<i>",
        "<chatserver>chat.bilibili.com</chatserver>",
        "<chatid>0</chatid>",
        "<mission>0</mission>",
        "<maxlimit>0</maxlimit>",
        "<state>0</state>",
        "<real_name>0</real_name>",
        "<source>nico</source>",
    ]
    for i, c in enumerate(comments, 1):
        body = c.get("body", "")
        if not body:
            continue
        p = nico_comment_to_p(c, i)
        text = escape(str(body), {'"': "&quot;"})
        lines.append(f'<d p="{p}">{text}</d>')
    lines.append("</i>")
    return "\n".join(lines)
