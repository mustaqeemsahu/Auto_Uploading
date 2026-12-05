import re
from urllib.parse import urlparse, parse_qs

QUALITY_ORDER = ["2160P", "4K", "1080P", "HDRIP", "720P", "480P"]

def normalize_quality(value):
    v = (value or "").upper().replace(" ", "")
    if "2160" in v or "4K" in v:
        return "2160p [4K]"
    if "1080" in v:
        return "1080p"
    if "720" in v:
        return "720p"
    if "480" in v:
        return "480p"
    if "HDRIP" in v:
        return "HDRIP"
    return value or "Unknown"

def parse_episode(text):
    text = text or ""
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    title = lines[0] if lines else "Unknown Anime"

    # Handle structured captions and common filename formats such as S01E06.
    combined = " ".join(lines)
    se = re.search(r"(?i)\bS\s*0*(\d{1,2})\s*[-_. ]*\s*E\s*0*(\d{1,3})\b", combined)
    season_match = re.search(
        r"(?i)\b(?:season|s)\s*[-:# ]*0*(\d{1,2})\b", combined
    )
    episode_match = re.search(
        r"(?i)\b(?:episode|ep|e)\s*[-:# ]*0*(\d{1,3})\b", combined
    )
    season = int(se.group(1)) if se else (
        int(season_match.group(1)) if season_match else None
    )
    episode = int(se.group(2)) if se else (
        int(episode_match.group(1)) if episode_match else None
    )

    # Prefer explicit Title fields; otherwise remove common metadata from first line.
    title_field = re.search(
        r"(?im)^\s*(?:➲\s*)?(?:title|anime)\s*[-:：]\s*(.+?)\s*$", text
    )
    if title_field:
        title = title_field.group(1).strip()
    else:
        title = re.sub(r"(?i)^(?:➲\s*)?(?:title|anime)\s*[-:：]\s*", "", title)
        title = re.sub(r"(?i)\bS\s*0*\d+\s*[-_. ]*\s*E\s*0*\d+\b", "", title)
        title = re.sub(r"(?i)\b(?:season|s)\s*[-:# ]*0*\d+\b", "", title)
        title = re.sub(r"(?i)\b(?:episode|ep|e)\s*[-:# ]*0*\d+\b", "", title)
        title = re.sub(r"(?i)\[[^\]]*(?:480p|720p|1080p|2160p|4k|hdrip|sub|dual|dub)[^\]]*\]", "", title)
        title = re.sub(r"\s+", " ", title).strip(" -|•")
        title = re.sub(r"\s*[-|]\s*[-|]\s*", " - ", title).strip(" -|•")

    low = text.casefold()
    if ("dual" in low
            or ("japanese" in low and "english" in low
                and ("+" in low or "dual audio" in low))
            or ("japanese" in low and "english dub" in low)):
        audio = "Japanese + English [Dual Audio]"
    elif re.search(r"\bhindi\b", low) and re.search(r"\bdub\b", low):
        audio = "Hindi Dub"
    elif re.search(r"\benglish\b", low) and re.search(r"\bdub\b", low):
        audio = "English Dub"
    elif re.search(r"\bjapanese\b", low) and re.search(r"\b(?:sub|subtitle)\b", low):
        audio = "Japanese [English Sub]"
    elif re.search(r"\benglish\b", low) and re.search(r"\b(?:sub|subtitle)\b", low):
        audio = "Japanese [English Sub]"
    else:
        audio = "Japanese [English Sub]"

    return {
        "title": (title or "Unknown Anime")[:150],
        "season": season,
        "episode": episode,
        "audio": audio,
    }

def episode_key(info):
    return "|".join([
        re.sub(r"\W+", "", info["title"].lower()),
        str(info.get("season") or 0),
        str(info.get("episode") or 0),
        info["audio"].lower()
    ])

def get_buttons(message):
    """Return every inline button, retaining its exact row/column and action."""
    found = []
    rows = getattr(message, "buttons", None) or []
    for row_i, row in enumerate(rows):
        for col_i, button in enumerate(row):
            label = (getattr(button, "text", "") or "").strip()
            if not label:
                continue
            url = getattr(button, "url", None)
            data = getattr(button, "data", None)
            found.append({
                "label": label,
                "url": url,
                "row": row_i,
                "col": col_i,
                "has_callback": data is not None,
                "callback_data": data,
            })
    return found

def is_quality(label):
    return bool(re.search(r"(?i)(2160|4k|1080|720|480|hdrip)", label or ""))

def parse_tme_url(url):
    if not url:
        return None
    parsed = urlparse(url)
    host = parsed.netloc.lower().split(":")[0]
    if host not in ("t.me", "www.t.me", "telegram.me", "www.telegram.me"):
        return None
    path = [p for p in parsed.path.split("/") if p]
    if not path:
        return None
    if path[0] == "c" and len(path) >= 3:
        return {"kind": "private_post", "channel": int("-100" + path[1]), "message_id": int(path[2])}
    query = parse_qs(parsed.query)
    if path[0].startswith("+") or path[0] == "joinchat":
        invite_hash = path[0][1:] if path[0].startswith("+") else (
            path[1] if len(path) > 1 else ""
        )
        post_values = query.get("post", [])
        if post_values and str(post_values[0]).isdigit():
            return {
                "kind": "invite_post",
                "hash": invite_hash,
                "message_id": int(post_values[0]),
            }
        return {"kind": "invite", "hash": invite_hash}
    if len(path) >= 2 and path[1].isdigit():
        return {"kind": "public_post", "channel": path[0], "message_id": int(path[1])}
    if "start" in query:
        return {"kind": "bot_start", "bot": path[0], "payload": query["start"][0]}
    return {"kind": "public_channel", "channel": path[0]}
