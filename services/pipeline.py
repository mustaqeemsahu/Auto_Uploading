import asyncio
import html
import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError

from config import Config
from services.parser import (
    parse_episode, episode_key, get_buttons, get_message_links, is_quality, parse_tme_url,
    parse_own_post, normalize_quality, quality_rank,
)
from services.telegram_bots import BotAutomation
from services.hindi import HindiUploader
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

log = logging.getLogger(__name__)


_SMALL_CAPS = str.maketrans({
    "a":"ᴀ","b":"ʙ","c":"ᴄ","d":"ᴅ","e":"ᴇ","f":"ꜰ","g":"ɢ",
    "h":"ʜ","i":"ɪ","j":"ᴊ","k":"ᴋ","l":"ʟ","m":"ᴍ","n":"ɴ",
    "o":"ᴏ","p":"ᴘ","q":"ǫ","r":"ʀ","s":"ꜱ","t":"ᴛ","u":"ᴜ",
    "v":"ᴠ","w":"ᴡ","x":"x","y":"ʏ","z":"ᴢ",
    "A":"ᴀ","B":"ʙ","C":"ᴄ","D":"ᴅ","E":"ᴇ","F":"ꜰ","G":"ɢ",
    "H":"ʜ","I":"ɪ","J":"ᴊ","K":"ᴋ","L":"ʟ","M":"ᴍ","N":"ɴ",
    "O":"ᴏ","P":"ᴘ","Q":"ǫ","R":"ʀ","S":"ꜱ","T":"ᴛ","U":"ᴜ",
    "V":"ᴠ","W":"ᴡ","X":"x","Y":"ʏ","Z":"ᴢ",
})


class FinishCancelled(Exception):
    """Raised inside /finish when the admin sends /cancelfinish."""


