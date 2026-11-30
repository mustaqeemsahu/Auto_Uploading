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
        for source in Config.SOURCE_CHANNELS:
            entity = await self.client.get_entity(
                int(source) if source.lstrip("-").isdigit() else source
            )
            handler = self._make_handler(entity)
            self.client.add_event_handler(
                handler, events.NewMessage(chats=entity)
            )
            self.handlers.append(handler)
            log.info(
                "Resolved source channel: %s (%s)",
                getattr(entity, "title", getattr(entity, "username", "source")),
                getattr(entity, "id", "unknown"),
            )
        log.info("Monitoring %d source channels", len(self.handlers))

    def _make_handler(self, entity):
        async def handler(event):
            if self.app.bot_data.get("paused"):
                return
            async with self.lock:
                try:
                    log.info(
                        "SOURCE MESSAGE RECEIVED chat=%s message=%s",
                        event.chat_id, event.message.id
                    )
                    await self.process_announcement(event.message)
                except FloodWaitError as exc:
                    # Telegram explicitly requires this wait; it is not an
                    # arbitrary polling delay.
                    log.warning("Telegram FloodWait: waiting %s seconds", exc.seconds)
                    await asyncio.sleep(exc.seconds)
                except Exception:
                    log.exception("Announcement processing failed")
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

        target_post = await self.open_watch_target(watch["url"], info)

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
            "source_chat_id": announcement.chat_id,
            "source_message_id": announcement.id,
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

    @staticmethod
    def _raw_channel_id(channel):
        """Convert Bot API-style -100<id> channel IDs to Telethon raw IDs."""
        value = str(channel).strip()
        if value.startswith("-100") and value[4:].isdigit():
            return int(value[4:])
        return abs(int(value))

    async def resolve_channel(self, channel):
        """Resolve private channel peers after refreshing Telethon's dialog cache."""
        if isinstance(channel, str) and not channel.lstrip("-").isdigit():
            return await self.client.get_entity(channel)
        wanted = self._raw_channel_id(channel)
        dialogs = await self.client.get_dialogs(limit=None)
        for dialog in dialogs:
            if getattr(dialog.entity, "id", None) == wanted:
                return dialog.entity
        raise RuntimeError(
            f"Private target channel {channel} (raw ID {wanted}) was not found in refreshed dialogs. "
            "Check that USER_SESSION is the same account that joined the channel. "
            "If it is an invite-only channel, make sure the account's join request was approved."
        )

    async def open_watch_target(self, url, info):
        parsed = parse_tme_url(url)
        if not parsed:
            raise RuntimeError("Unsupported WATCH NOW URL")
        if parsed["kind"] in ("public_post", "private_post"):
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
            current.append(InlineKeyboardButton(str(label), url=item["link"]))
            if len(current) == 3:
                rows.append(current)
                current = []
        if current:
            rows.append(current)
        quality_markup = InlineKeyboardMarkup(rows)

        # Poster priority: episode poster -> anime poster -> default poster.
        poster = await self.store.get_episode_poster(info.get("episode"))
        if not poster:
            poster = await self.store.get_poster(info["title"].lower().strip())
        if not poster:
            poster = await self.store.get_default_poster()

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
                if poster:
                    try:
                        anime_post = await self.app.bot.send_photo(
                            chat_id=anime_channel,
                            photo=poster,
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

        # Send the selected sticker immediately after the episode post in its
        # anime-specific channel, then send the weekly release reminder card.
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
                log.exception("Episode-channel sticker could not be sent")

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
                    "<blockquote><b>🥷 NEXT EPISODE WILL BE RELEASE ON</b>\n"
                    f"<b>{self._html(release_label)}</b></blockquote>",
                    "<b>==========================</b>",
                    self._linked_info_line("◆ Main Channel", Config.MAIN_CHANNEL_URL),
                    self._linked_info_line("◆ Chat & Search Group", Config.CHAT_SEARCH_GROUP_URL),
                    self._linked_info_line("◆ All Anime Folders", Config.ANIME_FOLDERS_URL),
                    self._linked_info_line("◆ Direct Anime Search Bot", Config.DIRECT_SEARCH_BOT_URL),
                    "<b>==========================</b>",
                    "<blockquote><b>JUST ONE CLICK AWAY TO BECOME PIRATE</b></blockquote>",
                ])
                reminder_poster = (
                    await self.store.get_next_episode_poster()
                    or poster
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
                if poster:
                    try:
                        announcement_post = await self.app.bot.send_photo(
                            chat_id=announcement_channel,
                            photo=poster,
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

    async def stop(self):
        await self.client.disconnect()
