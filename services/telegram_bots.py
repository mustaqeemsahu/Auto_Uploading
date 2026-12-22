import asyncio
import logging
import re

from telethon import events, utils
from telethon.errors import UserAlreadyParticipantError
try:
    from telethon.errors import InviteRequestSentError
except ImportError:  # Telethon versions that expose it under a different module
    InviteRequestSentError = type("InviteRequestSentError", (Exception,), {})
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.messages import ImportChatInviteRequest, CheckChatInviteRequest

from config import Config
from services.parser import get_buttons, get_message_links, parse_tme_url, _normalize_caption_text

log = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://[^\s<>]+", re.I)

# File Store renders its inline button in Unicode small-cap characters
# (ɢᴇɴᴇʀᴀᴛᴇ ʟɪɴᴋ), not ordinary ASCII uppercase.
_SMALL_CAPS = str.maketrans({
    "ɢ": "g", "ᴇ": "e", "ɴ": "n", "ᴇ": "e", "ʀ": "r",
    "ᴀ": "a", "ᴛ": "t", "ʟ": "l", "ɪ": "i", "ᴋ": "k",
})

def normalize_button_label(value):
    return " ".join((value or "").translate(_SMALL_CAPS).casefold().split())

def is_generate_link_button(value):
    return normalize_button_label(value) == "generate link"


def is_video_message(message):
    return bool(
        getattr(message, "video", None)
        or (
            getattr(message, "document", None)
            and (message.document.mime_type or "").startswith("video/")
        )
    )


def extract_store_link(message):
    """Extract a generated link from message text/entities or inline URL buttons."""
    raw = message.raw_text or ""
    match = URL_RE.search(raw)
    if match:
        return match.group(0).rstrip(").,]")

    # Telegram may expose a link as a text entity rather than visible raw text.
    for entity in getattr(message, "entities", None) or []:
        if getattr(entity, "url", None):
            return entity.url.strip()

    for button in get_buttons(message):
        url = button.get("url")
        if url:
            return url.strip()
    return None


class FileTooLargeError(RuntimeError):
    """Rename bot rejected a file because it exceeds its upload limit."""


