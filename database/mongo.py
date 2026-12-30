from motor.motor_asyncio import AsyncIOMotorClient
from bson import ObjectId
from bson.errors import InvalidId
from datetime import datetime, timezone

# Collections that /data is allowed to browse and clean.
COLLECTIONS = (
    "episodes", "posters", "episode_posters", "anime_channels",
    "settings", "source_cursors", "finish_jobs", "jobs", "season_stickers",
    "source_channels",
)

class MongoStore:
    def __init__(self, uri, db_name):
        self.client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=15000)
        self.db = self.client[db_name]

    async def connect(self):
        await self.client.admin.command("ping")
        await self.db.episodes.create_index("episode_key", unique=True)
        await self.db.jobs.create_index([("status", 1), ("created_at", 1)])
        await self.db.posters.create_index("anime_key", unique=True)
        await self.db.finish_jobs.create_index("job_key", unique=True)
        await self.db.source_channels.create_index("anime_key", unique=True)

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

    async def reset_episode_for_redo(self, key):
        """Clear generated links and publish markers so an episode can be rebuilt."""
        previous = await self.get_episode(key)
        now = datetime.now(timezone.utc)
        await self.db.episodes.update_one(
            {"episode_key": key},
            {
                "$set": {"status": "processing", "updated_at": now, "redo_requested_at": now},
                "$unset": {
                    "qualities": "", "published_anime_channel_id": "",
                    "published_anime_message_id": "", "announcement_message_id": "",
                    "anime_post_url": "", "episode_sticker_sent": "",
                    "post_sticker_sent": "", "next_episode_notice_sent": "", "last_error": "",
                },
            },
        )
        return previous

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

    async def set_hindi_main_rename_poster(self, file_id):
        await self.db.settings.update_one(
            {"key": "hindi_main_rename_poster"},
            {"$set": {"file_id": file_id}},
            upsert=True,
        )

    async def get_hindi_main_rename_poster(self):
        doc = await self.db.settings.find_one({"key": "hindi_main_rename_poster"})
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


    # ------------------------------------------------------------------
    # Anime channel management (/animechannels, /delchannel)
    # ------------------------------------------------------------------
    async def delete_anime_channel(self, anime_name):
        key = self.normalize_anime_key(anime_name)
        res = await self.db.anime_channels.delete_one({"anime_key": key})
        return res.deleted_count > 0

    async def delete_anime_channels_by_channel(self, channel_id):
        res = await self.db.anime_channels.delete_many({"channel_id": str(channel_id)})
        return res.deleted_count

    # The "next episode" reminder that sits right before the next quality post.
    # Only channels saved with /addanimechannel get one.
    async def set_channel_notice(self, anime_name, channel_id, message_id):
        key = self.normalize_anime_key(anime_name)
        notice = {"channel_id": str(channel_id), "message_id": int(message_id)}
        await self.db.anime_channels.update_one(
            {"anime_key": key},
            {
                "$set": {
                    "notice_channel_id": str(channel_id),
                    "notice_message_id": int(message_id),
                    "updated_at": datetime.now(timezone.utc),
                },
                "$addToSet": {"notice_message_ids": notice},
            },
        )

    async def get_channel_notices(self, anime_name):
        key = self.normalize_anime_key(anime_name)
        doc = await self.db.anime_channels.find_one({"anime_key": key})
        if not doc:
            return []
        notices = doc.get("notice_message_ids") or []
        if notices:
            return [
                (item.get("channel_id") or doc.get("notice_channel_id") or doc.get("channel_id"),
                 int(item["message_id"]))
                for item in notices if item.get("message_id")
            ]
        if doc.get("notice_message_id"):
            return [(
                doc.get("notice_channel_id") or doc.get("channel_id"),
                int(doc["notice_message_id"]),
            )]
        return []

    async def get_channel_notice(self, anime_name):
        notices = await self.get_channel_notices(anime_name)
        return notices[-1] if notices else None

    async def clear_channel_notice(self, anime_name):
        key = self.normalize_anime_key(anime_name)
        await self.db.anime_channels.update_one(
            {"anime_key": key},
            {"$unset": {
                "notice_channel_id": "",
                "notice_message_id": "",
                "notice_message_ids": "",
            }},
        )

    # ------------------------------------------------------------------
    # Posters (/viewposter, /delposter)
    # ------------------------------------------------------------------
    async def list_posters(self):
        """Every poster the bot can use, as one flat list."""
        out = []
        async for d in self.db.posters.find({}).sort("anime_key", 1):
            out.append({"coll": "posters", "id": str(d["_id"]), "kind": "anime",
                        "label": f"🖼 {d.get('anime_key')}", "file_id": d.get("file_id")})
        async for d in self.db.episode_posters.find({}).sort("episode", 1):
            out.append({"coll": "episode_posters", "id": str(d["_id"]), "kind": "episode",
                        "label": f"🎞 Episode {int(d.get('episode', 0)):02d}",
                        "file_id": d.get("file_id")})
        names = {"default_poster": "⭐ Default poster", "next_episode_poster": "📅 Next-episode poster",
                 "network_poster": "🌐 Network (join us) poster"}
        async for d in self.db.settings.find({"key": {"$in": list(names)}}):
            if d.get("file_id"):
                out.append({"coll": "settings", "id": str(d["_id"]), "kind": "setting",
                            "label": names[d["key"]], "file_id": d["file_id"]})
        return out

    async def find_poster(self, oid):
        for entry in await self.list_posters():
            if entry["id"] == str(oid):
                return entry
        return None

    async def delete_poster_entry(self, entry):
        oid = self._oid(entry["id"])
        if oid is None:
            return False
        res = await self.db[entry["coll"]].delete_one({"_id": oid})
        return res.deleted_count > 0

    async def delete_anime_poster(self, anime_name):
        res = await self.db.posters.delete_one({"anime_key": self.normalize_anime_key(anime_name)})
        return res.deleted_count > 0

    async def delete_episode_poster(self, episode_number):
        res = await self.db.episode_posters.delete_one({"episode": int(episode_number)})
        return res.deleted_count > 0

    async def delete_setting_poster(self, key):
        res = await self.db.settings.delete_one({"key": key})
        return res.deleted_count > 0

    # ------------------------------------------------------------------
    # Batch (dump) channel + /finish jobs
    # ------------------------------------------------------------------
    async def set_batch_channel(self, channel_id):
        await self.db.settings.update_one(
            {"key": "batch_channel"},
            {"$set": {"channel_id": str(channel_id)}},
            upsert=True,
        )

    async def get_batch_channel(self):
        doc = await self.db.settings.find_one({"key": "batch_channel"})
        return doc.get("channel_id") if doc else None

    async def get_finish_job(self, job_key):
        return await self.db.finish_jobs.find_one({"job_key": job_key})

    async def reset_finish_job(self, job_key, title, season, batch_channel):
        now = datetime.now(timezone.utc)
        await self.db.finish_jobs.update_one(
            {"job_key": job_key},
            {"$set": {
                "job_key": job_key, "title": title, "season": season,
                "batch_channel": str(batch_channel), "items": {}, "stickers": {},
                "batches": {}, "stages": {}, "status": "running",
                "created_at": now, "updated_at": now,
            }},
            upsert=True,
        )
        return await self.get_finish_job(job_key)

    async def save_finish_item(self, job_key, item_key, message_id):
        await self.db.finish_jobs.update_one(
            {"job_key": job_key},
            {"$set": {f"items.{item_key}": int(message_id),
                      "updated_at": datetime.now(timezone.utc)}},
        )

    async def save_finish_sticker(self, job_key, quality_key, message_id):
        await self.db.finish_jobs.update_one(
            {"job_key": job_key},
            {"$set": {f"stickers.{quality_key}": int(message_id),
                      "updated_at": datetime.now(timezone.utc)}},
        )

    async def save_finish_batch(self, job_key, quality_key, link, first_id, last_id):
        await self.db.finish_jobs.update_one(
            {"job_key": job_key},
            {"$set": {f"batches.{quality_key}": {"link": link, "first": int(first_id),
                                                   "last": int(last_id)},
                      "updated_at": datetime.now(timezone.utc)}},
        )

    async def mark_finish_stage(self, job_key, stage):
        await self.db.finish_jobs.update_one(
            {"job_key": job_key},
            {"$set": {f"stages.{stage}": True, "updated_at": datetime.now(timezone.utc)}},
        )

    async def clear_finish_stage(self, job_key, stage):
        await self.db.finish_jobs.update_one(
            {"job_key": job_key},
            {"$unset": {f"stages.{stage}": ""},
             "$set": {"updated_at": datetime.now(timezone.utc)}},
        )

    async def clear_finish_stages(self, job_key):
        await self.db.finish_jobs.update_one(
            {"job_key": job_key}, {"$set": {"stages": {}}})

    async def complete_finish_job(self, job_key):
        await self.db.finish_jobs.update_one(
            {"job_key": job_key},
            {"$set": {"status": "done", "updated_at": datetime.now(timezone.utc)}},
        )

    # Season-finish extras: per-season sticker, end-of-season sticker, network poster.
    async def set_season_sticker(self, season, file_id):
        await self.db.season_stickers.update_one(
            {"season": int(season)},
            {"$set": {"file_id": file_id, "updated_at": datetime.now(timezone.utc)}},
            upsert=True,
        )

    async def get_season_sticker(self, season):
        doc = await self.db.season_stickers.find_one({"season": int(season)})
        return doc.get("file_id") if doc else None

    async def set_end_sticker(self, file_id):
        await self.db.settings.update_one(
            {"key": "end_sticker"}, {"$set": {"file_id": file_id}}, upsert=True)

    async def get_end_sticker(self):
        doc = await self.db.settings.find_one({"key": "end_sticker"})
        return doc.get("file_id") if doc else None

    async def set_network_poster(self, file_id):
        await self.db.settings.update_one(
            {"key": "network_poster"}, {"$set": {"file_id": file_id}}, upsert=True)

    async def get_network_poster(self):
        doc = await self.db.settings.find_one({"key": "network_poster"})
        return doc.get("file_id") if doc else None

    # ------------------------------------------------------------------
    # Generic database browser (/data)
    # ------------------------------------------------------------------
    @staticmethod
    def _oid(value):
        try:
            return ObjectId(str(value))
        except (InvalidId, TypeError):
            return None

    @staticmethod
    def _check(coll):
        if coll not in COLLECTIONS:
            raise ValueError(f"Unknown collection: {coll}")

    async def count_docs(self, coll):
        self._check(coll)
        return await self.db[coll].count_documents({})

    async def list_docs(self, coll, skip=0, limit=8, sort_field="_id", direction=-1):
        self._check(coll)
        cursor = self.db[coll].find({}).sort(sort_field, direction).skip(skip).limit(limit)
        return await cursor.to_list(length=limit)

    async def get_doc(self, coll, oid):
        self._check(coll)
        oid = self._oid(oid)
        return await self.db[coll].find_one({"_id": oid}) if oid else None

    async def delete_doc(self, coll, oid):
        self._check(coll)
        oid = self._oid(oid)
        if oid is None:
            return False
        res = await self.db[coll].delete_one({"_id": oid})
        return res.deleted_count > 0

    async def clear_collection(self, coll):
        self._check(coll)
        res = await self.db[coll].delete_many({})
        return res.deleted_count

    # ------------------------------------------------------------------
    # Source anime channels learned through the link-sharing bot (Hindi flow)
    # ------------------------------------------------------------------
    async def set_source_channel(self, anime_name, channel_id):
        key = self.normalize_anime_key(anime_name)
        await self.db.source_channels.update_one(
            {"anime_key": key},
            {"$set": {
                "anime_name": anime_name.strip(),
                "channel_id": str(channel_id),
                "updated_at": datetime.now(timezone.utc),
            }},
            upsert=True,
        )

    async def get_source_channel(self, anime_name):
        key = self.normalize_anime_key(anime_name)
        doc = await self.db.source_channels.find_one({"anime_key": key})
        return doc.get("channel_id") if doc else None

    async def delete_source_channel(self, anime_name):
        key = self.normalize_anime_key(anime_name)
        res = await self.db.source_channels.delete_one({"anime_key": key})
        return res.deleted_count > 0

    async def list_source_channels(self, limit=200):
        cursor = self.db.source_channels.find({}).sort("anime_name", 1).limit(limit)
        return await cursor.to_list(length=limit)
