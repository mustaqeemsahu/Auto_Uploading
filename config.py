import os
import re

class Config:
    BOT_TOKEN = os.getenv("BOT_TOKEN", "")
    API_ID = int(os.getenv("API_ID", "0"))
    API_HASH = os.getenv("API_HASH", "")
    USER_SESSION = os.getenv("USER_SESSION", "")
    MONGO_URI = os.getenv("MONGO_URI", "")
    MONGO_DB = os.getenv("MONGO_DB", "mahiru_auto_uploader")
    SOURCE_CHANNELS = [x.strip() for x in os.getenv("SOURCE_CHANNELS", "").split(",") if x.strip()]
    # Announcement channel receives the public "Download & Watch" announcement.
    # Keep DESTINATION_CHANNEL as the fallback anime episode channel.
    DESTINATION_CHANNEL = os.getenv("DESTINATION_CHANNEL", "")
    ANNOUNCEMENT_CHANNEL = os.getenv("ANNOUNCEMENT_CHANNEL", "") or DESTINATION_CHANNEL
    LOG_CHANNEL = os.getenv("LOG_CHANNEL", "").strip()
    ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
    RENAME_BOT = os.getenv("RENAME_BOT", "@AdvFileRenameBot")
    FILE_STORE_BOT = os.getenv("FILE_STORE_BOT", "@Naruto_AnimeRobot")
    MAIN_CHANNEL_TEXT = os.getenv("MAIN_CHANNEL_TEXT", "")
    MAIN_CHANNEL_URL = os.getenv("MAIN_CHANNEL_URL", "").strip()
    if not MAIN_CHANNEL_URL:
        _main_match = re.search(r"@([A-Za-z0-9_]{5,})", MAIN_CHANNEL_TEXT)
        MAIN_CHANNEL_URL = (
            f"https://t.me/{_main_match.group(1)}" if _main_match else ""
        )
    CHAT_SEARCH_GROUP_URL = os.getenv("CHAT_SEARCH_GROUP_URL", "").strip()
    ANIME_FOLDERS_URL = os.getenv("ANIME_FOLDERS_URL", "").strip()
    DIRECT_SEARCH_BOT_URL = os.getenv("DIRECT_SEARCH_BOT_URL", "").strip()
    # Optional Telegram sticker file_id sent after each announcement.
    POST_STICKER_FILE_ID = os.getenv("POST_STICKER_FILE_ID", "").strip()
    # Season "/finish" batch settings.
    # Dump/batch channel can also be set at runtime with /setbatchchannel.
    BATCH_CHANNEL = os.getenv("BATCH_CHANNEL", "").strip()
    FINISH_RENAME = os.getenv("FINISH_RENAME", "true").lower() == "true"
    FINISH_STEP_TIMEOUT = int(os.getenv("FINISH_STEP_TIMEOUT", "1800"))
    # A normal queue job (new episode, /post, /directpost) stuck longer than this
    # is skipped so the queue moves on to the next anime.
    QUEUE_JOB_TIMEOUT = int(os.getenv("QUEUE_JOB_TIMEOUT", "1800"))
    # Optional extra link shown in the "join our network" post.
    ADULT_CHANNEL_URL = os.getenv("ADULT_CHANNEL_URL", "").strip()
    BATCH_TIMEOUT = int(os.getenv("BATCH_TIMEOUT", "120"))
    MAX_QUALITY_JOBS = int(os.getenv("MAX_QUALITY_JOBS", "8"))
    BOT_TIMEOUT = int(os.getenv("BOT_TIMEOUT", "240"))
    JOIN_CHANNELS_AUTOMATICALLY = os.getenv("JOIN_CHANNELS_AUTOMATICALLY", "false").lower() == "true"
    ALLOWED_JOIN_DOMAINS = {"t.me", "telegram.me"}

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
            missing.append("SOURCE_CHANNELS")
        if not cls.ADMIN_IDS:
            missing.append("ADMIN_IDS")
        if missing:
            raise RuntimeError("Missing environment variables: " + ", ".join(missing))
