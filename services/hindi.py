"""Hindi anime flow.

Source channel post  ->  link-sharing bot  ->  anime channel (cached by anime name)
  ->  find S/E videos per quality  ->  poster + /sthumb in the Hindi rename bot
  ->  each quality: rename bot -> dump channel (new caption) -> Hindi File Store bot
  ->  the same publishing as English (MahiruPipeline.publish_if_ready).

Everything here uses its own queue, rename bot, file store bot and dump channel, so
it never blocks (or mixes with) the English uploader.
"""
import asyncio
import html
import io
import logging
import re
from difflib import SequenceMatcher

from telethon import events
from telethon.errors import FloodWaitError
from telethon.tl.types import InputMessagesFilterPhotos

from config import Config
from services.parser import (
    episode_key, get_message_links, parse_tme_url, quality_rank,
    parse_hindi_post, parse_hindi_video_caption, quality_from_height, normalize_quality,
)
from services.telegram_bots import BotAutomation, is_video_message

log = logging.getLogger(__name__)


class _SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


class HindiUploader:
    def __init__(self, pipeline):
        self.pipeline = pipeline
        self.client = pipeline.client
        self.store = pipeline.hindi_store   # Hindi database (+ shared posters/stickers)
        self.flow = BotAutomation(
            self.client, Config.HINDI_RENAME_BOT, Config.HINDI_FILE_STORE_BOT
        )
        self.queue = asyncio.Queue()
        self.queued = set()
        self.handlers = []
        self.worker = None
        self.enabled = False
        self.stopping = False
        self.dump_entity = None

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    async def start(self):
        if not Config.HINDI_SOURCE_CHANNELS:
            log.info("Hindi flow disabled (HINDI_SOURCE_CHANNELS is empty)")
            return
        missing = [
            name for name in ("HINDI_RENAME_BOT", "HINDI_FILE_STORE_BOT", "HINDI_DUMP_CHANNEL")
            if not getattr(Config, name)
        ]
        if missing:
            log.error("Hindi flow disabled, missing variables: %s", ", ".join(missing))
            return

        self.enabled = True
        self.stopping = False
        self.worker = asyncio.create_task(self._worker(), name="mahiru-hindi-queue")

        resolved = []
        for source in Config.HINDI_SOURCE_CHANNELS:
            entity = await self.client.get_entity(
                int(source) if source.lstrip("-").isdigit() else source
            )
            cursor = await self.store.get_source_cursor(entity.id)
            if not cursor:
                latest = await self.client.get_messages(entity, limit=1)
                if latest:
                    await self.store.set_source_cursor(entity.id, latest[0].id)
                    log.info("Hindi cursor initialised at %s for %s",
                             latest[0].id, getattr(entity, "title", entity.id))
            handler = self._make_handler()
            self.client.add_event_handler(handler, events.NewMessage(chats=entity))
            self.handlers.append(handler)
            resolved.append(entity)
            log.info("Monitoring Hindi source channel: %s (%s)",
                     getattr(entity, "title", "source"), entity.id)

        for entity in resolved:
            await self._catch_up(entity)

    async def stop(self):
        self.stopping = True
        for handler in self.handlers:
            self.client.remove_event_handler(handler)
        self.handlers.clear()
        if self.worker:
            self.worker.cancel()
            try:
                await self.worker
            except asyncio.CancelledError:
                pass
            self.worker = None

    def _make_handler(self):
        async def handler(event):
            if self.pipeline.app.bot_data.get("paused"):
                return
            try:
                await self.enqueue_source(event.message)
            except Exception:
                log.exception("Could not enqueue Hindi source post %s", event.message.id)
        return handler

    async def _catch_up(self, entity):
        cursor = await self.store.get_source_cursor(entity.id)
        messages = []
        async for message in self.client.iter_messages(
            entity, limit=None, min_id=cursor, reverse=True
        ):
            messages.append(message)
        if messages:
            log.info("Queueing %s missed Hindi source posts", len(messages))
        for message in messages:
            await self.enqueue_source(message)

    # ------------------------------------------------------------------
    # queue
    # ------------------------------------------------------------------
    @staticmethod
    def _source_id(message):
        peer = getattr(message, "peer_id", None)
        channel_id = getattr(peer, "channel_id", None)
        return int(channel_id) if channel_id is not None else int(message.chat_id)

    async def enqueue_source(self, message):
        key = (self._source_id(message), int(message.id))
        if key in self.queued:
            return False
        self.queued.add(key)
        await self.queue.put({"kind": "source", "message": message, "key": key})
        log.info("Queued Hindi source post %s (queue size %s)", message.id, self.queue.qsize())
        return True

    async def enqueue_link(self, url, notify_chat_id=None):
        await self.queue.put({"kind": "link", "url": url, "notify_chat_id": notify_chat_id})
        return self.queue.qsize()

    async def enqueue_episode(self, title, season, episode, notify_chat_id=None, redo=False):
        """Queue an explicit Hindi episode without requiring a source announcement."""
        await self.queue.put({
            "kind": "episode", "title": str(title).strip(),
            "season": int(season), "episode": int(episode),
            "notify_chat_id": notify_chat_id, "redo": bool(redo),
        })
        return self.queue.qsize()

    async def _notify(self, job, text):
        chat_id = job.get("notify_chat_id")
        if chat_id:
            try:
                await self.pipeline.app.bot.send_message(chat_id=chat_id, text=str(text)[:4000])
            except Exception:
                log.exception("Could not notify admin about Hindi job")

    async def _worker(self):
        log.info("Hindi queue worker started")
        while not self.stopping:
            job = await self.queue.get()
            try:
                if job["kind"] == "source":
                    message = job["message"]
                    try:
                        while True:
                            try:
                                if not self.pipeline.app.bot_data.get("paused"):
                                    await self.pipeline._with_timeout(
                                        self.process_source_post(message),
                                        f"Hindi source post {message.id}",
                                    )
                                break
                            except FloodWaitError as exc:
                                log.warning("FloodWait %ss in Hindi flow", exc.seconds)
                                await asyncio.sleep(exc.seconds)
                    except Exception as exc:
                        log.exception("Hindi source post %s failed", message.id)
                        await self.pipeline._notify_log(
                            f"⚠️ Hindi upload error\nSource message: {message.id}\n"
                            f"Error: {type(exc).__name__}: {exc}\n"
                            "The Hindi queue will continue with the next post."
                        )
                    finally:
                        await self.store.set_source_cursor(
                            self._source_id(message), message.id
                        )
                        self.queued.discard(job["key"])
                elif job["kind"] == "link":
                    await self.pipeline._with_timeout(
                        self.process_link(job["url"]), f"/hindipost {job['url']}"
                    )
                    await self._notify(job, "Hindi /hindipost job finished.")
                elif job["kind"] == "episode":
                    info = {
                        "title": job["title"], "season": job["season"],
                        "episode": job["episode"], "audio": Config.HINDI_AUDIO_LABEL,
                    }
                    result = await self.pipeline._with_timeout(
                        self._process_episode(
                            info, {"bot": None, "poster": None}, None,
                            redo=job.get("redo", False),
                        ),
                        f"/hpost {job['title']} S{job['season']:02d}E{job['episode']:02d}",
                    )
                    if result == "already_published":
                        await self._notify(
                            job,
                            "⚠️ This Hindi episode is already uploaded.\n"
                            "Nothing was changed. Use /hpost Anime Name S01E01 redo "
                            "when you want to upload it again.",
                        )
                    else:
                        await self._notify(
                            job,
                            "✅ Hindi /hpost episode finished successfully."
                            if result else "⚠️ Hindi /hpost finished without confirmation.",
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("Hindi %s job failed", job.get("kind"))
                await self.pipeline._notify_log(
                    f"⚠️ Hindi job failed\nError: {type(exc).__name__}: {exc}"
                )
                await self._notify(job, f"Hindi job failed: {type(exc).__name__}: {exc}")
            finally:
                self.queue.task_done()

    # ------------------------------------------------------------------
    # reading the source announcement
    # ------------------------------------------------------------------
    @staticmethod
    def _bot_link(links):
        for link in links:
            parsed = parse_tme_url(link)
            if parsed and parsed.get("kind") == "bot_start":
                return parsed
        return None

    async def read_post(self, message):
        """Return dict(title, season, episode, bot, poster) or None for non-episode posts.

        Works whether the title/episode text sits in the post itself or in the
        post it replies to, and whether the poster is attached to the post or
        to the replied post.
        """
        parsed = parse_hindi_post(message.message or "")
        reply = None
        if getattr(message, "is_reply", False) and (
            not parsed
            or not self._bot_link(get_message_links(message))
            or getattr(message, "photo", None) is None
        ):
            try:
                reply = await message.get_reply_message()
            except Exception:
                reply = None
        if not parsed and reply is not None:
            parsed = parse_hindi_post(reply.message or "")
        if not parsed:
            return None

        bot = self._bot_link(get_message_links(message))
        if not bot and reply is not None:
            bot = self._bot_link(get_message_links(reply))
        poster = getattr(message, "photo", None)
        if poster is None and reply is not None:
            poster = getattr(reply, "photo", None)
        return dict(parsed, bot=bot, poster=poster)

    # ------------------------------------------------------------------
    # anime channel lookup
    # ------------------------------------------------------------------
    async def _entity_from_id(self, channel_id):
        try:
            return await self.client.get_entity(int(channel_id))
        except Exception:
            return await self.flow._resolve_channel(channel_id)

    async def _discover_channel(self, title, bot):
        if not bot:
            raise RuntimeError(
                f"{title}: the post has no link-sharing bot link and no saved channel."
            )
        entity = await self.flow.channel_from_link_bot(
            "@" + bot["bot"], bot["payload"], title_hint=title
        )
        channel_id = self.flow.peer_id_of(entity)
        await self.store.set_source_channel(title, channel_id)
        log.info("Saved Hindi channel for %s: %s", title, channel_id)
        await self.pipeline._notify_log(
            f"🔗 Saved Hindi source channel for {title}: {channel_id}"
        )
        return entity

    async def _saved_channel_id(self, title):
        saved = await self.store.get_source_channel(title)
        if saved:
            return saved
        # Older entries may include a trailing language tag or punctuation.
        def clean(value):
            value = re.sub(r"[^a-z0-9]+", " ", (value or "").casefold())
            value = re.sub(r"\b(hindi|dubbed|dub|4k)\b", " ", value)
            return " ".join(value.split())
        wanted = clean(title)
        best_id, best_score, best_name = None, 0.0, None
        try:
            for item in await self.store.list_source_channels(500):
                name = item.get("anime_name", "")
                candidate = clean(name)
                score = SequenceMatcher(None, wanted, candidate).ratio()
                if wanted and (wanted in candidate or candidate in wanted):
                    score = max(score, 0.94)
                if score > best_score:
                    best_id, best_score, best_name = item.get("channel_id"), score, name
        except Exception:
            log.exception("Could not search saved Hindi anime-channel mappings")
        if best_id and best_score >= 0.84:
            log.info("Matched Hindi channel mapping %r to %r (%.2f)", title, best_name, best_score)
            return best_id
        return None

    async def _anime_channel(self, title, bot):
        saved = await self._saved_channel_id(title)
        if saved:
            try:
                return await self._entity_from_id(saved), True
            except Exception as exc:
                log.warning("Saved Hindi channel %s for %s unusable (%s); re-discovering",
                            saved, title, exc)
        return await self._discover_channel(title, bot), False

    async def _find_videos(self, entity, season, episode):
        """{quality_label: video_message} for one episode, newest post per quality."""
        found = {}
        async for message in self.client.iter_messages(entity, limit=Config.HINDI_SCAN_LIMIT):
            if not is_video_message(message):
                continue
            meta = parse_hindi_video_caption(message.message or "")
            if not meta:
                continue
            m_season, m_episode, label = meta
            if m_episode != episode or (m_season is not None and m_season != season):
                continue
            if not label:
                label = quality_from_height(getattr(getattr(message, "file", None), "height", None))
            if not label:
                log.info("Skipping video %s: quality not recognised", message.id)
                continue
            found.setdefault(label, message)
        return found

    async def collect_direct_season_posts(self, entity, start_id, season, last_id=None):
        """Collect direct Hindi video posts (no quality buttons) for a whole season.

        Anime channels commonly publish one video message per quality, with the
        season/episode/quality written in the video caption. The preceding text-only
        episode heading is accepted as the start link; videos after it are scanned.
        """
        episodes = {}
        kwargs = {"min_id": max(0, int(start_id) - 1), "reverse": True, "limit": None}
        if last_id:
            kwargs["max_id"] = int(last_id) + 1
        inspected = 0
        async for message in self.client.iter_messages(entity, **kwargs):
            inspected += 1
            if not is_video_message(message):
                continue
            meta = parse_hindi_video_caption(message.message or "")
            if not meta:
                continue
            m_season, episode, label = meta
            if m_season is not None and int(m_season) != int(season):
                continue
            if not label:
                label = quality_from_height(
                    getattr(getattr(message, "file", None), "height", None)
                )
            if not label:
                log.info("Hindi season scan: video %s has no readable quality", message.id)
                continue
            label = normalize_quality(label)
            if label == "Unknown":
                continue
            bucket = episodes.setdefault(int(episode), {"qualities": {}, "audio": Config.HINDI_AUDIO_LABEL})
            # Prefer the newest direct video for a duplicate quality.
            bucket["qualities"][label] = {
                "label": label,
                "_direct_message": message,
            }
        log.info(
            "Hindi direct season scan: channel=%s start_id=%s season=%s inspected=%s episodes=%s",
            getattr(entity, "id", entity), start_id, season, inspected, sorted(episodes),
        )
        return episodes

    async def _find_with_retries(self, entity, season, episode):
        for attempt in range(1, Config.HINDI_FIND_RETRIES + 1):
            found = await self._find_videos(entity, season, episode)
            if found:
                return found
            log.info("Hindi S%02dE%02d not in channel yet (attempt %s/%s)",
                     season, episode, attempt, Config.HINDI_FIND_RETRIES)
            if attempt < Config.HINDI_FIND_RETRIES:
                await asyncio.sleep(Config.HINDI_RETRY_DELAY)
        return {}

    async def _db_poster(self, title):
        """The /setposter image of this anime, downloaded so Telethon can send it."""
        file_id = await self.store.get_poster(title)
        if not file_id:
            return None
        try:
            tg_file = await self.pipeline.app.bot.get_file(file_id)
            data = bytes(await tg_file.download_as_bytearray())
        except Exception as exc:
            log.warning("Could not download the saved poster of %s: %s", title, exc)
            return None
        buffer = io.BytesIO(data)
        buffer.name = "poster.jpg"
        return buffer

    async def _default_db_poster(self):
        file_id = await self.store.get_default_poster()
        if not file_id:
            return None
        try:
            tg_file = await self.pipeline.app.bot.get_file(file_id)
            data = bytes(await tg_file.download_as_bytearray())
        except Exception as exc:
            log.warning("Could not download the Hindi default poster: %s", exc)
            return None
        buffer = io.BytesIO(data)
        buffer.name = "hindi-default-poster.jpg"
        return buffer

    async def _poster_for(self, post, entity=None):
        # Explicit poster on the source post wins, then anime-specific /setposter,
        # then the Hindi-wide /defaultposter. Never use an arbitrary first channel photo.
        poster = await self._db_poster(post["title"])
        if poster is not None:
            return poster
        poster = await self._default_db_poster()
        if poster is not None:
            return poster
        return post.get("poster")

    async def set_thumbnail_for(self, title, entity=None):
        """Set the configured Hindi anime poster before /hfinish renaming."""
        poster = await self._db_poster(title)
        if poster is None:
            poster = await self._default_db_poster()
        if poster is None:
            raise RuntimeError("no Hindi anime poster found; use /setposter or /defaultposter")
        await self.flow.set_thumbnail(poster, send_command=True, command_delay=0.8)

    async def _dump(self):
        if self.dump_entity is None:
            self.dump_entity = await self.flow._resolve_channel(Config.HINDI_DUMP_CHANNEL)
        return self.dump_entity

    @staticmethod
    def _caption(info, label):
        provider = Config.PROVIDER_USERNAME
        values = dict(
            title=html.escape(str(info["title"])),
            season=f"{int(info['season']):02d}",
            episode=f"{int(info['episode']):02d}",
            quality=html.escape(str(label)),
            provider=html.escape(provider),
            provider_url="https://t.me/" + provider.lstrip("@"),
        )
        return Config.HINDI_DUMP_CAPTION.format_map(_SafeDict(values))[:1000]

    # ------------------------------------------------------------------
    # main job
    # ------------------------------------------------------------------
    async def process_link(self, url):
        parsed = parse_tme_url(url)
        if not parsed or parsed["kind"] not in ("public_post", "private_post"):
            raise RuntimeError("Give a link to a Hindi source-channel post, e.g. https://t.me/channel/123")
        entity = await self.flow._resolve_channel(parsed["channel"])
        message = await self.client.get_messages(entity, ids=parsed["message_id"])
        if not message:
            raise RuntimeError("That Hindi source post was not found.")
        if not await self.process_source_post(message):
            raise RuntimeError("That post is not a Hindi episode announcement.")

    async def process_source_post(self, message):
        post = await self.read_post(message)
        if not post:
            log.info("Hindi source post %s is not an episode announcement; skipped", message.id)
            return False
        info = {
            "title": post["title"], "season": post["season"],
            "episode": post["episode"], "audio": Config.HINDI_AUDIO_LABEL,
        }
        return await self._process_episode(info, post, message)

    async def _process_episode(self, info, post=None, message=None, redo=False):
        post = post or {"bot": None, "poster": None}
        info = dict(info)
        info.setdefault("audio", Config.HINDI_AUDIO_LABEL)
        key = episode_key(info)
        existing = await self.store.get_episode(key)
        # A normal /hpost is idempotent. Add the explicit `redo` flag to rebuild it.
        if (
            not redo and existing
            and existing.get("status") == "published"
            and existing.get("published_anime_message_id")
            and existing.get("announcement_message_id")
            and existing.get("anime_post_url")
        ):
            log.info("Hindi episode already published to both channels: %s", key)
            return "already_published"

        if redo and existing:
            # Remove the old recorded posts first; if deletion is denied, keep going
            # and report it, rather than blocking the requested re-upload.
            old_anime_channel = existing.get("published_anime_channel_id")
            old_anime_message = existing.get("published_anime_message_id")
            old_announcement_message = existing.get("announcement_message_id")
            if old_anime_channel and old_anime_message:
                deleted = await self.pipeline._delete_channel_message(
                    old_anime_channel, old_anime_message
                )
                if not deleted:
                    await self.pipeline._notify_log(
                        f"⚠️ Hindi redo: could not delete old episode post "
                        f"{old_anime_message} in {old_anime_channel}; publishing a fresh copy anyway."
                    )
            if old_announcement_message:
                announcement_channel = (
                    Config.HINDI_ANNOUNCEMENT_CHANNEL
                    or Config.ANNOUNCEMENT_CHANNEL
                    or Config.DESTINATION_CHANNEL
                )
                deleted = await self.pipeline._delete_channel_message(
                    announcement_channel, old_announcement_message
                )
                if not deleted:
                    await self.pipeline._notify_log(
                        f"⚠️ Hindi redo: could not delete old announcement post "
                        f"{old_announcement_message} in {announcement_channel}; "
                        "publishing a fresh copy anyway."
                    )
            await self.store.reset_episode_for_redo(key)
            log.info("Hindi redo requested; cleared saved links and publish state: %s", key)

        await self.store.create_episode(key, {
            "title": info["title"], "season": info["season"],
            "episode": info["episode"], "audio": info["audio"],
            "source_chat_id": getattr(message, "chat_id", None),
            "source_message_id": getattr(message, "id", None),
            "status": "processing",
        })
        # create_episode uses $setOnInsert, so explicitly reset old/stale states.
        await self.store.set_status(key, "processing")
        label = f"{info['title']} S{info['season']:02d}E{info['episode']:02d} (Hindi)"

        entity, from_cache = await self._anime_channel(info["title"], post.get("bot"))
        log.info("%s: resolved anime channel %s (saved_mapping=%s)",
                 label, getattr(entity, "id", entity), from_cache)
        found = await self._find_with_retries(entity, info["season"], info["episode"])
        if not found and from_cache and post.get("bot"):
            fresh = await self._discover_channel(info["title"], post["bot"])
            if self.flow.peer_id_of(fresh) != self.flow.peer_id_of(entity):
                entity = fresh
                found = await self._find_with_retries(entity, info["season"], info["episode"])
        if not found:
            await self.store.set_status(key, "partial", "Episode videos not found in anime channel")
            raise RuntimeError(f"{label}: no matching videos found in saved anime channel {getattr(entity, 'id', '')}.")
        log.info("%s: found qualities %s", label, list(found))

        poster = await self._poster_for(post, entity)
        if poster is None:
            raise RuntimeError(f"{label}: no poster found; use /setposter {info['title']} or /defaultposter.")
        await self.flow.set_thumbnail(poster, send_command=True, command_delay=0.8)

        dump = await self._dump()
        failures = []
        for quality in sorted(found, key=quality_rank):
            doc = await self.store.get_episode(key)
            saved_quality = (doc or {}).get("qualities", {}).get(quality) or {}
            if saved_quality.get("link"):
                log.info("Skipping already stored Hindi quality with link: %s", quality)
                continue
            await self.store.set_status(key, "processing")
            try:
                source_video = found[quality]
                try:
                    renamed = await self.flow.rename(source_video)
                except Exception as exc:
                    if "forward" in type(exc).__name__.lower() or "restricted" in str(exc).lower():
                        raise RuntimeError(
                            "This anime channel blocks forwarding (protected content); "
                            "it cannot be sent to the rename bot."
                        ) from exc
                    raise
                caption = self._caption(info, quality)
                dump_message = await self.flow.send_to_dump(dump, renamed, caption)
                link = await self.flow.store_link(dump_message)
                await self.store.update_quality(key, quality, link, renamed.message or "")
                log.info("Completed Hindi quality %s", quality)
            except Exception as exc:
                failures.append(f"{quality}: {exc}")
                await self.store.set_status(key, "partial", str(exc))
                log.exception("Hindi quality %s failed; moving on", quality)
                continue

        final_doc = await self.store.get_episode(key) or {}
        final_qualities = {
            name: item for name, item in (final_doc.get("qualities") or {}).items()
            if isinstance(item, dict) and item.get("link")
        }
        if not final_qualities:
            details = "; ".join(failures) if failures else "No usable quality links were generated."
            await self.store.set_status(key, "partial", details)
            raise RuntimeError(f"{label}: no quality was successfully processed. {details}")

        published = await self.pipeline.publish_if_ready(key, hindi=True)
        if not published:
            await self.store.set_status(key, "partial", "Publishing did not complete")
            raise RuntimeError(f"{label}: quality links exist, but destination publishing did not complete.")

        verified = await self.store.get_episode(key) or {}
        if not (
            verified.get("published_anime_message_id")
            and verified.get("announcement_message_id")
            and verified.get("anime_post_url")
        ):
            await self.store.set_status(key, "partial", "Destination post verification failed")
            raise RuntimeError(f"{label}: publish step returned without confirming both destination posts.")

        if failures:
            await self.pipeline._notify_log(
                f"⚠️ {label} published with missing quality links:\n" + "\n".join(failures)
            )
        return True
