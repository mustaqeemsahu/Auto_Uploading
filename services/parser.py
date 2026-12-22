import re
from urllib.parse import urlparse, parse_qs

QUALITY_ORDER = ["2160P", "4K", "1080P", "HDRIP", "720P", "480P"]

def _normalize_quality_label(value):
    """Convert decorative Unicode button labels to plain searchable text."""
    import unicodedata
    text = unicodedata.normalize("NFKC", str(value or ""))
    # Reuse the caption normalizer for small-cap letters (e.g. ʜᴅʀɪᴘ).
    normalizer = globals().get("_normalize_caption_text")
    if normalizer:
        text = normalizer(text)
    # Remove invisible formatting/variation characters and whitespace.
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufe0e\ufe0f]", "", text)
    return re.sub(r"\s+", "", text).casefold()


def normalize_quality(value):
    v = _normalize_quality_label(value)
    if "2160" in v or "4k" in v:
        return "2160p [4K]"
    if "1080" in v:
        return "1080p"
    if "720" in v:
        return "720p"
    if "480" in v:
        return "480p"
    if "hdrip" in v or "hd-rip" in v or "hd_rip" in v:
        return "HDRIP"
    return value or "Unknown"

def _normalize_caption_text(text):
    """Normalize mathematical bold and small-cap Unicode used in captions."""
    import unicodedata
    text = unicodedata.normalize("NFKC", text or "")
    return text.translate(str.maketrans({
        "ᴀ":"a", "ʙ":"b", "ᴄ":"c", "ᴅ":"d", "ᴇ":"e", "ꜰ":"f",
        "ɢ":"g", "ʜ":"h", "ɪ":"i", "ᴊ":"j", "ᴋ":"k", "ʟ":"l",
        "ᴍ":"m", "ɴ":"n", "ᴏ":"o", "ᴘ":"p", "ǫ":"q", "ʀ":"r",
        "ꜱ":"s", "ᴛ":"t", "ᴜ":"u", "ᴠ":"v", "ᴡ":"w", "x":"x",
        "ʏ":"y", "ᴢ":"z",
    }))


def parse_episode(text):
    text = text or ""
    normalized = _normalize_caption_text(text)
    lines = [x.strip() for x in normalized.splitlines() if x.strip()]
    original_lines = [x.strip() for x in text.splitlines() if x.strip()]
    title = original_lines[0] if original_lines else "Unknown Anime"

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
        r"(?im)^\s*(?:➲\s*)?(?:title|anime)\s*[-:：]\s*(.+?)\s*$", normalized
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

    low = normalized.casefold()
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
    """Return inline buttons from Telethon's wrapper or raw reply_markup."""
    found = []
    seen = set()

    def add(button, row_i, col_i):
        # Telethon MessageButton exposes convenient properties, while raw TL
        # keyboard buttons keep their data under the wrapped .button object.
        raw = getattr(button, "button", None) or button
        label = (
            getattr(button, "text", None)
            or getattr(raw, "text", None)
            or getattr(raw, "label", None)
            or ""
        )
        label = str(label).strip()
        if not label:
            return
        url = getattr(button, "url", None) or getattr(raw, "url", None)
        if isinstance(url, bytes):
            url = url.decode("utf-8", errors="ignore")
        data = getattr(button, "data", None) or getattr(raw, "data", None)
        identity = (label, str(url or ""), repr(data), row_i, col_i)
        if identity in seen:
            return
        seen.add(identity)
        found.append({
            "label": label,
            "url": url,
            "row": row_i,
            "col": col_i,
            "has_callback": data is not None,
            "callback_data": data,
        })

    # First use Telethon's high-level MessageButton objects.
    rows = getattr(message, "buttons", None) or []
    for row_i, row in enumerate(rows):
        for col_i, button in enumerate(row):
            add(button, row_i, col_i)

    # Also inspect the raw TL reply_markup. This covers versions / message
    # wrappers where .buttons is absent or does not expose the URL property.
    markup = getattr(message, "reply_markup", None)
    raw_rows = getattr(markup, "rows", None) or []
    for row_i, row in enumerate(raw_rows):
        for col_i, button in enumerate(getattr(row, "buttons", None) or []):
            add(button, row_i, col_i)

    return found


def get_message_links(message):
    """Extract visible and hidden Telegram links from message text/entities."""
    links = []
    raw = getattr(message, "message", "") or ""
    for entity in getattr(message, "entities", None) or []:
        url = getattr(entity, "url", None)  # MessageEntityTextUrl
        if url:
            links.append(url)
            continue
        offset = getattr(entity, "offset", None)
        length = getattr(entity, "length", None)
        if offset is not None and length is not None:
            candidate = raw[offset:offset + length]
            if candidate.startswith(("http://", "https://", "t.me/")):
                links.append(candidate if "://" in candidate else "https://" + candidate)

    links.extend(re.findall(r"https?://[^\s<>]+|(?<![\w/])t\.me/[^\s<>]+", raw, flags=re.I))
    for button in get_buttons(message):
        if button.get("url"):
            links.append(button["url"])

    cleaned = []
    for link in links:
        link = str(link).rstrip(".,);]}")
        if link and link not in cleaned:
            cleaned.append(link)
    return cleaned

def is_quality(label):
    normalized = _normalize_quality_label(label)
    return bool(re.search(r"(2160|4k|1080|720|480|hdrip|hd-rip|hd_rip)", normalized))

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


