"""Mahiru configuration.

Only the SECRETS must be set as environment variables (Render / .env):
    BOT_TOKEN, API_ID, API_HASH, USER_SESSION, MONGO_URI
    (optional) HINDI_MONGO_URI  - a different MongoDB cluster for the Hindi data

Everything else is a normal setting: edit it right here in this file.
Any value can still be overridden by an environment variable of the same name,
so older Render setups keep working.
"""
import os
import re


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------
def _get(name, default=""):
    value = os.getenv(name)
    return value.strip() if value and value.strip() else default


def _int(name, default):
    try:
        return int(_get(name, str(default)))
    except ValueError:
        return default


def _float(name, default):
    try:
        return float(_get(name, str(default)))
    except (TypeError, ValueError):
        return float(default)


def _bool(name, default):
    return _get(name, "true" if default else "false").lower() == "true"


def _list(name, default=""):
    return [x.strip() for x in _get(name, default).split(",") if x.strip()]


class Config:
    # ==================================================================
    # 1) SECRETS - environment variables only
    # ==================================================================
    BOT_TOKEN = _get("BOT_TOKEN")
    API_ID = _int("API_ID", 0)
    API_HASH = _get("API_HASH")
    USER_SESSION = _get("USER_SESSION")
    MONGO_URI = _get("MONGO_URI")

    # ==================================================================
    # 2) ENGLISH FLOW - edit here
    # ==================================================================
    MONGO_DB = _get("MONGO_DB", "mahiru_auto_uploader")
    ADMIN_IDS = {int(x) for x in _list("ADMIN_IDS", "8887017815")}

    SOURCE_CHANNELS = _list("SOURCE_CHANNELS", "-1003587289513")
    # Fallback anime channel, and the public announcement channel.
    DESTINATION_CHANNEL = _get("DESTINATION_CHANNEL", "-1006060245328")
    ANNOUNCEMENT_CHANNEL = _get("ANNOUNCEMENT_CHANNEL", "-1004231972035") or DESTINATION_CHANNEL
    LOG_CHANNEL = _get("LOG_CHANNEL", "-1005687567816")           # can also be set with /setlogchannel
    BATCH_CHANNEL = _get("BATCH_CHANNEL", "-1006070147341")       # can also be set with /setbatchchannel

    RENAME_BOT = _get("RENAME_BOT", "@AdvFileRenameBot")
    FILE_STORE_BOT = _get("FILE_STORE_BOT", "@MasterRengokuRobot")

    # ==================================================================
    # 3) BRANDING / LINKS (used by both English and Hindi posts)
    # ==================================================================
    PROVIDER_USERNAME = _get("PROVIDER_USERNAME", "@Anime_Stream_Zone")
    MAIN_CHANNEL_TEXT = _get("MAIN_CHANNEL_TEXT", "")
    MAIN_CHANNEL_URL = _get("MAIN_CHANNEL_URL", "https://t.me/Anime_Stream_Zone")
    if not MAIN_CHANNEL_URL:
        _main_match = re.search(r"@([A-Za-z0-9_]{5,})", MAIN_CHANNEL_TEXT)
        MAIN_CHANNEL_URL = f"https://t.me/{_main_match.group(1)}" if _main_match else ""
    CHAT_SEARCH_GROUP_URL = _get("CHAT_SEARCH_GROUP_URL", "https://t.me/+-76M5yVFh9oyMjc0")
    ANIME_FOLDERS_URL = _get("ANIME_FOLDERS_URL", "https://t.me/+5kjokmWxv-Q2Y2U0")
    ADULT_CHANNEL_URL = _get("ADULT_CHANNEL_URL", "https://t.me/Adult_Stream_Zone")
    DIRECT_SEARCH_BOT_URL = _get("DIRECT_SEARCH_BOT_URL", "https://t.me/MahiruAnimeBot?start")
    # Optional Telegram sticker file_id sent after each post (or use /setpoststicker).
    POST_STICKER_FILE_ID = _get("POST_STICKER_FILE_ID", "")

    # Button colours on the quality buttons (Telegram: success=green, danger=red,
    # primary=blue). Keys are the lower-case button labels.
    ENGLISH_BUTTON_STYLES = {
        "480p": "success", "720p": "danger", "1080p": "success", "hdrip": "primary",
    }
    HINDI_BUTTON_STYLES = {
        "480p": "danger", "720p": "primary", "1080p": "danger",
        "2160p [4k]": "success", "hdrip": "primary",
    }

    # ==================================================================
    # 4) TIMEOUTS / LIMITS
    # ==================================================================
    FINISH_RENAME = _bool("FINISH_RENAME", True)
    FINISH_STEP_TIMEOUT = _int("FINISH_STEP_TIMEOUT", 1800)
    QUEUE_JOB_TIMEOUT = _int("QUEUE_JOB_TIMEOUT", 1800)
    BATCH_TIMEOUT = _int("BATCH_TIMEOUT", 120)
    MAX_QUALITY_JOBS = _int("MAX_QUALITY_JOBS", 8)
    BOT_TIMEOUT = _int("BOT_TIMEOUT", 240)
    HINDI_RENAME_TIMEOUT = _int("HINDI_RENAME_TIMEOUT", 600)
    JOIN_CHANNELS_AUTOMATICALLY = _bool("JOIN_CHANNELS_AUTOMATICALLY", False)
    ALLOWED_JOIN_DOMAINS = {"t.me", "telegram.me"}

    # ==================================================================
    # 5) HINDI FLOW - fill these in (leave HINDI_SOURCE_CHANNELS empty = Hindi off)
    # ==================================================================
    # Separate database. By default the same MongoDB server is used with its own
    # database name, so Hindi and English data never mix. Set the HINDI_MONGO_URI
    # secret to put Hindi on a completely different cluster.
    HINDI_MONGO_URI = _get("HINDI_MONGO_URI", "") or MONGO_URI
    HINDI_MONGO_DB = _get("HINDI_MONGO_DB", "mahiru_hindi_uploader")

    # Hindi source channel(s) that post "Episode NN | #Added" announcements.
    HINDI_SOURCE_CHANNELS = _list("HINDI_SOURCE_CHANNELS", "-1002856637775")
    # Hindi-only bots (not the English ones).
    HINDI_RENAME_BOT = _get("HINDI_RENAME_BOT", "@TheAutoRenameBot")
    HINDI_FILE_STORE_BOT = _get("HINDI_FILE_STORE_BOT", "@Naruto_AnimeRobot")
    # Batch anime use a separate File Store bot; the rename bot is shared.
    HINDI_BATCH_FILE_STORE_BOT = _get("HINDI_BATCH_FILE_STORE_BOT", "@Sahu_Animebot")
    # Renamed files go here (with the caption below) before the File Store bot.
    HINDI_DUMP_CHANNEL = _get("HINDI_DUMP_CHANNEL", "-1005871982115")
    # Where Hindi posts go when no channel is saved with /addhindichannel.
    HINDI_DESTINATION_CHANNEL = _get("HINDI_DESTINATION_CHANNEL", "-1006060245328")
    HINDI_ANNOUNCEMENT_CHANNEL = _get("HINDI_ANNOUNCEMENT_CHANNEL", "-1003840586433")
    HINDI_BATCH_CHANNEL = _get("HINDI_BATCH_CHANNEL", "-1005914330695")   # or /setbatchchannel hindi ...

    # Audio text of Hindi episode posts ("Audio - Hindi [ Official ]").
    HINDI_AUDIO_LABEL = _get("HINDI_AUDIO_LABEL", "Hindi [ Official ]")
    # Caption of each renamed file in the dump channel.
    # Placeholders: {title} {season} {episode} {quality} {provider} {provider_url}
    HINDI_DUMP_CAPTION = (
        "<blockquote><b>➪ {title} [ Season {season} ]</b></blockquote>\n"
        "<b>┏━━━━━━━━━━━━━━━━━━━━━</b>\n"
        "<b>📟 Episodes - {episode}</b>\n"
        "<b>🌟Quality - {quality}</b>\n"
        "<b>🔊Language - Hindi #Official</b>\n"
        "<b>┗━━━━━━━━━━━━━━━━━━━━━</b>\n"
        "<blockquote><b>Provider ✧ <a href=\"{provider_url}\">{provider}</a> ✧</b></blockquote>"
    )
    # How many recent posts of an anime channel are scanned for an episode, and how
    # often the search is repeated if the videos are not there yet.
    HINDI_SCAN_LIMIT = _int("HINDI_SCAN_LIMIT", 1000)
    HINDI_FIND_RETRIES = _int("HINDI_FIND_RETRIES", 5)
    HINDI_RETRY_DELAY = _int("HINDI_RETRY_DELAY", 120)
    HINDI_STHUMB_DELAY = _float("HINDI_STHUMB_DELAY", 0.8)

    @classmethod
    def validate(cls):
        missing = []
        for key in ("BOT_TOKEN", "API_HASH", "MONGO_URI", "DESTINATION_CHANNEL"):
            if not getattr(cls, key):
                missing.append(key)
        if not cls.API_ID:
            missing.append("API_ID")
        if not cls.USER_SESSION:
            missing.append("USER_SESSION")
        if not cls.SOURCE_CHANNELS:
            missing.append("SOURCE_CHANNELS (config.py)")
        if not cls.ADMIN_IDS:
            missing.append("ADMIN_IDS (config.py)")
        if missing:
            raise RuntimeError("Missing settings: " + ", ".join(missing))