class BotAutomation:
    def __init__(self, client, rename_bot, store_bot):
        self.client = client
        self.rename_bot = rename_bot
        self.store_bot = store_bot

    def _listen(self, peer, predicate):
        """Subscribe before an action; no polling, arbitrary timeout, or sleep."""
        future = asyncio.get_running_loop().create_future()

        async def handler(event):
            message = event.message
            if getattr(message, "out", False):
                return
            try:
                if predicate(message) and not future.done():
                    future.set_result(message)
            except Exception as exc:
                if not future.done():
                    future.set_exception(exc)

        new_builder = events.NewMessage(chats=peer)
        edit_builder = events.MessageEdited(chats=peer)
        self.client.add_event_handler(handler, new_builder)
        self.client.add_event_handler(handler, edit_builder)
        return future, handler, new_builder, edit_builder

    def _unlisten(self, handler, new_builder, edit_builder):
        self.client.remove_event_handler(handler, new_builder)
        self.client.remove_event_handler(handler, edit_builder)

    async def _send_and_wait(self, peer, action, predicate):
        future, handler, new_builder, edit_builder = self._listen(peer, predicate)
        try:
            await action()
            return await future
        finally:
            self._unlisten(handler, new_builder, edit_builder)

    @staticmethod
    def _raw_channel_id(channel):
        """Convert Bot API-style -100<id> channel IDs to Telethon raw IDs."""
        value = str(channel).strip()
        if value.startswith("-100") and value[4:].isdigit():
            return int(value[4:])
        return abs(int(value))

    async def _resolve_channel(self, channel):
        """Resolve public names directly; refresh dialogs for private channel access hashes."""
        if isinstance(channel, str) and not channel.lstrip("-").isdigit():
            return await self.client.get_entity(channel)

        wanted = self._raw_channel_id(channel)
        # Refresh the session's dialog cache. iter_dialogs() can otherwise
        # operate on a stale entity cache after the user joined a channel.
        dialogs = await self.client.get_dialogs(limit=None)
        for dialog in dialogs:
            entity = dialog.entity
            if getattr(entity, "id", None) == wanted:
                return entity
        raise RuntimeError(
            f"Channel {channel} (raw ID {wanted}) was not found in refreshed dialogs. "
            "Confirm that USER_SESSION belongs to the same Telegram account that joined it, "
            "then restart the Render worker."
        )

    async def resolve_invite_channel(self, url):
        """
        Join/resolve an invite link and return its channel entity.
        If already joined, inspect the invite to recover the channel peer.
        Approval-gated invites are not bypassed.
        """
        parsed = parse_tme_url(url)
        if not parsed or parsed.get("kind") not in ("invite", "invite_post"):
            raise RuntimeError("The supplied URL is not a Telegram invite link.")

        invite_hash = parsed["hash"]
        try:
            updates = await self.client(ImportChatInviteRequest(invite_hash))
            chats = list(getattr(updates, "chats", None) or [])
            if chats:
                return await self.client.get_entity(chats[0])
            invite_info = await self.client(CheckChatInviteRequest(invite_hash))
            entity = getattr(invite_info, "chat", None)
            if entity is not None:
                return await self.client.get_entity(entity)
        except InviteRequestSentError as exc:
            # Telegram has queued a join request; do not attempt to bypass approval.
            raise RuntimeError(
                "Telegram says this invite requires join approval (InviteRequestSentError). "
                "The USER_SESSION account must be approved or the link bot must provide "
                "an invite that opens directly."
            ) from exc
        except UserAlreadyParticipantError:
            invite_info = await self.client(CheckChatInviteRequest(invite_hash))
            entity = getattr(invite_info, "chat", None)
            if entity is not None:
                return await self.client.get_entity(entity)
            raise RuntimeError(
                "The account is already a participant, but Telegram did not return "
                "the channel peer. Confirm this USER_SESSION account can open the "
                "channel, then restart the worker."
            )
        except Exception as exc:
            log.warning("Could not resolve invite %s: %s", url, exc)
            raise RuntimeError(
                f"Could not join/resolve this invite: {type(exc).__name__}: {exc}"
            ) from exc

        raise RuntimeError(
            "Telegram did not provide channel access for this invite. "
            "If join approval is required, approve the request first."
        )

    async def join_invite(self, url):
        parsed = parse_tme_url(url)
        if not parsed:
            return False
        try:
            if parsed["kind"] in ("invite", "invite_post"):
                await self.resolve_invite_channel(url)
                return True
            if parsed["kind"] in ("public_channel", "public_post"):
                await self.client(JoinChannelRequest(parsed["channel"]))
                return True
        except UserAlreadyParticipantError:
            return True
        except Exception as exc:
            log.warning("Could not join %s: %s", url, exc)
        return False

    async def process_retrieval_bot(self, bot_username, payload=None):
        peer = await self.client.get_entity(bot_username)
        command = "/start" + (f" {payload}" if payload else "")
        log.info("Requesting video from retrieval bot %s", bot_username)

        async def send():
            await self.client.send_message(peer, command)

        return await self._send_and_wait(peer, send, is_video_message)

    async def resolve_quality_link(self, button):
        if button.get("url"):
            return await self.process_quality_url(button["url"])

        source_message = button.get("_message")
        if source_message is not None and button.get("has_callback"):
            log.info("Clicking callback quality button: %s", button["label"])
            # Register a video listener for the retrieval bot before callback click.
            # A callback button may return an alert or open a bot flow; the actual
            # video is awaited in the retrieval bot conversation below.
            await source_message.click(i=button["row"], j=button["col"])
            raise RuntimeError(
                f"Quality button {button['label']} is callback-only and did not "
                "provide a bot URL. Its callback response must identify the bot "
                "or payload; refusing to guess a retrieval destination."
            )
        raise RuntimeError(f"Quality button {button['label']} has no URL/callback")

    async def process_quality_url(self, url):
        parsed = parse_tme_url(url)
        if not parsed:
            raise RuntimeError(f"Unsupported quality URL: {url}")

        if parsed["kind"] == "bot_start":
            return await self.process_retrieval_bot(
                "@" + parsed["bot"], parsed["payload"]
            )

        if parsed["kind"] in ("public_post", "private_post"):
            entity = await self._resolve_channel(parsed["channel"])
            message = await self.client.get_messages(
                entity, ids=parsed["message_id"]
            )
            if not message:
                raise RuntimeError("Quality link target post was not found")
            for nested in get_buttons(message):
                nested_url = nested.get("url")
                nested_parsed = parse_tme_url(nested_url)
                if nested_parsed and nested_parsed["kind"] == "bot_start":
                    return await self.process_retrieval_bot(
                        "@" + nested_parsed["bot"], nested_parsed["payload"]
                    )
            raise RuntimeError("Quality post has no supported retrieval-bot start link")

        raise RuntimeError(f"Unsupported quality target: {parsed['kind']}")

    async def retrieve_quality(self, quality_button):
        return await self.resolve_quality_link(quality_button)

    async def rename(self, source_video):
        peer = await self.client.get_entity(self.rename_bot)
        log.info("Forwarding retrieved video to rename bot")

        def video_or_rejection(message):
            if is_video_message(message):
                return True
            text = (message.raw_text or "").casefold()
            return (
                "file too large" in text
                or "currently supports files up to" in text
                or "4 gb rename/upload is only for premium" in text
            )

        async def send():
            await self.client.forward_messages(peer, source_video)

        result = await self._send_and_wait(peer, send, video_or_rejection)
        if not is_video_message(result):
            detail = (result.raw_text or "Rename bot rejected this file.").strip()
            raise FileTooLargeError(detail[:1200])
        return result

    @staticmethod
    def _message_buttons(message):
        """Read markup from Telethon's convenience property or raw reply_markup."""
        buttons = get_buttons(message)
        if buttons:
            return buttons
        markup = getattr(message, "reply_markup", None)
        rows = getattr(markup, "rows", None) or []
        found = []
        for row_i, row in enumerate(rows):
            for col_i, button in enumerate(getattr(row, "buttons", None) or []):
                label = (getattr(button, "text", "") or "").strip()
                if label:
                    found.append({
                        "label": label,
                        "url": getattr(button, "url", None),
                        "row": row_i,
                        "col": col_i,
                        "has_callback": getattr(button, "data", None) is not None,
                        "callback_data": getattr(button, "data", None),
                    })
        return found

    @classmethod
    def _has_generate_button(cls, message):
        return any(
            is_generate_link_button(button["label"])
            for button in cls._message_buttons(message)
        )

    @classmethod
    def _is_store_ready_message(cls, message):
        text = (message.raw_text or "").lower()
        # Do not require the keyboard in the event predicate. Telegram updates
        # can deliver the text first and attach/refresh markup in an edit.
        return "stored messages" in text

    @staticmethod
    def _is_store_prompt(message):
        text = (message.raw_text or "").lower()
        return (
            "send me the messages you want to store" in text
            or "send the messages you want to store" in text
            or "send me the file" in text
        )

    async def _wait_or_find_recent(self, peer, future, predicate, after_id, label):
        """
        Event-first wait with a one-time history reconciliation. This catches
        updates that arrived while Telethon was reconnecting or while a handler
        was being attached. No polling loop, fixed sleep, or arbitrary timeout.
        """
        if future.done():
            return future.result()

        async for message in self.client.iter_messages(
            peer, limit=30, min_id=after_id
        ):
            if getattr(message, "out", False):
                continue
            if predicate(message):
                log.info("Recovered File Store %s from chat history (message %s)",
                         label, message.id)
                return message

        return await future

    async def store_link(self, renamed_video):
        peer = await self.client.get_entity(self.store_bot)
        log.info("Starting File Store workflow for renamed message %s", renamed_video.id)

        # Phase 1: send /genlink and wait for a NEW upload prompt.
        prompt_future, prompt_handler, prompt_new, prompt_edit = self._listen(
            peer, self._is_store_prompt
        )
        try:
            command_message = await self.client.send_message(peer, "/genlink")
            log.info("Sent /genlink (message %s); waiting for upload prompt",
                     command_message.id)
            prompt = await self._wait_or_find_recent(
                peer, prompt_future, self._is_store_prompt,
                command_message.id, "upload prompt"
            )
            log.info("File Store upload prompt received (message %s)", prompt.id)
        finally:
            self._unlisten(prompt_handler, prompt_new, prompt_edit)

        # Phase 2: forward only after the prompt. Listen before forwarding.
        ready_future, ready_handler, ready_new, ready_edit = self._listen(
            peer, self._is_store_ready_message
        )
        try:
            forwarded = await self.client.forward_messages(peer, renamed_video)
            forwarded_message = forwarded[0] if isinstance(forwarded, (list, tuple)) else forwarded
            forwarded_id = getattr(forwarded_message, "id", command_message.id)
            log.info(
                "Forwarded renamed video to File Store (message %s); "
                "waiting for Stored Messages status",
                forwarded_id
            )
            ready_message = await self._wait_or_find_recent(
                peer, ready_future, self._is_store_ready_message,
                forwarded_id, "Stored Messages status"
            )
        finally:
            self._unlisten(ready_handler, ready_new, ready_edit)

        # Refresh the message so the latest inline keyboard is available.
        refreshed = await self.client.get_messages(peer, ids=ready_message.id)
        if refreshed:
            ready_message = refreshed

        buttons = self._message_buttons(ready_message)
        generate_button = next(
            (
                button for button in buttons
                if is_generate_link_button(button["label"])
            ),
            None,
        )
        if not generate_button:
            log.error(
                "Stored Messages message %s has no Generate Link button. "
                "Text=%r buttons=%r",
                ready_message.id, ready_message.raw_text,
                [(b["label"], b.get("url"), b.get("has_callback")) for b in buttons]
            )
            raise RuntimeError(
                "File Store sent Stored Messages status but no Generate Link "
                "inline button was available on the refreshed message."
            )

        # Phase 3: register response listener before callback click.
        def is_generated_link(message):
            text = (message.raw_text or "").lower()
            return (
                "here is your link" in text
                or bool(extract_store_link(message))
            )

        link_future, link_handler, link_new, link_edit = self._listen(
            peer, is_generated_link
        )
        try:
            log.info(
                "Clicking File Store GENERATE LINK on message %s "
                "(row=%s col=%s)",
                ready_message.id, generate_button["row"], generate_button["col"]
            )
            await ready_message.click(
                i=generate_button["row"],
                j=generate_button["col"]
            )
            result_message = await self._wait_or_find_recent(
                peer, link_future, is_generated_link,
                ready_message.id, "generated link"
            )
        finally:
            self._unlisten(link_handler, link_new, link_edit)

        link = extract_store_link(result_message)
        if not link:
            # Re-fetch the response in case Telegram attached its URL entity
            # after the initial update.
            refreshed_result = await self.client.get_messages(
                peer, ids=result_message.id
            )
            if refreshed_result:
                link = extract_store_link(refreshed_result)
        if not link:
            raise RuntimeError(
                "File Store returned a response, but no URL was found in "
                "its text, entities, or inline URL buttons."
            )

        log.info("File Store link captured successfully from message %s",
                 result_message.id)
        return link

    async def batch_link(self, first_url, last_url):
        """
        Drive the File Store bot's /batch flow:
          /batch -> (asks first message) -> first link -> (asks last message)
          -> last link -> "Here Is Your Link".
        Every message between the first and last post of the batch channel
        (files, stickers, text) becomes one batch.
        """
        peer = await self.client.get_entity(self.store_bot)
        timeout = Config.BATCH_TIMEOUT

        def looks_like_error(message):
            text = (message.raw_text or "").lower()
            return any(word in text for word in (
                "error", "wrong", "invalid", "not from", "not a valid", "❌",
            ))

        async def step(text, expected, label):
            def predicate(message):
                return expected(message) or looks_like_error(message)

            future, handler, new_builder, edit_builder = self._listen(peer, predicate)
            try:
                sent = await self.client.send_message(peer, text)
                reply = await asyncio.wait_for(
                    self._wait_or_find_recent(peer, future, predicate, sent.id, label),
                    timeout,
                )
            except asyncio.TimeoutError:
                raise RuntimeError(
                    f"File Store bot did not answer the batch '{label}' step "
                    f"within {timeout}s."
                )
            finally:
                self._unlisten(handler, new_builder, edit_builder)
            if not expected(reply):
                raise RuntimeError(
                    f"File Store bot rejected the batch '{label}' step: "
                    f"{(reply.raw_text or '')[:300]}"
                )
            return reply

        def asks_first(message):
            return "first message" in (message.raw_text or "").lower()

        def asks_last(message):
            return "last message" in (message.raw_text or "").lower()

        def has_link(message):
            text = (message.raw_text or "").lower()
            return "here is your link" in text or bool(extract_store_link(message))

        log.info("Starting File Store /batch (first=%s last=%s)", first_url, last_url)
        await step("/batch", asks_first, "start")
        await step(first_url, asks_last, "first message")
        result = await step(last_url, has_link, "last message")

        link = extract_store_link(result)
        if not link:
            refreshed = await self.client.get_messages(peer, ids=result.id)
            if refreshed:
                link = extract_store_link(refreshed)
        if not link:
            raise RuntimeError("File Store answered the batch but no link was found.")
        log.info("File Store batch link captured: %s", link)
        return link

    async def process_video(self, video_message):
        renamed = await self.rename(video_message)
        link = await self.store_link(renamed)
        return renamed, link

    # ------------------------------------------------------------------
    # Hindi flow helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _channel_links(message, bot_username=""):
        """Return anime-channel links, explicitly excluding the update-channel button.

        Link-sharing bots often include the real channel URL twice in the caption
        and an unrelated 📟 UPDATE CHANNEL button. Prefer the ✦ JOIN NOW ✦ button,
        then caption links. Never treat the update button as an anime-channel link.
        """
        own = (bot_username or "").lstrip("@").lower()
        found = []
        buttons = get_buttons(message)
        preferred = []
        excluded = set()
        for button in buttons:
            label = _normalize_caption_text(button.get("label", "")).casefold()
            url = button.get("url")
            if not url:
                continue
            if "update channel" in label or "ᴜᴩᴅᴀᴛᴇ ᴄʜᴀɴɴᴇʟ" in (button.get("label", "")).casefold():
                excluded.add(str(url).strip())
                continue
            if "join now" in label or "ᴊᴏɪɴ ɴᴏᴡ" in (button.get("label", "")).casefold():
                preferred.append(str(url).strip())

        # get_message_links includes caption entities, visible URLs and buttons.
        # Remove every URL attached to the unrelated update-channel button.
        candidates = preferred + [
            link for link in get_message_links(message)
            if link not in excluded
        ]
        for link in candidates:
            link = str(link).strip()
            parsed = parse_tme_url(link)
            if not parsed:
                continue
            kind = parsed.get("kind")
            if kind in ("invite", "invite_post", "private_post", "public_post"):
                found.append(link)
            elif kind == "public_channel":
                name = str(parsed.get("channel", "")).lower()
                if name and name != own and not name.endswith("bot") \
                        and name not in ("share", "addstickers", "joinchat"):
                    found.append(link)
        return list(dict.fromkeys(found))

    async def resolve_channel_link(self, url):
        """Turn a link handed out by the link-sharing bot into a channel entity."""
        parsed = parse_tme_url(url)
        if not parsed:
            raise RuntimeError(f"Not a Telegram link: {url}")
        kind = parsed["kind"]
        if kind in ("invite", "invite_post"):
            return await self.resolve_invite_channel(url)
        if kind in ("public_channel", "public_post"):
            entity = await self.client.get_entity(parsed["channel"])
            try:
                await self.client(JoinChannelRequest(entity))
            except UserAlreadyParticipantError:
                pass
            except Exception as exc:
                log.warning("Join of %s not completed: %s", url, exc)
            return entity
        if kind == "private_post":
            return await self._resolve_channel(parsed["channel"])
        raise RuntimeError(f"Unsupported channel link: {url}")

    @staticmethod
    def _title_tokens(text):
        words = re.findall(r"\w+", _normalize_caption_text(text or "").casefold())
        return {w for w in words if len(w) > 2}

    async def _peek_title(self, url):
        """Channel title behind a link WITHOUT joining it (None if unknown)."""
        parsed = parse_tme_url(url)
        try:
            if parsed["kind"] in ("invite", "invite_post"):
                info = await self.client(CheckChatInviteRequest(parsed["hash"]))
                return (getattr(info, "title", None)
                        or getattr(getattr(info, "chat", None), "title", None))
            if parsed["kind"] in ("public_channel", "public_post"):
                entity = await self.client.get_entity(parsed["channel"])
                return getattr(entity, "title", None)
            if parsed["kind"] == "private_post":
                entity = await self._resolve_channel(parsed["channel"])
                return getattr(entity, "title", None)
        except Exception as exc:
            log.warning("Could not read the title behind %s: %s", url, exc)
        return None

    async def channel_from_link_bot(self, bot_username, payload, title_hint=""):
        """Start the link-sharing bot with a payload and return the anime channel entity.

        The bot answers with a photo whose caption (and/or buttons) holds one or more
        channel links. Each link's channel title is read without joining; only the
        link that best matches the anime name is joined. Join requests that need an
        admin's approval are not bypassed.
        """
        peer = await self.client.get_entity(bot_username)
        command = "/start" + (f" {payload}" if payload else "")

        def has_channel_link(message):
            return bool(self._channel_links(message, bot_username))

        async def send():
            await self.client.send_message(peer, command)

        try:
            reply = await asyncio.wait_for(
                self._send_and_wait(peer, send, has_channel_link),
                Config.BOT_TIMEOUT,
            )
        except asyncio.TimeoutError:
            raise RuntimeError(
                f"Link bot {bot_username} sent no channel link within "
                f"{Config.BOT_TIMEOUT}s (it may require joining a channel first)."
            )

        urls = self._channel_links(reply, bot_username)
        wanted = self._title_tokens(title_hint)
        scored = []
        for index, url in enumerate(urls):
            title = await self._peek_title(url) if (wanted and len(urls) > 1) else None
            score = (len(wanted & self._title_tokens(title)) / len(wanted)) if (wanted and title) else 0.0
            scored.append((score, index, url, title))
            log.info("Link bot candidate %s -> %r (match %.2f)", url, title, score)
        if not scored:
            raise RuntimeError("Link bot answered but no usable channel link was found.")
        top = max(item[0] for item in scored)
        pool = [item for item in scored if item[0] == top]
        if top == 0 and len(scored) > 1:
            log.warning("No link matched %r; trying the first one", title_hint)
            pool = pool[:1]

        last_error = None
        for _score, _index, url, _title in sorted(pool, key=lambda item: item[1]):
            try:
                return await self.resolve_channel_link(url)
            except Exception as exc:
                last_error = exc
                log.warning("Link bot URL %s could not be opened: %s", url, exc)
        raise RuntimeError(
            f"Link bot answered but its channel could not be opened: {last_error}"
        )

    @staticmethod
    def peer_id_of(entity):
        """Bot API style id (-100...) for a channel entity."""
        return utils.get_peer_id(entity)

    async def set_thumbnail(self, photo):
        """Send the poster to the rename bot and reply to it with /sthumb."""
        peer = await self.client.get_entity(self.rename_bot)

        def saved(message):
            text = _normalize_caption_text(message.raw_text or "").casefold()
            return "thumbnail" in text and ("saved" in text or "success" in text)

        sent = await self.client.send_file(peer, photo)
        future, handler, new_builder, edit_builder = self._listen(peer, saved)
        try:
            # Give the Hindi rename bot time to finish receiving/indexing the photo.
            if str(self.rename_bot).casefold() == str(Config.HINDI_RENAME_BOT).casefold():
                await asyncio.sleep(max(0.0, Config.HINDI_STHUMB_DELAY))
            await self.client.send_message(peer, "/sthumb", reply_to=sent.id)
            await asyncio.wait_for(future, Config.BOT_TIMEOUT)
        except asyncio.TimeoutError:
            raise RuntimeError(
                f"Rename bot did not confirm the thumbnail within {Config.BOT_TIMEOUT}s."
            )
        finally:
            self._unlisten(handler, new_builder, edit_builder)
        log.info("Thumbnail saved in rename bot %s", self.rename_bot)

    async def send_to_dump(self, dump_entity, renamed_video, caption):
        """Put the renamed video in the dump channel with its new caption.

        The file is referenced, not re-uploaded. The returned message is the one
        later forwarded to the File Store bot.
        """
        sent = await self.client.send_file(
            dump_entity, renamed_video.media, caption=caption, parse_mode="html"
        )
        fresh = await self.client.get_messages(dump_entity, ids=sent.id)
        return fresh or sent