def parse_own_post(text):
    """Read Title / Season / Episode / Audio from an episode post.

    Handles Mahiru's own posts ("➪ Title - X", "✧ Season - 01") and other common
    hand-made styles: "Name ➪ X", "Season = 04", "Episode : 3", "Ep 3 ...".
    Telethon returns the caption as plain text, so quote/bold formatting is gone.
    """
    text = text or ""
    normalized = _normalize_caption_text(text)
    sep = r"\s*[-:：=➪➜→»—–]+\s*"

    def field(*names):
        label = "|".join(names)
        match = re.search(rf"(?im)^\W*(?:{label}){sep}(.+?)\s*$", normalized)
        return match.group(1).strip() if match else None

    def number(value):
        match = re.search(r"\d+", value or "")
        return int(match.group(0)) if match else None

    title = field("title", "name", "anime")
    season = number(field("season", "seasons"))
    episode = number(field("episodes?", "ep"))
    audio = field("audio", "language", "lang")

    # Fallback for other layouts (e.g. "Bleach S04E03", "Bleach - Episode 3").
    if normalized.strip() and (not title or season is None or episode is None):
        generic = parse_episode(text)
        if not title and generic["title"] != "Unknown Anime":
            title = generic["title"]
        if season is None:
            season = generic["season"]
        if episode is None:
            episode = generic["episode"]

    if not audio and normalized.strip():
        audio = parse_episode(text)["audio"]  # detects dual / dub / sub keywords

    return {"title": title, "season": season, "episode": episode, "audio": audio}


def quality_rank(label):
    """Stable quality order used by /finish: 480p, 720p, 1080p, HDRip, 4K."""
    label = (label or "").upper().replace(" ", "")
    if "480" in label:
        return 0
    if "720" in label:
        return 1
    if "1080" in label:
        return 2
    if "HDRIP" in label:
        return 3
    if "2160" in label or "4K" in label:
        return 4
    return 5


# ----------------------------------------------------------------------
# Hindi source support
# ----------------------------------------------------------------------
_SEPARATOR_LINE = re.compile(r"^[\W_]+$")
_ARROW_LINE = re.compile(r"^\s*[➜➔➤→➲➪▶▸»>]+\s*(.+?)\s*$")


def parse_hindi_post(text):
    """Read a Hindi source-channel announcement.

        ➜ Naruto Shippuden [S19]
        ────────────────────
        Episode 01 | #Added
        [Click Here To Watch & Download]

    Returns {"title", "season", "episode"} or None when the text is not an
    episode announcement.  A missing [Sxx] tag is treated as season 1.
    """
    normalized = _normalize_caption_text(text or "")
    lines = [x.strip() for x in normalized.splitlines() if x.strip()]
    if not lines:
        return None

    title_line = None
    for line in lines:
        match = _ARROW_LINE.match(line)
        if match:
            title_line = match.group(1)
            break
    if title_line is None:
        for line in lines:
            if _SEPARATOR_LINE.match(line):
                continue
            if re.match(r"(?i)^episode\b", line):
                continue
            title_line = line
            break
    if not title_line:
        return None

    season = None
    season_match = re.search(r"\[\s*S(?:eason)?\s*0*(\d{1,2})\s*\]", title_line, re.I)
    if season_match:
        season = int(season_match.group(1))
    else:
        loose = re.search(r"(?i)\bseason\s*0*(\d{1,2})\b", normalized)
        if loose:
            season = int(loose.group(1))
    title = re.sub(r"\[\s*S(?:eason)?\s*0*\d{1,2}\s*\]", "", title_line, flags=re.I)
    title = re.sub(r"\s+", " ", title).strip(" -|•:")

    # Read every number from the Episode line, e.g. "Episode 02 & 03 | #Added".
    episode_line = next(
        (line for line in lines if re.match(r"(?i)^episode\b", line.strip())),
        "",
    )
    if not episode_line:
        episode_line = normalized
    episode_part = re.split(r"(?i)\|\s*#?added\b", episode_line, maxsplit=1)[0]
    episode_part = re.sub(r"(?i)^episode\b", "", episode_part, count=1)
    episode_numbers = [
        int(value) for value in re.findall(r"(?<!\d)\d{1,4}(?!\d)", episode_part)
    ]
    if not title or not episode_numbers:
        return None
    episode_numbers = list(dict.fromkeys(episode_numbers))
    return {
        "title": title[:150],
        "season": season if season is not None else 1,
        "episode": episode_numbers[0],
        "episodes": episode_numbers,
    }


def parse_hindi_video_caption(text):
    """Read the caption of a video inside a Hindi anime channel.

        ▸ SEASON: 01 EPISODE - 09
        ♪ Audio : Hindi | #Official
        • Quality : 480P | [SD]

    Returns (season, episode, quality_label_or_None) or None.
    """
    normalized = _normalize_caption_text(text or "")
    match = re.search(
        r"(?i)season\W*0*(\d{1,2})\W*episode\W*0*(\d{1,4})", normalized
    )
    if match:
        season, episode = int(match.group(1)), int(match.group(2))
    else:
        match = re.search(r"(?i)\bS\s*0*(\d{1,2})\s*E\s*0*(\d{1,4})\b", normalized)
        if match:
            season, episode = int(match.group(1)), int(match.group(2))
        else:
            ep_only = re.search(r"(?i)\bepisode\W*0*(\d{1,4})\b", normalized)
            if not ep_only:
                return None
            season, episode = None, int(ep_only.group(1))

    quality = None
    q_match = re.search(r"(?im)^\W*quality\s*[:：\-]\s*(.+?)\s*$", normalized)
    if q_match:
        label = normalize_quality(q_match.group(1))
        if label != q_match.group(1) and label != "Unknown":
            quality = label
    return season, episode, quality


def quality_from_height(height):
    """Fallback when a caption carries no Quality line."""
    if not height:
        return None
    if height >= 2000:
        return "2160p [4K]"
    if height >= 1000:
        return "1080p"
    if height >= 700:
        return "720p"
    if height >= 400:
        return "480p"
    return None