class MahiruPipeline:
    def __init__(self, app, store, hindi_store=None):
        self.app = app
        self.store = store
        self.hindi_store = hindi_store or store
        self.client = TelegramClient(
            StringSession(Config.USER_SESSION), Config.API_ID, Config.API_HASH
        )
        self.flow = BotAutomation(
            self.client, Config.RENAME_BOT, Config.FILE_STORE_BOT
        )
        self.hindi = HindiUploader(self)
        self.lock = asyncio.Lock()  # retained for compatibility with older handlers
        self.handlers = []
        self.queue = asyncio.Queue()
        self.queue_worker = None
        self.queued_source_ids = set()
        self._stopping = False
        self.finish_cancel = False
        self.finish_cancel_hindi = False

    async def start(self):
        await self.client.start()
        self._stopping = False
        self.queue_worker = asyncio.create_task(
            self._queue_worker(), name="mahiru-episode-queue"
        )
        resolved = []
        for source in Config.SOURCE_CHANNELS:
            entity = await self.client.get_entity(
                int(source) if source.lstrip("-").isdigit() else source
            )
            # On the first deployment of cursor tracking, establish a baseline
            # at the latest source post. Future restarts recover only posts that
            # arrived after this baseline, avoiding a flood of old episodes.
            cursor = await self.store.get_source_cursor(entity.id)
            if not cursor:
                latest = await self.client.get_messages(entity, limit=1)
                if latest:
                    await self.store.set_source_cursor(entity.id, latest[0].id)
                    log.info(
                        "Initialized source history cursor at message %s for %s",
                        latest[0].id, getattr(entity, "title", entity.id)
                    )
            handler = self._make_handler(entity)
            self.client.add_event_handler(
                handler, events.NewMessage(chats=entity)
            )
            self.handlers.append(handler)
            resolved.append(entity)
            log.info(
                "Resolved source channel: %s (%s)",
                getattr(entity, "title", getattr(entity, "username", "source")),
                getattr(entity, "id", "unknown"),
            )
        log.info("Monitoring %d source channels", len(self.handlers))

        # Missed source posts use the same FIFO queue as live events and /post jobs.
        for entity in resolved:
            await self.catch_up_source(entity)

        # Hindi flow (own queue, bots and dump channel).
        await self.hindi.start()

    async def stop(self):
        self._stopping = True
        await self.hindi.stop()
        for handler in self.handlers:
            self.client.remove_event_handler(handler)
        self.handlers.clear()
        if self.queue_worker:
            self.queue_worker.cancel()
            try:
                await self.queue_worker
            except asyncio.CancelledError:
                pass
            self.queue_worker = None
        if self.client.is_connected():
            await self.client.disconnect()

    @staticmethod
    def _cursor_source_id(message):
        peer = getattr(message, "peer_id", None)
        channel_id = getattr(peer, "channel_id", None)
        return int(channel_id) if channel_id is not None else int(message.chat_id)

    async def enqueue_source(self, message):
        source_key = (self._cursor_source_id(message), int(message.id))
        if source_key in self.queued_source_ids:
            return False
        self.queued_source_ids.add(source_key)
        await self.queue.put({
            "kind": "source", "message": message, "source_key": source_key
        })
        log.info("Queued source post %s (queue size: %s)", message.id, self.queue.qsize())
        return True

    async def enqueue_post_link(self, url, notify_chat_id=None):
        await self.queue.put({
            "kind": "post_link", "url": url, "notify_chat_id": notify_chat_id
        })
        return self.queue.qsize()

    async def enqueue_direct_post(self, anime_name, season, episode, notify_chat_id=None):
        await self.queue.put({
            "kind": "direct_post", "anime_name": anime_name,
            "season": int(season), "episode": int(episode),
            "notify_chat_id": notify_chat_id
        })
        return self.queue.qsize()

    async def enqueue_finish(self, url, last_url=None, redo=False, notify_chat_id=None,
                             repost=False, hindi=False, anime_name=None):
        await self.queue.put({
            "kind": "finish", "url": url, "last_url": last_url,
            "redo": bool(redo), "repost": bool(repost), "hindi": bool(hindi),
            "anime_name": anime_name, "notify_chat_id": notify_chat_id,
        })
        return self.queue.qsize()

    async def _with_timeout(self, coro, label):
        """Skip a stuck queue item after QUEUE_JOB_TIMEOUT so the queue keeps moving."""
        try:
            return await asyncio.wait_for(coro, timeout=Config.QUEUE_JOB_TIMEOUT)
        except asyncio.TimeoutError:
            raise RuntimeError(
                f"Timed out after {Config.QUEUE_JOB_TIMEOUT // 60} min on {label}. "
                "It was skipped and the queue moved on; it stays in /pending and can "
                "be retried with /post."
            )

    async def _notify_job(self, job, message):
        chat_id = job.get("notify_chat_id")
        if not chat_id:
            return
        try:
            await self.app.bot.send_message(chat_id=chat_id, text=str(message)[:4000])
        except Exception:
            log.exception("Could not send completion message for queued job")

    async def _queue_worker(self):
        log.info("Episode queue worker started")
        while not self._stopping:
            job = await self.queue.get()
            try:
                kind = job.get("kind")
                if kind == "source":
                    message = job["message"]
                    source_id = self._cursor_source_id(message)
                    try:
                        while True:
                            try:
                                if not self.app.bot_data.get("paused"):
                                    await self._with_timeout(
                                        self.process_announcement(message),
                                        f"source post {message.id}",
                                    )
                                break
                            except FloodWaitError as exc:
                                log.warning("Telegram FloodWait: waiting %s seconds", exc.seconds)
                                await asyncio.sleep(exc.seconds)
                    except Exception as exc:
                        log.exception("Source post %s failed; continuing queue", message.id)
                        await self._notify_log(
                            f"⚠️ Mahiru processing error\nSource message: {message.id}\n"
                            f"Error: {type(exc).__name__}: {exc}\n"
                            "The queue will continue with the next post."
                        )
                    finally:
                        # Failed posts do not block later messages; they can be retried with /post.
                        await self.store.set_source_cursor(source_id, message.id)
                        self.queued_source_ids.discard(job.get("source_key"))
                elif kind == "post_link":
                    result = await self._with_timeout(
                        self.post_from_link(job["url"]), f"/post {job['url']}"
                    )
                    if result is False:
                        raise RuntimeError(
                            "The linked post was not published. Check the log for the exact reason."
                        )
                    await self._notify_job(
                        job,
                        "Manual /post completed. Mahiru processed the linked post; "
                        "check the destination and announcement channels for the upload."
                    )
                elif kind == "finish":
                    self.finish_cancel = False
                    await self.finish_season(job)
                elif kind == "direct_post":
                    await self._with_timeout(
                        self.direct_post(
                            job["anime_name"], job["season"], job["episode"]
                        ),
                        f"/directpost {job['anime_name']}",
                    )
                    await self._notify_job(
                        job,
                        f"Manual /directpost job finished: {job['anime_name']} "
                        f"S{job['season']:02d}E{job['episode']:02d}."
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("Queued %s job failed; continuing with next job", job.get("kind"))
                await self._notify_log(
                    f"⚠️ Mahiru queued job failed\nType: {job.get('kind')}\n"
                    f"Error: {type(exc).__name__}: {exc}\nThe queue will continue."
                )
                await self._notify_job(
                    job, f"Job failed: {type(exc).__name__}: {exc}"
                )
            finally:
                self.queue.task_done()

    async def _notify_log(self, message):
        try:
            channel = await self.store.get_log_channel() or Config.LOG_CHANNEL
            if channel:
                body = str(message)[:4000]
                # Permit the small set of intentional HTML tags used by success logs;
                # escape arbitrary diagnostic text so exceptions cannot break parsing.
                if not re.search(r"</?(?:b|a)(?:\s|>)", body, re.I):
                    body = html.escape(body)
                await self.app.bot.send_message(
                    chat_id=int(channel) if str(channel).lstrip("-").isdigit() else channel,
                    text=body,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
        except Exception:
            log.exception("Could not send notification to configured log channel")

    async def catch_up_source(self, entity):
        cursor = await self.store.get_source_cursor(entity.id)
        messages = []
        async for message in self.client.iter_messages(
            entity, limit=None, min_id=cursor, reverse=True
        ):
            messages.append(message)
        if not messages:
            return
        log.info(
            "Queueing %s missed source messages from %s",
            len(messages), getattr(entity, "title", entity.id)
        )
        for message in messages:
            await self.enqueue_source(message)

    def _make_handler(self, entity):
        async def handler(event):
            if self.app.bot_data.get("paused"):
                return
            try:
                await self.enqueue_source(event.message)
            except Exception:
                log.exception("Could not enqueue source post %s", event.message.id)
        return handler

    @staticmethod
    def _has_episode_range(text):
        """Recognise batch ranges such as Episode 01-07, E01–07, or S01E01-07."""
        value = (text or "").translate(str.maketrans({"–": "-", "—": "-", "−": "-"}))
        patterns = (
            r"(?i)\bS\s*0*\d{1,2}\s*[-_. ]*\s*E\s*0*\d{1,3}\s*[-–]\s*0*\d{1,3}\b",
            r"(?i)\b(?:episodes?|eps?|e)\s*[-:# ]*0*\d{1,3}\s*[-–]\s*0*\d{1,3}\b",
        )
        return any(re.search(pattern, value) for pattern in patterns)

    async def _run_detected_batch(self, post, hindi=False):
        channel_id = getattr(post, "chat_id", None)
        if channel_id is None:
            channel_id = getattr(getattr(post, "peer_id", None), "channel_id", None)
            if channel_id is not None:
                channel_id = int("-100" + str(channel_id))
        if channel_id is None:
            raise RuntimeError("Could not determine the channel for the detected batch post.")
        url = await self._channel_post_url(channel_id, post.id)
        await self.finish_season({
            "url": url,
            "hindi": bool(hindi),
            "notify_chat_id": None,
        })

    async def process_announcement(self, announcement, force=False):
        caption = announcement.message or ""
        info = parse_episode(caption)
        buttons = get_buttons(announcement)
        watch = next(
            (button for button in buttons
             if "WATCH" in button["label"].upper() and button.get("url")),
            None,
        )
        watch_url = watch.get("url") if watch else None

        # Some Telethon versions expose the button label but not its URL via
        # MessageButton.url. Inspect the raw TL keyboard as well as caption
        # hyperlinks, then prefer a Telegram post link for WATCH NOW.
        if not watch_url:
            links = get_message_links(announcement)
            watch_url = next(
                (link for link in links if parse_tme_url(link)),
                None,
            )
        if not watch_url:
            log.error(
                "Cannot process source post %s: no supported WATCH URL (buttons=%s, links=%s)",
                announcement.id,
                [(b.get("label"), b.get("url")) for b in buttons],
                get_message_links(announcement),
            )
            raise RuntimeError(
                f"Source post {announcement.id} has no supported WATCH NOW Telegram link. "
                "Open the source post and check that its WATCH NOW button/link points to a Telegram channel or post."
            )

        log.info("Resolved WATCH NOW URL for source post %s: %s", announcement.id, watch_url)
        target_post = await self.open_watch_target(watch_url, info, announcement)

        # Source announcement and target quality post often split metadata.
        # Fill missing season/episode/audio from the target post before keying.
        target_info = parse_episode(getattr(target_post, "message", "") or "")
        if info.get("season") is None:
            info["season"] = target_info.get("season")
        if info.get("episode") is None:
            info["episode"] = target_info.get("episode")
        if info.get("title") in (None, "", "Unknown Anime"):
            info["title"] = target_info.get("title") or info["title"]
        if target_info.get("audio") and info.get("audio") == "Japanese [English Sub]":
            info["audio"] = target_info["audio"]

        if self._has_episode_range(caption):
            log.info(
                "Detected episode batch range in source announcement %s; routing to batch finish",
                announcement.id,
            )
            await self._run_detected_batch(
                target_post,
                hindi=bool(re.search(r"\bhindi\b", caption, re.I)),
            )
            return True

        return await self.process_target_post(info, target_post, announcement, force=force)

    async def process_target_post(self, info, target_post, announcement=None, force=False):
        key = episode_key(info)
        existing = await self.store.get_episode(key)
        if existing and existing.get("status") == "published" and not force:
            log.info("Episode already published: %s", key)
            return False
        if force and existing:
            # A manual /post is an explicit retry/republication request. Clear stale
            # published markers and generated links so the job cannot silently skip.
            await self.store.reset_episode_for_redo(key)
            log.info("Manual /post reset existing episode state for retry: %s", key)

        await self.store.create_episode(key, {
            "title": info["title"],
            "season": info["season"],
            "episode": info["episode"],
            "audio": info["audio"],
            "source_chat_id": getattr(announcement, "chat_id", None),
            "source_message_id": getattr(announcement, "id", getattr(target_post, "id", None)),
            "status": "processing",
        })

        quality_buttons = [
            dict(button, _message=target_post)
            for button in get_buttons(target_post)
            if is_quality(button["label"])
        ]
        if not quality_buttons:
            log.error(
                "No quality buttons detected. Raw inline buttons: %s",
                [(b["label"], b.get("url"), b.get("has_callback"))
                 for b in get_buttons(target_post)]
            )
            raise RuntimeError("WATCH target post has no quality buttons")
        log.info(
            "All source buttons detected: %s",
            [(b["label"], bool(b.get("url")), b.get("has_callback"))
             for b in get_buttons(target_post)]
        )

        # Stable quality order: 480p, 720p, 1080p, HDRip, then higher tiers.
        # Process one quality fully before starting the next one.
        def quality_rank(button):
            label = button["label"].upper().replace(" ", "")
            if "480" in label: return 0
            if "720" in label: return 1
            if "1080" in label: return 2
            if "HDRIP" in label: return 3
            if "2160" in label or "4K" in label: return 4
            return 5

        quality_buttons.sort(key=quality_rank)
        log.info(
            "Detected quality buttons in sequential order: %s",
            [button["label"] for button in quality_buttons],
        )

        # Daily English episodes also need their anime thumbnail set before the
        # first video is forwarded to the rename bot. Anime-specific /setposter
        # wins; the shared /defaultposter is the fallback. Set it once per episode,
        # not once per quality, because the rename bot keeps the selected thumb.
        try:
            await self._set_english_finish_thumbnail(info["title"])
            log.info("English daily thumbnail set for %s", info["title"])
        except Exception as exc:
            log.warning("English daily thumbnail could not be set for %s: %s", info["title"], exc)
            await self._notify_log(
                f"⚠️ Thumbnail could not be set for {info['title']} "
                f"S{info.get('season')}E{info.get('episode')}: {exc}. "
                "Continuing episode upload."
            )

        failures = []
        for button in quality_buttons:
            label = button["label"]
            doc = await self.store.get_episode(key)
            if doc and label in doc.get("qualities", {}):
                log.info("Skipping already stored quality: %s", label)
                continue

            log.info("Sequential processing started: %s", label)
            await self.store.set_status(key, "processing")
            try:
                video = await self.flow.retrieve_quality(button)
                log.info("Retrieved %s video; sending to rename bot", label)
                renamed, link = await self.flow.process_video(video)
                await self.store.update_quality(
                    key, label, link, renamed.message or ""
                )
                log.info("Completed quality %s; File Store link saved", label)
            except Exception as exc:
                failures.append(f"{label}: {exc}")
                await self.store.set_status(key, "partial", str(exc))
                log.exception("Quality %s failed; moving to next quality", label)
                # Sequential means no overlap; continue only after this quality
                # has failed, rather than blocking all remaining qualities.
                continue

        published = await self.publish_if_ready(key)
        if not published:
            raise RuntimeError(
                f"No destination post was created for {info['title']} "
                f"S{info.get('season')}E{info.get('episode')}. "
                "No usable quality links may have been generated, or publishing failed."
            )
        if failures:
            log.warning("Episode completed with quality failures: %s", failures)
            await self._notify_log(
                f"⚠️ {info['title']} S{info.get('season')}E{info.get('episode')} "
                f"finished with missing quality links:\n" + "\n".join(failures)
            )

    async def direct_post(self, anime_name, season, episode):
        """Find a matching WATCH announcement in configured source history."""
        wanted_title = re.sub(r"\W+", "", anime_name.casefold())
        for source in Config.SOURCE_CHANNELS:
            entity = await self.resolve_channel(source)
            async for message in self.client.iter_messages(entity, limit=None):
                text = message.message or ""
                info = parse_episode(text)
                candidate = re.sub(r"\W+", "", info["title"].casefold())
                if (candidate != wanted_title
                        or info.get("season") != int(season)
                        or info.get("episode") != int(episode)):
                    continue
                if any("WATCH" in b["label"].upper() and b.get("url")
                       for b in get_buttons(message)):
                    await self.process_announcement(message)
                    return True
        raise RuntimeError(
            f"Could not find {anime_name} S{int(season):02d}E{int(episode):02d} "
            "in the configured source-channel history."
        )

    async def post_from_link(self, url):
        """Process either a source announcement or a direct quality post link."""
        parsed = parse_tme_url(url)
        if not parsed or parsed["kind"] not in (
            "public_post", "private_post", "invite_post"
        ):
            raise RuntimeError(
                "Provide a Telegram post URL. Private invite links must include "
                "the post parameter, e.g. https://t.me/+INVITE?post=32."
            )
        entity = (
            await self.flow.resolve_invite_channel(url)
            if parsed["kind"] == "invite_post"
            else await self.resolve_channel(parsed["channel"])
        )
        message = await self.client.get_messages(entity, ids=parsed["message_id"])
        if not message:
            raise RuntimeError("The supplied Telegram post could not be found.")
        if any("WATCH" in b["label"].upper() and b.get("url")
               for b in get_buttons(message)):
            return await self.process_announcement(message, force=True)
        if self._has_episode_range(message.message or ""):
            log.info("Detected episode range in /post link %s; routing to batch finish", url)
            await self._run_detected_batch(
                message,
                hindi=bool(re.search(r"\bhindi\b", message.message or "", re.I)),
            )
            return True
        info = parse_episode(message.message or "")
        if info.get("title") in ("Unknown Anime", "") or info.get("episode") is None:
            raise RuntimeError(
                "This post does not contain enough anime/season/episode metadata. "
                "Use a source announcement link or a quality post with its title and SxxExx."
            )
        return await self.process_target_post(info, message, message, force=True)

    async def resolve_channel(self, channel):
        """Resolve public or private channel peers using refreshed Telethon dialogs.

        Bot API channel IDs use -100<raw_id>; Telethon dialog entities expose
        the raw positive channel ID. BotAutomation normalizes that difference
        and refreshes the dialogs so channels joined manually are discoverable.
        """
        return await self.flow._resolve_channel(channel)

    @staticmethod
    def _invite_urls_from_message(message):
        candidates = []
        candidates.extend(
            link for link in get_message_links(message)
            if re.search(r"(?:t\.me|telegram\.me)/(?:\+|joinchat/)", link, re.I)
        )
        # Preserve order while removing duplicates.
        return list(dict.fromkeys(candidates))

    async def open_watch_target(self, url, info, announcement=None):
        parsed = parse_tme_url(url)
        if not parsed:
            raise RuntimeError("Unsupported WATCH NOW URL")
        if parsed["kind"] in ("public_post", "private_post"):
            try:
                entity = await self.resolve_channel(parsed["channel"])
            except RuntimeError:
                joined = False
                if announcement is not None:
                    for invite_url in self._invite_urls_from_message(announcement):
                        joined = await self.flow.join_invite(invite_url)
                        if joined:
                            break
                if not joined:
                    raise RuntimeError(
                        f"Private target channel {parsed['channel']} is not in the "
                        "user session's dialogs. A valid t.me/+invite link is required; "
                        "a t.me/c/<channel>/<message> link alone cannot join a private channel."
                    )
                entity = await self.resolve_channel(parsed["channel"])
            message = await self.client.get_messages(
                entity, ids=parsed["message_id"]
            )
            if not message:
                raise RuntimeError("WATCH NOW target post not found")
            return message
        if parsed["kind"] == "public_channel":
            entity = await self.resolve_channel(parsed["channel"])
            messages = await self.client.get_messages(entity, limit=40)
            return self.find_episode_post(messages, info)
        if parsed["kind"] == "invite_post":
            entity = await self.flow.resolve_invite_channel(url)
            message = await self.client.get_messages(
                entity, ids=parsed["message_id"]
            )
            if not message:
                raise RuntimeError(
                    f"Invite channel was resolved, but post {parsed['message_id']} "
                    "was not found or is not accessible to this account."
                )
            return message
        if parsed["kind"] == "invite":
            await self.flow.join_invite(url)
            raise RuntimeError(
                "The invite has no ?post= message ID. Use a link like "
                "https://t.me/+INVITE?post=32."
            )
        raise RuntimeError("WATCH NOW link is not a supported channel/post URL")

    def find_episode_post(self, messages, info):
        title_tokens = [
            token for token in re.findall(r"\w+", info["title"].lower())
            if len(token) > 2
        ]
        best = None
        best_score = 0
        for message in messages:
            text = (message.message or "").lower()
            score = sum(token in text for token in title_tokens)
            if info["episode"] is not None and re.search(
                rf"\b(?:e|ep|episode)\s*0?{info['episode']}\b", text
            ):
                score += 3
            if info["season"] is not None and re.search(
                rf"\b(?:s|season)\s*0?{info['season']}\b", text
            ):
                score += 2
            if score > best_score and any(
                is_quality(button["label"]) for button in get_buttons(message)
            ):
                best, best_score = message, score
        if not best:
            raise RuntimeError(
                "Could not find matching episode post with quality buttons"
            )
        return best

    async def refresh_quality_buttons(self, key, hindi=False):
        """Edit the existing anime-channel episode post with all saved quality links."""
        store = self.hindi_store if hindi else self.store
        doc = await store.get_episode(key)
        if not doc:
            return False
        channel_id = doc.get("published_anime_channel_id")
        message_id = doc.get("published_anime_message_id")
        if not channel_id or not message_id:
            return False
        qualities = doc.get("qualities") or {}
        styles = Config.HINDI_BUTTON_STYLES if hindi else Config.ENGLISH_BUTTON_STYLES
        rows, current = [], []
        for label, item in sorted(
            qualities.items(), key=lambda pair: quality_rank(pair[0])
        ):
            if not isinstance(item, dict) or not item.get("link"):
                continue
            style = styles.get(str(label).strip().casefold())
            current.append(InlineKeyboardButton(
                str(label), url=item["link"], style=style
            ))
            if len(current) == 3:
                rows.append(current)
                current = []
        if current:
            rows.append(current)
        try:
            await self.app.bot.edit_message_reply_markup(
                chat_id=int(channel_id) if str(channel_id).lstrip("-").isdigit() else channel_id,
                message_id=int(message_id),
                reply_markup=InlineKeyboardMarkup(rows) if rows else None,
            )
            log.info("Updated %s quality buttons on existing post %s", "Hindi" if hindi else "English", message_id)
            return True
        except Exception:
            log.exception("Could not update quality buttons on existing post %s", message_id)
            return False

    async def _channel_post_url(self, channel_id, message_id):
        chat = await self.app.bot.get_chat(channel_id)
        username = getattr(chat, "username", None)
        if username:
            return f"https://t.me/{username}/{message_id}"
        raw_id = str(channel_id)
        if raw_id.startswith("-100"):
            return f"https://t.me/c/{raw_id[4:]}/{message_id}"
        raise RuntimeError(
            f"Cannot build a Telegram post link for channel {channel_id}"
        )

    @staticmethod
    def _html(value):
        return html.escape(str(value if value is not None else ""), quote=True)

    @staticmethod
    def _main_channel_html():
        # Fixed branding requested by the owner; always present on episode posts.
        return (
            '<blockquote>➪ <b>Join Main :</b> '
            '<b><a href="https://t.me/Anime_Stream_Zone">'
            '@Anime_Stream_Zone</a></b>'
            '</blockquote>'
        )

    @staticmethod
    def _linked_info_line(label, url):
        safe_label = html.escape(label, quote=True)
        if url:
            safe_url = html.escape(url.strip(), quote=True)
            return f'<b>{safe_label} : <a href="{safe_url}">Click Here</a></b>'
        return f'<b>{safe_label} : Link not configured</b>'

    async def _delete_channel_message(self, channel, message_id):
        """Delete a message with the bot; fall back to the user session.

        Bots can be refused on older channel messages (Telegram's age limit), while
        the user account, if it is an admin of the channel, can delete any message.
        """
        chat_id = int(channel) if str(channel).lstrip("-").isdigit() else channel
        try:
            await self.app.bot.delete_message(chat_id=chat_id, message_id=int(message_id))
            return True
        except Exception as bot_exc:
            log.warning("Bot could not delete %s/%s (%s); trying user session",
                        channel, message_id, bot_exc)
        try:
            entity = await self.resolve_channel(chat_id)
            await self.client.delete_messages(entity, [int(message_id)])
            return True
        except Exception as exc:
            log.warning("User session could not delete %s/%s: %s", channel, message_id, exc)
            return False

    async def _delete_old_notice(self, anime_name, store=None):
        """Delete the previous 'next episode' reminder of this anime channel."""
        store = store or self.store
        old = await store.get_channel_notice(anime_name)
        if not old:
            return
        channel, message_id = old
        if await self._delete_channel_message(channel, message_id):
            log.info("Deleted old next-episode notice %s in %s", message_id, channel)
        else:
            await self._notify_log(
                f"⚠️ Could not delete the old next-episode post {message_id} in "
                f"{channel} ({anime_name}). Make sure the bot (or the user account) "
                "can delete messages there."
            )
        await store.clear_channel_notice(anime_name)

    async def publish_if_ready(self, key, hindi=False):
        # Hindi episodes live in the Hindi database; English in the main one.
        store = self.hindi_store if hindi else self.store
        doc = await store.get_episode(key)
        if not doc or not doc.get("qualities"):
            log.warning("No generated quality links; destination post not published")
            return False

        if doc.get("status") == "published" and doc.get("announcement_message_id"):
            log.info("Episode already published to both destinations: %s", key)
            return

        info = {
            "title": doc["title"],
            "season": doc.get("season"),
            "episode": doc.get("episode"),
            "audio": doc.get("audio", "Japanese [English Sub]"),
        }
        is_hindi = bool(hindi)
        season = (
            f"{int(info['season']):02d}"
            if info["season"] is not None else "Unknown"
        )
        episode = (
            f"{int(info['episode']):02d}"
            if info["episode"] is not None else "Unknown"
        )

        # The anime-channel caption follows the user's reference: quote blocks,
        # bold labels, and a bold clickable main-channel username.
        caption_parts = [
            f'<blockquote><b>➪ Title - {self._html(info["title"])}</b></blockquote>',
            "━━━━━━━━━━━━━━━━━━",
            f'<b>✧ Season - {self._html(season)}</b>',
            f'<b>✧ Episode - {self._html(episode)}</b>',
            f'<b>✧ Audio - {self._html(info["audio"])}</b>',
            "<b>✧ Quality - Multi Quality</b>",
            "━━━━━━━━━━━━━━━━━━",
        ]
        main_line = self._main_channel_html()
        if main_line:
            caption_parts.append(main_line)
        caption = "\n".join(caption_parts)

        rows = []
        current = []
        for label, item in doc["qualities"].items():
            quality_name = str(label).strip().casefold()
            styles = Config.HINDI_BUTTON_STYLES if is_hindi else Config.ENGLISH_BUTTON_STYLES
            button_style = styles.get(quality_name)
            current.append(
                InlineKeyboardButton(
                    str(label),
                    url=item["link"],
                    style=button_style,
                )
            )
            if len(current) == 3:
                rows.append(current)
                current = []
        if current:
            rows.append(current)
        quality_markup = InlineKeyboardMarkup(rows)

        # Episode channel posts must use /episode N posters, never the anime
        # announcement poster. The default/date poster is the only fallback.
        episode_poster = await store.get_episode_poster(info.get("episode"))
        episode_poster_source = "episode poster" if episode_poster else None
        if not episode_poster:
            episode_poster = await store.get_default_poster()
            if episode_poster:
                episode_poster_source = "default announcement poster fallback"
        if not episode_poster:
            episode_poster = await store.get_next_episode_poster()
            if episode_poster:
                episode_poster_source = "date announcement poster fallback"
        if episode_poster_source and "fallback" in episode_poster_source:
            await self._notify_log(
                f"ℹ️ Episode poster fallback used for {info['title']} "
                f"S{info.get('season')}E{info.get('episode')}: {episode_poster_source}."
            )
        elif not episode_poster:
            await self._notify_log(
                f"⚠️ No episode poster configured for {info['title']} "
                f"S{info.get('season')}E{info.get('episode')}; publishing text."
            )

        # Announcement channel keeps its anime-specific poster, with default fallback.
        announcement_poster = await store.get_poster(info["title"])
        if not announcement_poster:
            announcement_poster = await store.get_default_poster()
        if not announcement_poster:
            announcement_poster = await store.get_next_episode_poster()

        # A channel saved with /addanimechannel gets the full flow:
        #   (delete old reminder) -> quality post -> sticker -> next-episode reminder.
        # Without a saved channel the post goes to DESTINATION_CHANNEL with only
        # the quality post + sticker (no reminder, nothing to delete).
        # Hindi: channel saved with /addhindichannel (Hindi database), else
        # HINDI_DESTINATION_CHANNEL, else DESTINATION_CHANNEL.
        is_hindi = bool(hindi)
        dest_key = info["title"]
        mapped_channel = await store.get_anime_channel(dest_key)
        anime_channel = mapped_channel or (
            (Config.HINDI_DESTINATION_CHANNEL if is_hindi else "")
            or Config.DESTINATION_CHANNEL
        )
        anime_channel = (
            int(anime_channel)
            if str(anime_channel).lstrip("-").isdigit()
            else anime_channel
        )

        # Resume safely if the anime-channel post succeeded but the announcement
        # failed: reuse the saved post instead of publishing a duplicate.
        saved_anime_message_id = doc.get("published_anime_message_id")
        saved_anime_channel_id = doc.get("published_anime_channel_id")
        anime_post_url = doc.get("anime_post_url")

        if saved_anime_message_id and saved_anime_channel_id and anime_post_url:
            anime_channel = (
                int(saved_anime_channel_id)
                if str(saved_anime_channel_id).lstrip("-").isdigit()
                else saved_anime_channel_id
            )
            anime_message_id = int(saved_anime_message_id)
            log.info("Reusing existing anime-channel post %s", anime_message_id)
        else:
            if mapped_channel:
                # Remove last episode's reminder, which sits right before this post.
                await self._delete_old_notice(dest_key, store)
            try:
                if episode_poster:
                    try:
                        anime_post = await self.app.bot.send_photo(
                            chat_id=anime_channel,
                            photo=episode_poster,
                            caption=caption,
                            parse_mode="HTML",
                            reply_markup=quality_markup,
                        )
                    except Exception:
                        log.exception(
                            "Poster send failed in anime channel; falling back to text"
                        )
                        anime_post = await self.app.bot.send_message(
                            chat_id=anime_channel,
                            text=caption,
                            parse_mode="HTML",
                            reply_markup=quality_markup,
                        )
                else:
                    anime_post = await self.app.bot.send_message(
                        chat_id=anime_channel,
                        text=caption,
                        parse_mode="HTML",
                        reply_markup=quality_markup,
                    )
            except Exception:
                log.exception(
                    "Could not publish episode to anime channel %s", anime_channel
                )
                await store.set_status(
                    key, "partial", "Anime-channel publishing failed"
                )
                raise

            anime_message_id = anime_post.message_id
            anime_post_url = await self._channel_post_url(
                anime_channel, anime_message_id
            )
            await store.set_anime_post(
                key, anime_channel, anime_message_id, anime_post_url
            )

        channel_is_set = bool(mapped_channel) and str(anime_channel) == str(mapped_channel)

        # Send the configured poster sticker in the anime channel, between the
        # episode post and the weekly next-episode reminder.
        sticker_file_id = (
            await store.get_post_sticker()
            or Config.POST_STICKER_FILE_ID
        )
        if sticker_file_id and not doc.get("episode_sticker_sent"):
            try:
                await self.app.bot.send_sticker(
                    chat_id=anime_channel,
                    sticker=sticker_file_id,
                )
                await store.mark_episode_sticker_sent(key)
            except Exception:
                log.exception("Anime-channel episode sticker could not be sent")
                await self._notify_log(
                    f"⚠️ Could not send configured episode sticker for "
                    f"{info['title']} S{season}E{episode}."
                )

        if channel_is_set and not doc.get("next_episode_notice_sent"):
            try:
                release_date = (
                    datetime.now(ZoneInfo("Asia/Kolkata")).date()
                    + timedelta(days=7)
                )
                release_label = (
                    f"NEXT {release_date.strftime('%A').upper()} "
                    f"({release_date.strftime('%d-%B').upper()})"
                )
                reminder_caption = "\n".join([
                    f"<blockquote><b>🥷 {'NEXT EPISODE WILL BE RELEASE ON'.translate(_SMALL_CAPS)}</b>\n"
                    f"<b>{self._html(release_label.translate(_SMALL_CAPS))}</b></blockquote>",
                    "<b>==========================</b>",
                    self._linked_info_line("◆ Main Channel", Config.MAIN_CHANNEL_URL),
                    self._linked_info_line("◆ Chat & Search Group", Config.CHAT_SEARCH_GROUP_URL),
                    self._linked_info_line("◆ All Anime Folders", Config.ANIME_FOLDERS_URL),
                    self._linked_info_line("◆ Direct Anime Search Bot", Config.DIRECT_SEARCH_BOT_URL),
                    "<b>==========================</b>",
                    f"<blockquote><b>{'JUST ONE CLICK AWAY TO BECOME PIRATE'.translate(_SMALL_CAPS)}</b></blockquote>",
                ])
                reminder_poster = (
                    await store.get_next_episode_poster()
                    or await store.get_default_poster()
                    or episode_poster
                )
                if reminder_poster:
                    notice = await self.app.bot.send_photo(
                        chat_id=anime_channel,
                        photo=reminder_poster,
                        caption=reminder_caption,
                        parse_mode="HTML",
                    )
                else:
                    notice = await self.app.bot.send_message(
                        chat_id=anime_channel,
                        text=reminder_caption,
                        parse_mode="HTML",
                    )
                # Remember it so the next episode can delete it first.
                await store.set_channel_notice(
                    dest_key, anime_channel, notice.message_id
                )
                await store.mark_next_episode_notice_sent(key)
            except Exception:
                log.exception("Weekly next-episode reminder could not be sent")


        # Announcement caption: anime title itself is a clickable channel link.
        announcement_caption = "\n".join([
            (
                '<blockquote>➪ <b>Title - '
                f'<a href="{self._html(anime_post_url)}">{self._html(info["title"])}</a>'
                '</b></blockquote>'
            ),
            "━━━━━━━━━━━━━━━━━━",
            f'<b>✧ Season - {self._html(season)}</b>',
            f'<b>✧ Episode - {self._html(episode)}</b>',
            f'<b>✧ Audio - {self._html(info["audio"])}</b>',
            "<b>✧ Quality - Multi Quality</b>",
            "━━━━━━━━━━━━━━━━━━",
        ])

        announcement_channel = (
            (Config.HINDI_ANNOUNCEMENT_CHANNEL if is_hindi else "")
            or Config.ANNOUNCEMENT_CHANNEL
            or Config.DESTINATION_CHANNEL
        )
        announcement_markup = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "Click Here To Watch & Download",
                url=anime_post_url,
            )
        ]])

        announcement_message_id = doc.get("announcement_message_id")
        if not announcement_message_id:
            try:
                if announcement_poster:
                    try:
                        announcement_post = await self.app.bot.send_photo(
                            chat_id=announcement_channel,
                            photo=announcement_poster,
                            caption=announcement_caption,
                            parse_mode="HTML",
                            reply_markup=announcement_markup,
                        )
                    except Exception:
                        log.exception(
                            "Announcement poster send failed; falling back to text"
                        )
                        announcement_post = await self.app.bot.send_message(
                            chat_id=announcement_channel,
                            text=announcement_caption,
                            parse_mode="HTML",
                            reply_markup=announcement_markup,
                        )
                else:
                    announcement_post = await self.app.bot.send_message(
                        chat_id=announcement_channel,
                        text=announcement_caption,
                        parse_mode="HTML",
                        reply_markup=announcement_markup,
                    )
            except Exception:
                log.exception(
                    "Could not publish episode announcement to %s",
                    announcement_channel,
                )
                await store.set_status(
                    key, "partial", "Announcement-channel publishing failed"
                )
                raise

            announcement_message_id = announcement_post.message_id
            await store.set_announcement_post(key, announcement_message_id)

        # Reuse the exact same configured sticker after the announcement post.
        # The episode-channel copy is sent separately above, before its date reminder.
        if sticker_file_id and not doc.get("post_sticker_sent"):
            try:
                await self.app.bot.send_sticker(
                    chat_id=announcement_channel,
                    sticker=sticker_file_id,
                )
                await store.mark_post_sticker_sent(key)
            except Exception:
                log.exception("Announcement-channel sticker could not be sent")
                await self._notify_log(
                    f"⚠️ Could not send configured announcement sticker for "
                    f"{info['title']} S{season}E{episode}."
                )

        await store.set_published_posts(
            key,
            anime_channel,
            anime_message_id,
            announcement_message_id,
            anime_post_url,
        )
        log.info(
            "Published episode %s to anime channel %s and announcement channel %s",
            key, anime_channel, announcement_channel
        )
        await self._notify_log(
            f"<b>✅ {self._html(info['title'])} S{season}E{episode} uploaded.</b>\n"
            f"<b>Anime channel:</b> <a href=\"{self._html(anime_post_url)}\">Open episode post</a>\n"
            f"<b>Announcement message ID:</b> {announcement_message_id}"
        )
        return True

    # ------------------------------------------------------------------
    # /finish  —  complete-season dump + File Store batch link
    # ------------------------------------------------------------------
    @staticmethod
    def _batch_post_link(channel_id, entity, message_id):
        username = getattr(entity, "username", None)
        if username:
            return f"https://t.me/{username}/{message_id}"
        raw = str(channel_id)
        raw = raw[4:] if raw.startswith("-100") else raw.lstrip("-")
        return f"https://t.me/c/{raw}/{message_id}"

    @staticmethod
    def _quality_label(quality):
        return "HDRip" if quality == "HDRIP" else quality

    async def _finish_step(self, factory):
        """Run one Telegram step with FloodWait handling and a hard timeout."""
        while True:
            try:
                return await asyncio.wait_for(
                    factory(), timeout=Config.FINISH_STEP_TIMEOUT
                )
            except FloodWaitError as exc:
                log.warning("FloodWait during /finish: sleeping %s s", exc.seconds)
                await asyncio.sleep(exc.seconds + 1)
            except asyncio.TimeoutError:
                raise RuntimeError(
                    f"Step timed out after {Config.FINISH_STEP_TIMEOUT}s"
                )

    async def _set_english_finish_thumbnail(self, title):
        file_id = await self.store.get_poster(title) or await self.store.get_default_poster()
        if not file_id:
            raise RuntimeError("No anime poster or default poster is configured.")
        tg_file = await self.app.bot.get_file(file_id)
        data = bytes(await tg_file.download_as_bytearray())
        import io
        photo = io.BytesIO(data)
        photo.name = "anime-poster.jpg"
        # English rename bot saves the thumbnail from the photo itself; no /sthumb.
        await self.flow.set_thumbnail(photo, send_command=False)

    async def _collect_season_posts(self, entity, start_id, head, last_id=None):
        """Collect season posts robustly, ignoring reminders and sticker messages."""
        def clean_title(value):
            return re.sub(r"\W+", "", (value or "").casefold())

        wanted = clean_title(head.get("title"))
        wanted_season = int(head.get("season") or 1)
        kwargs = {"min_id": int(start_id) - 1, "reverse": True, "limit": None}
        if last_id:
            kwargs["max_id"] = int(last_id) + 1

        episodes = {}
        inspected = 0
        metadata_matches = 0
        quality_labels_seen = []
        skipped_examples = []

        async for message in self.client.iter_messages(entity, **kwargs):
            inspected += 1
            raw_text = getattr(message, "message", None) or getattr(message, "raw_text", "") or ""
            meta = parse_own_post(raw_text)
            generic = parse_episode(raw_text)

            title = meta.get("title") or generic.get("title")
            episode = meta.get("episode")
            if episode is None:
                episode = generic.get("episode")
            season = meta.get("season")
            if season is None:
                season = generic.get("season")
            if season is None:
                season = wanted_season

            normalized_title = clean_title(title)
            if not normalized_title and episode is not None:
                normalized_title = wanted
            if normalized_title != wanted or episode is None or int(season) != wanted_season:
                if len(skipped_examples) < 4 and raw_text:
                    skipped_examples.append(
                        f"id={message.id}: title={title!r}, season={season!r}, episode={episode!r}"
                    )
                continue

            metadata_matches += 1
            qualities = {}
            for button in get_buttons(message):
                label = button.get("label") or ""
                if not is_quality(label):
                    continue
                quality_labels_seen.append(label)
                if button.get("url") or button.get("has_callback"):
                    qualities[normalize_quality(label)] = dict(button, _message=message)

            # Inspect raw Telegram markup as a fallback if wrapper parsing missed it.
            if not qualities:
                markup = getattr(message, "reply_markup", None)
                for row_i, row in enumerate(getattr(markup, "rows", None) or []):
                    for col_i, raw_button in enumerate(getattr(row, "buttons", None) or []):
                        label = (getattr(raw_button, "text", None) or "").strip()
                        if not label or not is_quality(label):
                            continue
                        url = getattr(raw_button, "url", None)
                        data = getattr(raw_button, "data", None)
                        quality_labels_seen.append(label)
                        if url or data is not None:
                            qualities[normalize_quality(label)] = {
                                "label": label, "url": url, "row": row_i, "col": col_i,
                                "has_callback": data is not None, "callback_data": data,
                                "_message": message,
                            }

            if not qualities:
                continue

            ep_number = int(episode)
            if ep_number in episodes and len(qualities) <= len(episodes[ep_number]["qualities"]):
                log.warning("Duplicate post for episode %s ignored (message %s)", ep_number, message.id)
                continue
            if ep_number in episodes:
                log.warning("Replacing duplicate episode %s with richer post %s", ep_number, message.id)

            episodes[ep_number] = {
                "message_id": message.id,
                "qualities": qualities,
                "audio": meta.get("audio") or generic.get("audio"),
            }

        if not episodes:
            log.error(
                "Season scan found no usable episode posts: channel=%s start_id=%s "
                "last_id=%s title=%r season=%s inspected=%s metadata_matches=%s "
                "quality_labels=%s skipped=%s",
                getattr(entity, "id", entity), start_id, last_id, head.get("title"),
                wanted_season, inspected, metadata_matches, quality_labels_seen[:20],
                skipped_examples,
            )
        else:
            log.info(
                "Season scan collected %s episodes (%s-%s); inspected=%s, "
                "metadata_matches=%s, quality_labels=%s",
                len(episodes), min(episodes), max(episodes), inspected,
                metadata_matches, sorted(set(quality_labels_seen)),
            )
        return episodes

    @staticmethod
    def _season_network_caption():
        """The closing "thanks for visiting" post sent after /finish (English and Hindi)."""
        bar = "══════════════════════"

        def link(label, url):
            if not url:
                return None
            return (f"◆ {label} : "
                    f'<a href="{html.escape(url.strip(), quote=True)}">𝗖𝗹𝗶𝗰𝗸 𝗛𝗲𝗿𝗲</a>')

        rows = [
            link("𝗠𝗮𝗶𝗻 𝗖𝗵𝗮𝗻𝗻𝗲𝗹", Config.MAIN_CHANNEL_URL),
            link("𝗖𝗵𝗮𝘁 &amp; 𝗦𝗲𝗮𝗿𝗰𝗵 𝗚𝗿𝗼𝘂𝗽", Config.CHAT_SEARCH_GROUP_URL),
            link("𝗔𝗹𝗹 𝗔𝗻𝗶𝗺𝗲 𝗙𝗼𝗹𝗱𝗲𝗿𝘀", Config.ANIME_FOLDERS_URL),
            link("𝗔𝗱𝘂𝗹𝘁/𝗛𝗮𝗻𝗶𝗺𝗲 𝗖𝗵𝗮𝗻𝗻𝗲𝗹", Config.ADULT_CHANNEL_URL),
            link("𝗗𝗶𝗿𝗲𝗰𝘁 𝗔𝗻𝗶𝗺𝗲 𝗦𝗲𝗮𝗿𝗰𝗵 𝗕𝗼𝘁", Config.DIRECT_SEARCH_BOT_URL),
        ]
        return "\n".join(
            [
                "<blockquote><b>🍁 ᴛʜᴀɴᴋꜱ ꜰᴏʀ ᴠɪꜱɪᴛɪɴɢ ᴜꜱ.\n"
                "ᴊᴏɪɴ ʙᴇʟᴏᴡ ᴀʟʟ ʟɪɴᴋꜱ ᴛᴏ ꜱᴛᴀʏ ᴡɪᴛʜ ᴜꜱ.</b></blockquote>",
                bar,
            ]
            + [row for row in rows if row]
            + [
                bar,
                "<blockquote><b>ᴊᴜꜱᴛ ᴏɴᴇ ᴄʟɪᴄᴋ ᴀᴡᴀʏ ᴛᴏ ʙᴇᴄᴀᴍᴇ ᴩɪʀᴀᴛᴇ</b></blockquote>",
            ]
        )

    async def _find_existing_season_post(self, chat_id, title, season, limit=1000):
        """Find an existing season-summary post for this anime in its destination.

        A season post is distinguished from ordinary episode posts by its plural
        "Episodes" range field. This avoids accidentally replacing buttons on an
        episode-quality post for the same season.
        """
        def clean(value):
            return re.sub(r"\W+", "", (value or "").casefold())

        wanted_title = clean(title)
        try:
            entity = await self.resolve_channel(chat_id)
            async for message in self.client.iter_messages(entity, limit=limit):
                raw = getattr(message, "message", None) or getattr(message, "raw_text", "") or ""
                if not raw or not re.search(r"\bepisodes\b", raw, re.I):
                    continue

                meta = parse_own_post(raw)
                found_season = meta.get("season")
                if found_season is None:
                    match = re.search(r"(?i)\bseason\s*[-:#~=➪➜→»—–]*\s*0*(\d+)\b", raw)
                    found_season = int(match.group(1)) if match else None
                if found_season != int(season):
                    continue

                found_title = clean(meta.get("title"))
                if found_title != wanted_title:
                    # Some older season posts use a bare title as their first line.
                    # Allow an exact normalized title occurrence, but not a partial
                    # title match, anywhere in the caption.
                    if wanted_title not in clean(raw):
                        continue
                return message
        except Exception:
            log.exception("Could not scan destination %s for an existing season post", chat_id)
        return None

    async def _publish_season_posts(self, job_key, stages, chat_id, title, season,
                                    ep_range, audio, qualities, labels, batches, say,
                                    store=None, hindi=False):
        """Season sticker -> season quality post -> sticker -> end sticker -> network post.

        Every stage is remembered, so resuming never posts anything twice.
        """
        store = store or self.store
        bot = self.app.bot

        async def run_stage(name, factory, optional=False):
            if stages.get(name):
                return
            try:
                await factory()
            except Exception as exc:
                log.exception("Season stage %s failed", name)
                if not optional:
                    raise
                await say(f"⚠️ Skipped {name}: {type(exc).__name__}: {exc}")
                return
            stages[name] = True
            await store.mark_finish_stage(job_key, name)

        async def send_sticker(file_id, missing_note=None):
            if not file_id:
                if missing_note:
                    await say(missing_note)
                return
            await bot.send_sticker(chat_id=chat_id, sticker=file_id)

        post_sticker = await store.get_post_sticker() or Config.POST_STICKER_FILE_ID

        def build_quality_markup():
            styles = Config.HINDI_BUTTON_STYLES if hindi else Config.ENGLISH_BUTTON_STYLES
            rows, current = [], []
            for quality in qualities:
                link = (batches.get(str(labels[quality])) or {}).get("link")
                if not link:
                    continue
                label = self._quality_label(quality)
                current.append(InlineKeyboardButton(
                    label, url=link, style=styles.get(label.casefold())
                ))
                if len(current) == 3:
                    rows.append(current)
                    current = []
            if current:
                rows.append(current)
            return InlineKeyboardMarkup(rows)

        # Existing season-summary posts keep their original caption, poster,
        # reactions and position. Only their inline quality buttons are replaced.
        # If Telegram refuses the edit, fall through to the normal new-post path.
        existing_post = await self._find_existing_season_post(chat_id, title, season)
        if existing_post:
            try:
                await bot.edit_message_reply_markup(
                    chat_id=chat_id,
                    message_id=existing_post.id,
                    reply_markup=build_quality_markup(),
                )
                stages["season_post"] = True
                await store.mark_finish_stage(job_key, "season_post")
                await say(
                    f"✅ Found the existing {title} Season {season:02d} post "
                    f"(message {existing_post.id}). Updated only its quality buttons; "
                    "caption and poster were left unchanged."
                )
                return
            except Exception as exc:
                log.exception(
                    "Could not edit existing season post %s in %s; creating a new post",
                    existing_post.id, chat_id,
                )
                await say(
                    f"⚠️ Found the existing season post, but Telegram could not edit its "
                    f"buttons ({type(exc).__name__}: {exc}). I will create a new season post."
                )
                stages.pop("season_post", None)
                clear_stage = getattr(store, "clear_finish_stage", None)
                if clear_stage:
                    await clear_stage(job_key, "season_post")

        async def season_sticker():
            await send_sticker(
                await store.get_season_sticker(season),
                f"ℹ️ No sticker saved for Season {season:02d}. "
                f"Reply to one with /setseasonsticker {season} to use it next time.",
            )

        async def season_post():
            caption = "\n".join([
                f"<blockquote><b>Name ➪ {self._html(title)}</b></blockquote>",
                "━━━━━━━━━━━━━━━━━━",
                f"<b>➜ Season = {season:02d}</b>",
                f"<b>➜ Episodes = {self._html(ep_range)}</b>",
                "<b>➜ Quality = Multi Quality</b>",
                f"<b>➜ Language = {self._html(audio)}</b>",
                "━━━━━━━━━━━━━━━━━━",
                '<blockquote><b>Provider ✧ <a href="https://t.me/Anime_Stream_Zone">'
                "@Anime_Stream_Zone</a> ✧</b></blockquote>",
            ])
            markup = build_quality_markup()
            poster = (
                await store.get_poster(title)
                or await store.get_default_poster()
                or await store.get_next_episode_poster()
            )
            if poster:
                try:
                    await bot.send_photo(chat_id=chat_id, photo=poster, caption=caption,
                                         parse_mode="HTML", reply_markup=markup)
                    return
                except Exception:
                    log.exception("Season poster failed; falling back to text")
            await bot.send_message(chat_id=chat_id, text=caption, parse_mode="HTML",
                                   reply_markup=markup)

        async def network_post():
            caption = self._season_network_caption()
            poster = (
                await store.get_network_poster()
                or await store.get_next_episode_poster()
                or await store.get_default_poster()
            )
            if poster:
                try:
                    await bot.send_photo(chat_id=chat_id, photo=poster,
                                         caption=caption, parse_mode="HTML")
                    return
                except Exception:
                    log.exception("Network poster failed; falling back to text")
            await bot.send_message(chat_id=chat_id, text=caption, parse_mode="HTML",
                                   disable_web_page_preview=True)

        await run_stage("season_sticker", season_sticker, optional=True)
        await run_stage("season_post", season_post)
        await run_stage("post_sticker", lambda: send_sticker(post_sticker), optional=True)
        await run_stage("end_sticker", lambda: self._send_end_sticker(chat_id), optional=True)
        await run_stage("network_post", network_post)

    async def _send_end_sticker(self, chat_id):
        file_id = await self.store.get_end_sticker()
        if file_id:
            await self.app.bot.send_sticker(chat_id=chat_id, sticker=file_id)

    async def finish_season(self, job):
        """
        /finish <Episode 1 post link> [last post link] [redo]

        1. Detect title, season and the last post's audio from the anime channel.
        2. Per quality (480p, then 720p, 1080p, HDRip...): dump episode 1..N to the batch
           channel (renamed), add a sticker, then make that quality's own File Store batch
           link (first file -> sticker).
        3. Publish in the anime channel: season sticker, season post with one button per
           quality batch, sticker, end-of-season sticker, "join our network" post.
        Progress is saved, so a failed run resumes where it stopped.
        """
        async def say(text):
            await self._notify_job(job, text)

        parsed = parse_tme_url(job["url"])
        if not parsed or parsed["kind"] not in ("public_post", "private_post", "invite_post"):
            raise RuntimeError("Send the link of the Episode 1 post, e.g. https://t.me/c/123/45")
        entity = (
            await self.flow.resolve_invite_channel(job["url"])
            if parsed["kind"] == "invite_post"
            else await self.resolve_channel(parsed["channel"])
        )
        first_post = await self.client.get_messages(entity, ids=parsed["message_id"])
        if not first_post:
            raise RuntimeError("The Episode 1 post could not be found.")

        # Language decides which database, rename bot, File Store bot, batch channel
        # and destination channel are used. "Hindi" in the post -> Hindi flow.
        is_hindi = bool(job.get("hindi") or re.search(r"hindi", first_post.message or "", re.I))
        store = self.hindi_store if is_hindi else self.store
        flow = self.hindi.batch_flow if is_hindi else self.flow
        if is_hindi and not (Config.HINDI_RENAME_BOT and Config.HINDI_FILE_STORE_BOT):
            raise RuntimeError(
                "This is a Hindi anime but HINDI_RENAME_BOT / HINDI_FILE_STORE_BOT are "
                "not set in config.py."
            )

        batch_channel = (
            await store.get_batch_channel()
            or (Config.HINDI_BATCH_CHANNEL if is_hindi else Config.BATCH_CHANNEL)
        )
        if not batch_channel:
            raise RuntimeError(
                "No batch channel set for " + ("Hindi" if is_hindi else "English") + ". Use "
                + ("/setbatchchannel hindi -100..." if is_hindi else "/setbatchchannel -100...")
                + " (or reply to a forwarded post from it) first."
            )
        batch_channel = (
            int(batch_channel) if str(batch_channel).lstrip("-").isdigit() else batch_channel
        )

        head = parse_own_post(first_post.message or "")
        if is_hindi and (
            not head.get("title")
            or head.get("title", "").casefold() in {"unknown anime", "▶", "[ ]", "[]"}
            or not re.search(r"[A-Za-z\u0900-\u097F\u3040-\u30ff\u4e00-\u9fff]", head.get("title", ""))
        ):
            # Hindi channel posts often contain only '[ Season 02 ] Episode 01';
            # use the explicit /hfinish anime name or the channel title.
            inferred = job.get("anime_name") or getattr(entity, "title", "") or ""
            inferred = re.sub(r"(?i)\s+(?:hindi|4k)$", "", inferred).strip()
            if inferred:
                head["title"] = inferred
        if not head["title"]:
            seen = (first_post.message or "").strip()
            raise RuntimeError(
                "Could not read the anime Title from that post.\n"
                + (f"The post text I see is:\n{seen[:300]}" if seen else
                   "For Hindi use /hfinish <episode-1 post link> <anime name>.")
            )
        if head["season"] is None:
            head["season"] = 1  # no season written anywhere: treat as season 1

        last_id = None
        if job.get("last_url"):
            last_parsed = parse_tme_url(job["last_url"])
            if last_parsed and last_parsed.get("message_id"):
                last_id = last_parsed["message_id"]

        if is_hindi:
            episodes = await self.hindi.collect_direct_season_posts(
                entity, first_post.id, head["season"], last_id
            )
        else:
            episodes = await self._collect_season_posts(entity, first_post.id, head, last_id)
        if not episodes:
            raise RuntimeError(
                "No Hindi direct video posts with readable season/episode/quality captions were found. "
                "For /hfinish, link the first episode heading or first quality video in the anime channel."
                if is_hindi else
                "No episode posts with usable quality buttons were found from that post onward. "
                "Check Render logs for 'Season scan found no usable episode posts' to see "
                "the detected captions and button labels."
            )

        labels = {}
        for data in episodes.values():
            for label in data["qualities"]:
                labels[label] = quality_rank(label)
        qualities = sorted(labels, key=lambda q: (labels[q], q))
        ordered_eps = sorted(episodes)
        plan = [(q, ep) for q in qualities for ep in ordered_eps if q in episodes[ep]["qualities"]]

        title, season = head["title"], head["season"]
        # Some anime are half dual audio / half sub: the LAST episode post decides.
        audio = episodes[ordered_eps[-1]].get("audio") or "Japanese [English Sub]"
        ep_range = (
            f"{ordered_eps[0]:02d}-{ordered_eps[-1]:02d}"
            if len(ordered_eps) > 1 else f"{ordered_eps[0]:02d}"
        )
        # Season posts go where this anime's episodes are published: the channel from
        # /addanimechannel, else DESTINATION_CHANNEL (NOT the channel we read posts from).
        anime_chat = await store.get_anime_channel(title) or (
            (Config.HINDI_DESTINATION_CHANNEL if is_hindi else "") or Config.DESTINATION_CHANNEL
        )
        if str(anime_chat).lstrip("-").isdigit():
            anime_chat = int(anime_chat)
        try:
            await self.app.bot.get_chat(anime_chat)
        except Exception as exc:
            raise RuntimeError(
                f"The bot cannot access {anime_chat} ({type(exc).__name__}: {exc}).\n"
                "That is where the season posts would go. Add the bot as admin there, or "
                f"set the right channel with {'/addhindichannel' if is_hindi else '/addanimechannel'} {title} -100..."
            )

        job_key = re.sub(r"\W+", "", title.casefold()) + f"|{season}"
        existing = await store.get_finish_job(job_key)
        if (existing and existing.get("status") == "done"
                and not job.get("redo") and not job.get("repost")):
            links = "\n".join(
                f"{self._quality_label(q)}: {(existing.get('batches') or {}).get(str(labels[q]), {}).get('link', '-')}"
                for q in qualities
            )
            await say(
                f"✅ {title} S{season:02d} was already finished.\n{links}\n"
                "Send the same /finish link with the word redo to build it again."
            )
            return
        if (not existing or job.get("redo")
                or str(existing.get("batch_channel")) != str(batch_channel)):
            existing = await store.reset_finish_job(job_key, title, season, batch_channel)
        items = {k: int(v) for k, v in (existing.get("items") or {}).items()}
        stickers = {k: int(v) for k, v in (existing.get("stickers") or {}).items()}
        batches = dict(existing.get("batches") or {})
        stages = dict(existing.get("stages") or {})
        if job.get("repost"):
            # Keep the dumped files and batch links; only publish the season posts again.
            await store.clear_finish_stages(job_key)
            stages = {}

        batch_entity = await self.resolve_channel(batch_channel)
        sticker_file_id = await store.get_post_sticker() or Config.POST_STICKER_FILE_ID

        await say(
            f"📦 Finishing {title} — Season {season:02d} ({'Hindi' if is_hindi else 'English'})\n"
            f"Episodes found: {len(ordered_eps)} (E{ordered_eps[0]:02d}–E{ordered_eps[-1]:02d})\n"
            f"Qualities: {', '.join(self._quality_label(q) for q in qualities)}\n"
            f"Language (from the last post): {audio}\n"
            f"Files to send: {len(plan)}"
            + (f" ({len(items)} already done, resuming)" if items else "")
            + ("\nHindi batch jobs use their own queue. /hcancelfinish stops this batch." if is_hindi else "\nEnglish uploads wait until this finishes. /cancelfinish stops it.")
        )

        if Config.FINISH_RENAME:
            try:
                if is_hindi:
                    await self._finish_step(lambda: self.hindi.set_thumbnail_for(title, entity))
                else:
                    await self._finish_step(lambda: self._set_english_finish_thumbnail(title))
            except Exception as exc:
                log.warning("%s /finish thumbnail not set: %s", "Hindi" if is_hindi else "English", exc)
                await say(f"⚠️ Thumbnail not set in the {'Hindi' if is_hindi else 'English'} rename bot ({exc}). Continuing.")

        try:
            for quality in qualities:
                q_key = str(labels[quality])
                shown = self._quality_label(quality)

                done_here = 0
                for ep in ordered_eps:
                    data = episodes[ep]
                    button = data["qualities"].get(quality)
                    if not button:
                        continue
                    item_key = f"{q_key}-{ep}"
                    if item_key in items:
                        done_here += 1
                        continue
                    if (self.finish_cancel_hindi if is_hindi else self.finish_cancel):
                        raise FinishCancelled()
                    try:
                        if is_hindi and button.get("_direct_message") is not None:
                            # Hindi anime channels post the video files directly; there
                            # are no 480p/720p inline quality buttons to click.
                            video = button["_direct_message"]
                        else:
                            video = await self._finish_step(
                                lambda b=button: flow.retrieve_quality(b)
                            )
                        media_msg = video
                        if Config.FINISH_RENAME:
                            if is_hindi:
                                media_msg = await self._finish_step(
                                    lambda v=video: flow.rename(
                                        v, timeout=Config.HINDI_RENAME_TIMEOUT
                                    )
                                )
                            else:
                                media_msg = await self._finish_step(
                                    lambda v=video: flow.rename(v)
                                )
                        if is_hindi:
                            # Hindi batch files carry the same caption as the dump channel.
                            hindi_caption = self.hindi._caption(
                                {"title": title, "season": season, "episode": ep}, shown
                            )
                            sent = await self._finish_step(
                                lambda m=media_msg, c=hindi_caption: self.client.send_file(
                                    batch_entity, m.media, caption=c, parse_mode="html",
                                )
                            )
                        else:
                            sent = await self._finish_step(
                                lambda m=media_msg: self.client.send_file(
                                    batch_entity, m.media,
                                    caption=m.message or "",
                                    formatting_entities=m.entities or None,
                                )
                            )
                    except FinishCancelled:
                        raise
                    except Exception as exc:
                        log.exception("/finish failed at %s episode %s", quality, ep)
                        raise RuntimeError(
                            f"Stopped at {shown} Episode {ep:02d}: {type(exc).__name__}: {exc}\n"
                            "Progress is saved. Send the same /finish command to resume."
                        )
                    items[item_key] = sent.id
                    await store.save_finish_item(job_key, item_key, sent.id)
                    done_here += 1

                # Sticker right after episode N of this quality; it closes the batch.
                if sticker_file_id and q_key not in stickers:
                    try:
                        sticker = await self.app.bot.send_sticker(
                            chat_id=batch_channel, sticker=sticker_file_id
                        )
                        stickers[q_key] = sticker.message_id
                    except Exception:
                        log.exception("Could not send quality sticker")
                        stickers[q_key] = 0
                        await self._notify_log(
                            "⚠️ /finish: sticker could not be sent to the batch channel. "
                            "Add the bot as admin there. Continuing without it."
                        )
                    await store.save_finish_sticker(job_key, q_key, stickers[q_key])

                # One File Store batch per quality: first file -> closing sticker.
                if q_key not in batches:
                    q_ids = [v for k, v in items.items() if k.startswith(f"{q_key}-")]
                    first_id = min(q_ids)
                    end_id = stickers.get(q_key) or max(q_ids)
                    first_url = self._batch_post_link(batch_channel, batch_entity, first_id)
                    end_url = self._batch_post_link(batch_channel, batch_entity, end_id)
                    link = await self._finish_step(
                        lambda a=first_url, b=end_url: flow.batch_link(a, b)
                    )
                    batches[q_key] = {"link": link, "first": first_id, "last": end_id}
                    await store.save_finish_batch(job_key, q_key, link, first_id, end_id)
                await say(
                    f"✅ {shown}: {done_here}/{len(ordered_eps)} episodes\n"
                    f"🔗 {shown} batch: {batches[q_key]['link']}"
                )
        except FinishCancelled:
            await say("⏹ /finish cancelled. Progress is saved; send the same command to resume.")
            return

        await self._publish_season_posts(
            job_key, stages, anime_chat, title, season, ep_range, audio,
            qualities, labels, batches, say, store=store, hindi=is_hindi,
        )
        await store.complete_finish_job(job_key)
        summary = "\n".join(
            f"{self._quality_label(q)}: {batches[str(labels[q])]['link']}" for q in qualities
        )
        await say(f"🎉 {title} S{season:02d} is finished and posted!\n{summary}")
        await self._notify_log(
            f"<b>🎉 {self._html(title)} S{season:02d} season finished</b>\n"
            + "\n".join(
                f'<b>{self._html(self._quality_label(q))}:</b> '
                f'<a href="{self._html(batches[str(labels[q])]["link"])}">Batch</a>'
                for q in qualities
            )
        )

    async def stop(self):
        await self.client.disconnect()
