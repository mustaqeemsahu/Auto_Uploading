from motor.motor_asyncio import AsyncIOMotorClient
from datetime import datetime, timezone

class MongoStore:
    def __init__(self, uri, db_name):
        self.client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=15000)
        self.db = self.client[db_name]

    async def connect(self):
        await self.client.admin.command("ping")
        await self.db.episodes.create_index("episode_key", unique=True)
        await self.db.jobs.create_index([("status", 1), ("created_at", 1)])
        await self.db.posters.create_index("anime_key", unique=True)

    async def close(self):
        self.client.close()

    async def get_episode(self, key):
        return await self.db.episodes.find_one({"episode_key": key})

    async def create_episode(self, key, data):
        now = datetime.now(timezone.utc)
        await self.db.episodes.update_one(
            {"episode_key": key},
            {"$setOnInsert": {
                "episode_key": key, "qualities": {}, "status": "queued",
                "created_at": now, **data
            }},
            upsert=True
        )
        return await self.get_episode(key)

    async def update_quality(self, key, quality, link, renamed_caption=""):
        await self.db.episodes.update_one(
            {"episode_key": key},
            {"$set": {
                f"qualities.{quality}": {"link": link, "caption": renamed_caption},
                "updated_at": datetime.now(timezone.utc)
            }}
        )

    async def set_status(self, key, status, error=None):
        values = {"status": status, "updated_at": datetime.now(timezone.utc)}
        if error:
            values["last_error"] = str(error)[:1000]
        await self.db.episodes.update_one({"episode_key": key}, {"$set": values})

    async def list_pending(self, limit=20):
        cursor = self.db.episodes.find(
            {"status": {"$in": ["queued", "processing", "partial", "error"]}}
        ).sort("created_at", 1).limit(limit)
        return await cursor.to_list(length=limit)

    async def set_poster(self, anime_key, file_id):
        anime_key = self.normalize_anime_key(anime_key)
        await self.db.posters.update_one(
            {"anime_key": anime_key},
            {"$set": {"file_id": file_id}},
            upsert=True
        )

    async def get_poster(self, anime_key):
        anime_key = self.normalize_anime_key(anime_key)
        doc = await self.db.posters.find_one({"anime_key": anime_key})
        return doc.get("file_id") if doc else None


    async def set_default_poster(self, file_id):
        await self.db.settings.update_one(
            {"key": "default_poster"},
            {"$set": {"file_id": file_id}},
            upsert=True,
        )

    async def get_default_poster(self):
        doc = await self.db.settings.find_one({"key": "default_poster"})
        return doc.get("file_id") if doc else None


    @staticmethod
    def normalize_anime_key(name):
        import re
        return re.sub(r"\s+", " ", (name or "").strip().casefold())

    async def set_episode_poster(self, episode_number, file_id):
        await self.db.episode_posters.update_one(
            {"episode": int(episode_number)},
            {"$set": {"file_id": file_id, "updated_at": datetime.now(timezone.utc)}},
            upsert=True,
        )

    async def get_episode_poster(self, episode_number):
        if episode_number is None:
            return None
        doc = await self.db.episode_posters.find_one({"episode": int(episode_number)})
        return doc.get("file_id") if doc else None

    async def set_anime_channel(self, anime_name, channel_id):
        key = self.normalize_anime_key(anime_name)
        await self.db.anime_channels.update_one(
            {"anime_key": key},
            {"$set": {
                "anime_name": anime_name.strip(),
                "channel_id": str(channel_id),
                "updated_at": datetime.now(timezone.utc),
            }},
            upsert=True,
        )

    async def get_anime_channel(self, anime_name):
        key = self.normalize_anime_key(anime_name)
        doc = await self.db.anime_channels.find_one({"anime_key": key})
        return doc.get("channel_id") if doc else None

    async def list_anime_channels(self, limit=50):
        cursor = self.db.anime_channels.find({}).sort("anime_name", 1).limit(limit)
        return await cursor.to_list(length=limit)

    async def set_anime_post(self, episode_key, anime_channel_id, anime_message_id, anime_post_url):
        await self.db.episodes.update_one(
            {"episode_key": episode_key},
            {"$set": {
                "published_anime_channel_id": str(anime_channel_id),
                "published_anime_message_id": int(anime_message_id),
                "anime_post_url": anime_post_url,
                "updated_at": datetime.now(timezone.utc),
            }},
        )

    async def set_announcement_post(self, episode_key, announcement_message_id):
        await self.db.episodes.update_one(
            {"episode_key": episode_key},
            {"$set": {
                "announcement_message_id": int(announcement_message_id),
                "updated_at": datetime.now(timezone.utc),
            }},
        )

    async def mark_post_sticker_sent(self, episode_key):
        await self.db.episodes.update_one(
            {"episode_key": episode_key},
            {"$set": {
                "post_sticker_sent": True,
                "updated_at": datetime.now(timezone.utc),
            }},
        )

    async def set_published_posts(self, episode_key, anime_channel_id, anime_message_id,
                                  announcement_message_id, anime_post_url):
        await self.db.episodes.update_one(
            {"episode_key": episode_key},
            {"$set": {
                "published_anime_channel_id": str(anime_channel_id),
                "published_anime_message_id": anime_message_id,
                "announcement_message_id": announcement_message_id,
                "anime_post_url": anime_post_url,
                "status": "published",
                "updated_at": datetime.now(timezone.utc),
            }},
        )


    async def set_post_sticker(self, file_id):
        await self.db.settings.update_one(
            {"key": "post_sticker"},
            {"$set": {"file_id": file_id}},
            upsert=True,
        )

    async def get_post_sticker(self):
        doc = await self.db.settings.find_one({"key": "post_sticker"})
        return doc.get("file_id") if doc else None

    async def set_next_episode_poster(self, file_id):
        await self.db.settings.update_one(
            {"key": "next_episode_poster"},
            {"$set": {"file_id": file_id}},
            upsert=True,
        )

    async def get_next_episode_poster(self):
        doc = await self.db.settings.find_one({"key": "next_episode_poster"})
        return doc.get("file_id") if doc else None

    async def mark_episode_sticker_sent(self, episode_key):
        await self.db.episodes.update_one(
            {"episode_key": episode_key},
            {"$set": {"episode_sticker_sent": True,
                      "updated_at": datetime.now(timezone.utc)}},
        )

    async def mark_next_episode_notice_sent(self, episode_key):
        await self.db.episodes.update_one(
            {"episode_key": episode_key},
            {"$set": {"next_episode_notice_sent": True,
                      "updated_at": datetime.now(timezone.utc)}},
        )


    async def get_source_cursor(self, source_id):
        doc = await self.db.source_cursors.find_one({"source_id": str(source_id)})
        return int(doc.get("message_id", 0)) if doc else 0

    async def set_source_cursor(self, source_id, message_id):
        await self.db.source_cursors.update_one(
            {"source_id": str(source_id)},
            {"$max": {"message_id": int(message_id)},
             "$set": {"updated_at": datetime.now(timezone.utc)}},
            upsert=True,
        )

    async def set_log_channel(self, channel_id):
        await self.db.settings.update_one(
            {"key": "log_channel"},
            {"$set": {"channel_id": str(channel_id)}},
            upsert=True,
        )

    async def get_log_channel(self):
        doc = await self.db.settings.find_one({"key": "log_channel"})
        return doc.get("channel_id") if doc else None
