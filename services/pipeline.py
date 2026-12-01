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
    parse_episode, episode_key, get_buttons, is_quality, parse_tme_url
)
from services.telegram_bots import BotAutomation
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


class MahiruPipeline:
    def __init__(self, app, store):
        self.app = app
        self.store = store
        self.client = TelegramClient(
            StringSession(Config.USER_SESSION), Config.API_ID, Config.API_HASH
        )
        self.flow = BotAutomation(
            self.client, Config.RENAME_BOT, Config.FILE_STORE_BOT
        )
        self.lock = asyncio.Lock()
        self.handlers = []

    async def start(self):
        await self.client.start()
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

        # Recover source posts missed while Render was stopped. The cursor is
        # advanced only after each message has been handled successfully.
        for entity in resolved:
            await self.catch_up_source(entity)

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

    async def _process_serialized(self, message):
        async with self.lock:
            try:
                await self.process_announcement(message)
                await self.store.set_source_cursor(message.chat_id, message.id)
            except FloodWaitError as exc:
                log.warning("Telegram FloodWait: waiting %s seconds", exc.seconds)
                await asyncio.sleep(exc.seconds)
                raise
            except Exception as exc:
                log.exception("Announcement processing failed")
                await self._notify_log(
                    f"⚠️ Mahiru processing error\nSource message: {message.id}\n"
                    f"Error: {type(exc).__name__}: {exc}"
                )
                raise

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
            "Recovering %s missed source messages from %s",
            len(messages), getattr(entity, "title", entity.id)
        )
        for message in messages:
            try:
                await self._process_serialized(message)
            except Exception:
                # Leave this message and later messages for the next restart /
                # manual recovery rather than silently advancing past failure.
                break

    def _make_handler(self, entity):
        async def handler(event):
            if self.app.bot_data.get("paused"):
                return
            try:
                await self._process_serialized(event.message)
            except Exception:
                # _process_serialized already logs and notifies.
                return
        return handler

    async def process_announcement(self, announcement):
        caption = announcement.message or ""
        info = parse_episode(caption)
        buttons = get_buttons(announcement)
        watch = next(
            (button for button in buttons if "WATCH" in button["label"].upper()),
            None,
        )
        if not watch or not watch.get("url"):
            log.info("Skipping post without a supported WATCH URL: %s", announcement.id)
            return

        target_post = await self.open_watch_target(watch["url"], info, announcement)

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

        await self.process_target_post(info, target_post, announcement)

    async def process_target_post(self, info, target_post, announcement=None):
        key = episode_key(info)
        existing = await self.store.get_episode(key)
        if existing and existing.get("status") == "published":
            log.info("Episode already published: %s", key)
            return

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

        await self.publish_if_ready(key)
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
        if not parsed or parsed["kind"] not in ("public_post", "private_post"):
            raise RuntimeError("Provide a Telegram channel post link.")
        entity = await self.resolve_channel(parsed["channel"])
        message = await self.client.get_messages(entity, ids=parsed["message_id"])
        if not message:
            raise RuntimeError("The supplied Telegram post could not be found.")
        if any("WATCH" in b["label"].upper() and b.get("url")
               for b in get_buttons(message)):
            await self.process_announcement(message)
            return
        info = parse_episode(message.message or "")
        if info.get("title") in ("Unknown Anime", "") or info.get("episode") is None:
            raise RuntimeError(
                "This post does not contain enough anime/season/episode metadata. "
                "Use a source announcement link or a quality post with its title and SxxExx."
            )
        await self.process_target_post(info, message, message)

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
        raw = getattr(message, "message", "") or ""
        candidates.extend(re.findall(r"https?://(?:t\.me|telegram\.me)/(?:\+|joinchat/)[A-Za-z0-9_-]+", raw))
        for button in get_buttons(message):
            if button.get("url"):
                candidates.append(button["url"])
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
        if parsed["kind"] == "invite":
            await self.flow.join_invite(url)
            raise RuntimeError(
                "Joined invitation; a direct target post link is needed to locate qualities"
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

    async def publish_if_ready(self, key):
        doc = await self.store.get_episode(key)
        if not doc or not doc.get("qualities"):
            log.warning("No generated quality links; destination post not published")
            return

        if doc.get("status") == "published" and doc.get("announcement_message_id"):
            log.info("Episode already published to both destinations: %s", key)
            return

        info = {
            "title": doc["title"],
            "season": doc.get("season"),
            "episode": doc.get("episode"),
            "audio": doc.get("audio", "Japanese [English Sub]"),
        }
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
            button_style = {
                "480p": "success",   # green
                "720p": "danger",    # red
                "1080p": "success",  # green
                "hdrip": "primary",  # blue
            }.get(quality_name)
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
        episode_poster = await self.store.get_episode_poster(info.get("episode"))
        episode_poster_source = "episode poster" if episode_poster else None
        if not episode_poster:
            episode_poster = await self.store.get_default_poster()
            if episode_poster:
                episode_poster_source = "default announcement poster fallback"
        if not episode_poster:
            episode_poster = await self.store.get_next_episode_poster()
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
        announcement_poster = await self.store.get_poster(info["title"])
        if not announcement_poster:
            announcement_poster = await self.store.get_default_poster()
        if not announcement_poster:
            announcement_poster = await self.store.get_next_episode_poster()

        anime_channel = (
            await self.store.get_anime_channel(info["title"])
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
                await self.store.set_status(
                    key, "partial", "Anime-channel publishing failed"
                )
                raise

            anime_message_id = anime_post.message_id
            anime_post_url = await self._channel_post_url(
                anime_channel, anime_message_id
            )
            await self.store.set_anime_post(
                key, anime_channel, anime_message_id, anime_post_url
            )

        # Send the configured poster sticker in the anime channel, between the
        # episode post and the weekly next-episode reminder.
        sticker_file_id = (
            await self.store.get_post_sticker()
            or Config.POST_STICKER_FILE_ID
        )
        if sticker_file_id and not doc.get("episode_sticker_sent"):
            try:
                await self.app.bot.send_sticker(
                    chat_id=anime_channel,
                    sticker=sticker_file_id,
                )
                await self.store.mark_episode_sticker_sent(key)
            except Exception:
                log.exception("Anime-channel episode sticker could not be sent")
                await self._notify_log(
                    f"⚠️ Could not send configured episode sticker for "
                    f"{info['title']} S{season}E{episode}."
                )

        if not doc.get("next_episode_notice_sent"):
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
                    await self.store.get_next_episode_poster()
                    or await self.store.get_default_poster()
                    or episode_poster
                )
                if reminder_poster:
                    await self.app.bot.send_photo(
                        chat_id=anime_channel,
                        photo=reminder_poster,
                        caption=reminder_caption,
                        parse_mode="HTML",
                    )
                else:
                    await self.app.bot.send_message(
                        chat_id=anime_channel,
                        text=reminder_caption,
                        parse_mode="HTML",
                    )
                await self.store.mark_next_episode_notice_sent(key)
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
            Config.ANNOUNCEMENT_CHANNEL or Config.DESTINATION_CHANNEL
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
                await self.store.set_status(
                    key, "partial", "Announcement-channel publishing failed"
                )
                raise

            announcement_message_id = announcement_post.message_id
            await self.store.set_announcement_post(key, announcement_message_id)

        await self.store.set_published_posts(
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

    async def stop(self):
        await self.client.disconnect()
