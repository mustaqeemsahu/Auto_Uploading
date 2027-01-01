import re
import time
from telegram import Update
from telegram.ext import ContextTypes
from config import Config
from services.parser import parse_tme_url

def admin(update):
    return bool(update.effective_user and update.effective_user.id in Config.ADMIN_IDS)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    await update.effective_message.reply_text(
        "Welcome to Mahiru Auto Anime Uploader!\n\n"
        "Status: /ping /status /pause /resume /pending /retry\n"
        "Posters: /setposter /setdefaultposter /defaultposter /episode /setnextposter "
        "/viewposter /delposter\n"
        "Channels: /addanimechannel /animechannels /delchannel /setlogchannel\n"
        "Stickers: /setpoststicker /setpostersticker\n"
        "Manual: /post /directpost\n"
        "Season batch: /setbatchchannel /finish /redo /repost /cancelfinish\n"
        "Season extras: /setseasonsticker /setendsticker /setnetworkposter\n"
        "Hindi: /hpost [redo] /hfinish /hredo /hrepost /hindipost /sethindichannel /addhindichannel /hindichannels /delhindichannel\n"
        "Hindi sources: /hindisources /addhindisource /delhindisource\n"
        "Database: /data"
    )

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    store = context.application.bot_data["store"]
    pending = await store.list_pending(100)
    hindi_pending = await context.application.bot_data["hindi_store"].list_pending(100)
    await update.effective_message.reply_text(
        f"Mahiru Status: {'PAUSED' if context.application.bot_data.get('paused') else 'RUNNING'}\n"
        f"Pending/partial episodes: {len(pending)} English, {len(hindi_pending)} Hindi\n"
        f"Sources: {len(Config.SOURCE_CHANNELS)}\n"
        f"Rename: {Config.RENAME_BOT}\nFile Store: {Config.FILE_STORE_BOT}"
    )

async def ping(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    started = time.perf_counter()
    sent = await update.effective_message.reply_text("Pinging Mahiru...")
    latency_ms = (time.perf_counter() - started) * 1000
    boot = context.application.bot_data.get("started_at")
    uptime = int(time.time() - boot) if boot else 0
    days, rem = divmod(uptime, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    await sent.edit_text(
        "<b>Mahiru System Check</b>\n"
        f"⚡ Response: <b>{latency_ms:.0f} ms</b>\n"
        f"⏱ Runtime: <b>{days}d {hours}h {minutes}m {seconds}s</b>\n"
        f"📡 Status: <b>{'PAUSED' if context.application.bot_data.get('paused') else 'ONLINE'}</b>",
        parse_mode="HTML",
    )


async def pause(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update): return
    context.application.bot_data["paused"] = True
    await update.effective_message.reply_text("Processing paused.")

async def resume(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update): return
    context.application.bot_data["paused"] = False
    await update.effective_message.reply_text("Processing resumed.")

async def setposter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    msg = update.effective_message
    photo_message = msg if msg.photo else msg.reply_to_message
    if not photo_message or not photo_message.photo or not context.args:
        await msg.reply_text(
            "Reply to an anime poster photo with /setposter Anime Name."
        )
        return
    name = " ".join(context.args).strip()
    file_id = photo_message.photo[-1].file_id
    await context.application.bot_data["store"].set_poster(name, file_id)
    # Keep the same anime-specific poster available to the independent Hindi DB.
    await context.application.bot_data["hindi_store"].set_poster(name, file_id)
    await msg.reply_text(f"Anime poster saved for {name} (English + Hindi).")


async def pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update): return
    english = await context.application.bot_data["store"].list_pending(15)
    hindi = await context.application.bot_data["hindi_store"].list_pending(15)
    if not english and not hindi:
        await update.effective_message.reply_text("No pending episodes.")
        return
    lines = [f"• {d.get('title')} S{d.get('season')} E{d.get('episode')} — {d.get('status')}" for d in english]
    lines += [f"• [Hindi] {d.get('title')} S{d.get('season')} E{d.get('episode')} — {d.get('status')}" for d in hindi]
    await update.effective_message.reply_text("\n".join(lines))

async def retry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update): return
    await update.effective_message.reply_text(
        "Retry is currently performed by reposting the source announcement after checking /pending. "
        "Automatic retry scheduling is disabled to avoid duplicate third-party bot submissions."
    )


async def setdefaultposter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    msg = update.effective_message
    if not msg.photo:
        await msg.reply_text("Send a photo with caption /setdefaultposter")
        return
    file_id = msg.photo[-1].file_id
    await context.application.bot_data["store"].set_default_poster(file_id)
    await context.application.bot_data["hindi_store"].set_default_poster(file_id)
    await msg.reply_text(
        "Default poster saved for BOTH English and Hindi. It will be used "
        "whenever an anime-specific /setposter is not available."
    )


async def defaultposter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Set the shared English + Hindi fallback poster."""
    if not admin(update):
        return
    msg = update.effective_message
    photo_message = msg if msg.photo else msg.reply_to_message
    if not photo_message or not photo_message.photo:
        await msg.reply_text("Send a photo with caption /defaultposter, or reply to a photo with /defaultposter.")
        return
    file_id = photo_message.photo[-1].file_id
    await context.application.bot_data["store"].set_default_poster(file_id)
    await context.application.bot_data["hindi_store"].set_default_poster(file_id)
    await msg.reply_text(
        "Shared default poster saved for BOTH English and Hindi. "
        "It will be used when no anime-specific /setposter exists."
    )


async def episodeposter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reply to a poster photo with /episode 1 to save the global episode-1 poster."""
    if not admin(update):
        return
    msg = update.effective_message
    if not context.args or not context.args[0].isdigit():
        await msg.reply_text(
            "Reply to a poster photo with /episode 1 (or /episode 01)."
        )
        return
    replied = msg.reply_to_message
    if not replied or not replied.photo:
        await msg.reply_text(
            "You must REPLY to a poster photo with /episode 1."
        )
        return
    number = int(context.args[0])
    if not 1 <= number <= 24:
        await msg.reply_text("Episode poster number must be between 1 and 24.")
        return
    await context.application.bot_data["store"].set_episode_poster(
        number, replied.photo[-1].file_id
    )
    await msg.reply_text(
        f"Saved poster for Episode {number:02d}. "
        "It will be used for episodes with that episode number."
    )


def _forwarded_channel_id(message):
    origin = getattr(message, "forward_origin", None)
    chat = getattr(origin, "chat", None)
    if chat and getattr(chat, "id", None):
        return chat.id
    # Older Bot API forward fields (where available).
    return getattr(message, "forward_from_chat", None).id if getattr(
        message, "forward_from_chat", None
    ) else None


async def addanimechannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /addanimechannel Anime Name
    Reply to a forwarded channel post; OR append channel ID:
    /addanimechannel Anime Name -1001234567890
    """
    if not admin(update):
        return
    msg = update.effective_message
    args = list(context.args or [])
    channel_id = None

    if msg.reply_to_message:
        channel_id = _forwarded_channel_id(msg.reply_to_message)

    if not channel_id and args and re.fullmatch(r"-100\d+", args[-1]):
        channel_id = args.pop()

    anime_name = " ".join(args).strip()
    if not anime_name or not channel_id:
        await msg.reply_text(
            "Usage:\n"
            "1) Forward a post from the anime channel, then reply:\n"
            "/addanimechannel Anime Name\n\n"
            "2) Or provide its ID:\n"
            "/addanimechannel Anime Name -1001234567890"
        )
        return

    await context.application.bot_data["store"].set_anime_channel(
        anime_name, channel_id
    )
    await msg.reply_text(
        f"Saved destination for {anime_name}: {channel_id}\n"
        "Mahiru will publish that anime's episode post there."
    )


async def setpoststicker(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reply to a Telegram sticker with /setpoststicker to use it after episode and announcement posts."""
    if not admin(update):
        return
    msg = update.effective_message
    replied = msg.reply_to_message
    if not replied or not replied.sticker:
        await msg.reply_text(
            "Reply to the sticker you want Mahiru to send after every episode post "
            "and every announcement post with /setpoststicker."
        )
        return
    await context.application.bot_data["store"].set_post_sticker(
        replied.sticker.file_id
    )
    await msg.reply_text("Sticker saved! Mahiru will send the same sticker after each episode post and each announcement post.")


async def setnextposter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reply to the weekly reminder image with /setnextposter."""
    if not admin(update):
        return
    msg = update.effective_message
    replied = msg.reply_to_message
    if not replied or not replied.photo:
        await msg.reply_text(
            "Reply to the photo you want on the weekly next-episode reminder "
            "with /setnextposter."
        )
        return
    await context.application.bot_data["store"].set_next_episode_poster(
        replied.photo[-1].file_id
    )
    await msg.reply_text("Weekly next-episode reminder poster saved.")


async def setlogchannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    msg = update.effective_message
    channel_id = None
    replied = msg.reply_to_message
    if replied:
        origin = getattr(replied, "forward_origin", None)
        chat = getattr(origin, "chat", None)
        if chat:
            channel_id = chat.id
        elif getattr(replied, "forward_from_chat", None):
            channel_id = replied.forward_from_chat.id
    if not channel_id and context.args:
        channel_id = context.args[0]
    if not channel_id:
        await msg.reply_text(
            "Forward a message from your private log channel and reply /setlogchannel, "
            "or use /setlogchannel -1001234567890."
        )
        return
    await context.application.bot_data["store"].set_log_channel(channel_id)
    await msg.reply_text(f"Log channel saved: {channel_id}")


async def directpost(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    msg = update.effective_message
    raw = " ".join(context.args or []).strip()
    match = re.match(r"^(.*?)\s+S(\d{1,2})E(\d{1,3})$", raw, re.I)
    if not match:
        await msg.reply_text("Usage: /directpost Anime Name S01E03")
        return
    anime_name = match.group(1).strip()
    season, episode = int(match.group(2)), int(match.group(3))
    pipeline = context.application.bot_data["pipeline"]
    position = await pipeline.enqueue_direct_post(
        anime_name, season, episode, notify_chat_id=update.effective_chat.id
    )
    await msg.reply_text(
        f"Queued: {anime_name} S{season:02d}E{episode:02d}.\n"
        f"Queue position: {position}\n"
        "You can continue using admin commands while Mahiru processes it."
    )


async def post_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    msg = update.effective_message
    if not context.args:
        await msg.reply_text(
            "Usage: /post https://t.me/channel/123\n"
            "Private invite post: /post https://t.me/+INVITE?post=32"
        )
        return
    url = context.args[0].strip()
    pipeline = context.application.bot_data["pipeline"]
    position = await pipeline.enqueue_post_link(
        url, notify_chat_id=update.effective_chat.id
    )
    await msg.reply_text(
        "Telegram post added to Mahiru's queue.\n"
        f"Queue position: {position}\n"
        "You can continue using /addanimechannel, poster commands, and other "
        "admin commands while it processes."
    )


def _channel_from_text(value):
    """Accept -100123..., 123... (raw id), or a t.me/c/<id>/<msg> link."""
    value = (value or "").strip()
    link = re.search(r"t\.me/c/(\d+)", value)
    if link:
        return int("-100" + link.group(1))
    if re.fullmatch(r"-100\d+", value):
        return int(value)
    if re.fullmatch(r"\d{6,}", value):
        return int("-100" + value)
    return None


async def setbatchchannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Dump channel used by /finish. The File Store bot must be admin there."""
    if not admin(update):
        return
    msg = update.effective_message
    args = list(context.args or [])
    hindi = bool(args) and args[0].casefold() == "hindi"
    if hindi:
        args = args[1:]
    store = context.application.bot_data["hindi_store" if hindi else "store"]
    channel_id = None
    if msg.reply_to_message:
        channel_id = _forwarded_channel_id(msg.reply_to_message)
    if not channel_id and args:
        channel_id = _channel_from_text(args[0])
    if not channel_id:
        current = await store.get_batch_channel()
        await msg.reply_text(
            "Usage:\n/setbatchchannel -1001234567890   (English)\n/setbatchchannel hindi -1001234567890   (Hindi)\n"
            "or forward a post from the batch channel and reply to it with /setbatchchannel\n\n"
            f"Current batch channel: {current or (Config.HINDI_BATCH_CHANNEL if hindi else Config.BATCH_CHANNEL) or 'not set'}"
        )
        return
    await store.set_batch_channel(channel_id)

    notes = []
    try:
        chat = await context.bot.get_chat(channel_id)
        member = await context.bot.get_chat_member(channel_id, context.bot.id)
        notes.append(f"Channel: {chat.title}")
        if member.status not in ("administrator", "creator"):
            notes.append("⚠️ The bot is not an admin there, so it cannot send the quality-separator sticker.")
    except Exception:
        notes.append("⚠️ The bot cannot see this channel yet. Add it as admin (needed for stickers).")
    notes.append("Also make sure the File Store bot is admin there and your user account is a member.")
    await msg.reply_text(f"Batch channel saved: {channel_id}\n" + "\n".join(notes))


async def finish(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/finish <Episode 1 post link> [last episode post link] [redo]"""
    if not admin(update):
        return
    msg = update.effective_message
    links = [a for a in (context.args or []) if parse_tme_url(a)]
    redo = any(a.casefold() == "redo" for a in (context.args or []))
    repost = any(a.casefold() in ("repost", "reposts") for a in (context.args or []))
    if not links or not parse_tme_url(links[0]) or parse_tme_url(links[0])["kind"] not in (
        "public_post", "private_post", "invite_post"
    ):
        await msg.reply_text(
            "Usage: /finish <Episode 1 post link>\n"
            "Example: /finish https://t.me/c/1234567890/45\n\n"
            "Mahiru reads the title/season from that post, takes every episode post of "
            "that season up to the channel's last one, sends them quality by quality to "
            "the batch channel and makes one File Store batch link.\n"
            "Optional: add the last episode post link to stop there, 'redo' to build everything "
            "again, or 'repost' to only publish the season posts again (keeps the files/batches)."
        )
        return
    pipeline = context.application.bot_data["pipeline"]
    position = await pipeline.enqueue_finish(
        links[0], links[1] if len(links) > 1 else None, redo,
        notify_chat_id=update.effective_chat.id, repost=repost,
    )
    await msg.reply_text(
        f"Season /finish queued (position {position}).\n"
        "I'll message you with progress. It uses the same queue as new uploads, "
        "so nothing runs in parallel."
    )


async def _queue_finish_action(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str, force_hindi: bool = False):
    """Queue a season redo/repost through the existing language-specific finish worker."""
    if not admin(update):
        return
    msg = update.effective_message
    args = list(context.args or [])
    hindi = force_hindi
    if args and args[0].casefold() in {"hindi", "hi"}:
        hindi = True
        args = args[1:]
    links = [a.strip() for a in args if parse_tme_url(a.strip())]
    if not links:
        command = "/hredo" if force_hindi and action == "redo" else "/hrepost" if force_hindi else f"/{action}"
        extra = "\nFor Hindi using the shared command: /" + action + " hindi <Episode 1 post link>" if not force_hindi else ""
        await msg.reply_text(
            f"Usage: {command} <Episode 1 post link> [last episode post link]" + extra +
            "\n\nredo = rebuild files/batches and publish again.\n"
            "repost = keep existing files/batch links and publish the season posts again."
        )
        return
    first = links[0]
    parsed = parse_tme_url(first)
    if not parsed or parsed.get("kind") not in ("public_post", "private_post", "invite_post"):
        await msg.reply_text("Please provide a Telegram channel post link, not a channel or bot link.")
        return
    last = links[1] if len(links) > 1 else None
    pipeline = context.application.bot_data["pipeline"]
    if hindi:
        if not pipeline.hindi.enabled:
            await msg.reply_text("Hindi flow is disabled. Check the Hindi bot and channel settings.")
            return
        position = await pipeline.hindi.enqueue_finish(
            first, last, redo=(action == "redo"), repost=(action == "repost"),
            notify_chat_id=update.effective_chat.id,
        )
        language = "Hindi"
    else:
        position = await pipeline.enqueue_finish(
            first, last, redo=(action == "redo"), repost=(action == "repost"),
            notify_chat_id=update.effective_chat.id,
        )
        language = "English"
    detail = "rebuild the season files and batch links" if action == "redo" else "reuse existing batch links and republish season posts"
    await msg.reply_text(
        f"{language} /{action} queued (position {position}).\n"
        f"Mahiru will {detail}."
    )

async def redo_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _queue_finish_action(update, context, "redo")


async def repost_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _queue_finish_action(update, context, "repost")


async def hindi_redo_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _queue_finish_action(update, context, "redo", force_hindi=True)


async def hindi_repost_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _queue_finish_action(update, context, "repost", force_hindi=True)


async def cancelfinish(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    context.application.bot_data["pipeline"].finish_cancel = True
    await update.effective_message.reply_text(
        "Cancel requested. The running /finish stops after the current file; "
        "progress is saved so you can resume later."
    )


async def hcancelfinish(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    context.application.bot_data["pipeline"].finish_cancel_hindi = True
    await update.effective_message.reply_text(
        "Hindi batch cancel requested. The current file will finish, then /hfinish will stop with progress saved."
    )


async def setseasonsticker(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reply to a sticker with /setseasonsticker 4 (the "SEASON 04" sticker)."""
    if not admin(update):
        return
    msg = update.effective_message
    replied = msg.reply_to_message
    if (not context.args or not context.args[0].isdigit()
            or not replied or not replied.sticker):
        await msg.reply_text(
            "Reply to the season's sticker with /setseasonsticker <season number>\n"
            "Example: /setseasonsticker 4"
        )
        return
    number = int(context.args[0])
    await context.application.bot_data["store"].set_season_sticker(
        number, replied.sticker.file_id
    )
    await msg.reply_text(f"Season {number:02d} sticker saved.")


async def setendsticker(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reply to the "END OF SEASON" sticker with /setendsticker."""
    if not admin(update):
        return
    msg = update.effective_message
    replied = msg.reply_to_message
    if not replied or not replied.sticker:
        await msg.reply_text("Reply to the END OF SEASON sticker with /setendsticker.")
        return
    await context.application.bot_data["store"].set_end_sticker(replied.sticker.file_id)
    await msg.reply_text("End-of-season sticker saved.")


async def setnetworkposter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reply to the photo used by the final "join our network" post."""
    if not admin(update):
        return
    msg = update.effective_message
    replied = msg.reply_to_message
    if not replied or not replied.photo:
        await msg.reply_text("Reply to the network post photo with /setnetworkposter.")
        return
    await context.application.bot_data["store"].set_network_poster(
        replied.photo[-1].file_id
    )
    await msg.reply_text("Network poster saved.")


# ----------------------------------------------------------------------
# Hindi flow
# ----------------------------------------------------------------------
def _hindi_store(context):
    return context.application.bot_data["hindi_store"]


async def hindipost(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/hindipost https://t.me/source/123 - process one Hindi source announcement now."""
    if not admin(update):
        return
    msg = update.effective_message
    pipeline = context.application.bot_data["pipeline"]
    if not pipeline.hindi.enabled:
        await msg.reply_text(
            "The Hindi flow is off. Fill HINDI_SOURCE_CHANNELS, HINDI_RENAME_BOT, "
            "HINDI_FILE_STORE_BOT and HINDI_DUMP_CHANNEL in config.py, then redeploy."
        )
        return
    if not context.args:
        await msg.reply_text("Usage: /hindipost https://t.me/channel/123")
        return
    position = await pipeline.hindi.enqueue_link(
        context.args[0].strip(), notify_chat_id=update.effective_chat.id
    )
    await msg.reply_text(f"Hindi post queued. Queue position: {position}")


async def hpost(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Usage: /hpost Anime Name S19E03 (or pass a source post URL)."""
    if not admin(update):
        return
    msg = update.effective_message
    args_text = " ".join(context.args or []).strip()
    if not args_text:
        await msg.reply_text("Usage: /hpost Naruto Shippuden S19E03 [redo]\nAdd redo to force a fresh upload. You can also pass a Hindi source-post link.")
        return
    if parse_tme_url(args_text.split()[0]):
        await hindipost(update, context)
        return
    redo = bool(re.search(r"(?i)(?:^|\s)redo\s*$", args_text))
    if redo:
        args_text = re.sub(r"(?i)(?:^|\s)redo\s*$", "", args_text).strip()
    match = re.search(r"(?i)\bS\s*0*(\d{1,2})\s*E\s*0*(\d{1,4})\s*$", args_text)
    if not match:
        await msg.reply_text("Usage: /hpost Naruto Shippuden S19E03 [redo]")
        return
    anime_name = args_text[:match.start()].strip(" -|:")
    if not anime_name:
        await msg.reply_text("Please include the anime name: /hpost Naruto Shippuden S19E03")
        return
    pipeline = context.application.bot_data["pipeline"]
    if not pipeline.hindi.enabled:
        await msg.reply_text("Hindi flow is disabled. Check the Hindi source and bot settings.")
        return
    position = await pipeline.hindi.enqueue_episode(
        anime_name, int(match.group(1)), int(match.group(2)),
        notify_chat_id=update.effective_chat.id, redo=redo,
    )
    action = "FORCE REDO" if redo else "check/upload"
    await msg.reply_text(
        f"Hindi direct episode queued ({action}): {anime_name} S{int(match.group(1)):02d}E{int(match.group(2)):02d}\n"
        f"Queue position: {position}. I will use the saved anime-channel mapping."
    )


async def hfinish(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Hindi season batch finish for direct video posts (no quality buttons)."""
    if not admin(update):
        return
    msg = update.effective_message
    args = list(context.args or [])
    links = [a for a in args if parse_tme_url(a)]
    if not links:
        await msg.reply_text(
            "Usage: /hfinish <Episode 1 post link> [Anime Name] [last post link] [redo]\n"
            "Example: /hfinish https://t.me/c/123456789/45 Naruto Shippuden\n\n"
            "Hindi channels are scanned for direct video posts and their Season/Episode/Quality captions; "
            "no quality buttons are required. Set the Hindi batch channel with /setbatchchannel hindi -100..."
        )
        return
    first_url = links[0]
    last_url = links[1] if len(links) > 1 else None
    reserved = {"redo", "repost", "reposts"}
    name_parts = [a for a in args if not parse_tme_url(a) and a.casefold() not in reserved]
    anime_name = " ".join(name_parts).strip() or None
    redo = any(a.casefold() == "redo" for a in args)
    repost = any(a.casefold() in ("repost", "reposts") for a in args)
    pipeline = context.application.bot_data["pipeline"]
    if not pipeline.hindi.enabled:
        await msg.reply_text("Hindi flow is disabled. Check HINDI_SOURCE_CHANNELS and Hindi bot/dump settings.")
        return
    position = await pipeline.hindi.enqueue_finish(
        first_url, last_url, redo, notify_chat_id=update.effective_chat.id,
        repost=repost, anime_name=anime_name,
    )
    await msg.reply_text(
        f"Hindi season /hfinish queued (position {position}).\n"
        "It will scan direct video messages by season, episode and quality, then build the Hindi batches."
    )


async def addhindichannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Hindi version of /addanimechannel: where this anime's HINDI posts are published."""
    if not admin(update):
        return
    msg = update.effective_message
    args = list(context.args or [])
    channel_id = _forwarded_channel_id(msg.reply_to_message) if msg.reply_to_message else None
    if not channel_id and args and re.fullmatch(r"-100\d+", args[-1]):
        channel_id = args.pop()
    name = " ".join(args).strip()
    if not name or not channel_id:
        await msg.reply_text(
            "Usage:\n1) Forward a post from the Hindi anime channel, then reply:\n"
            "/addhindichannel Anime Name\n\n2) Or: /addhindichannel Anime Name -1001234567890"
        )
        return
    await _hindi_store(context).set_anime_channel(name, channel_id)
    await msg.reply_text(
        f"Saved Hindi destination for {name}: {channel_id}\n"
        "Hindi episode and season posts for it go there."
    )


async def sethindichannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Set the Hindi source channel used by /hpost and automatic episode matching."""
    if not admin(update):
        return
    msg = update.effective_message
    args = list(context.args or [])
    channel_ref = None
    if msg.reply_to_message:
        channel_ref = _forwarded_channel_id(msg.reply_to_message)
    if not channel_ref and args and (
        re.fullmatch(r"-100\d+", args[-1]) or args[-1].startswith("@")
    ):
        channel_ref = args.pop()
    anime_name = " ".join(args).strip()
    if not anime_name or not channel_ref:
        await msg.reply_text(
            "Usage:\n"
            "1) Forward a post from the Hindi anime channel, reply to it with:\n"
            "/sethindichannel Anime Name\n\n"
            "2) Or provide its channel ID/username:\n"
            "/sethindichannel Anime Name -1001234567890\n"
            "/sethindichannel Anime Name @channelusername"
        )
        return
    pipeline = context.application.bot_data["pipeline"]
    try:
        if isinstance(channel_ref, str) and channel_ref.startswith("@"):
            entity = await pipeline.hindi.client.get_entity(channel_ref)
        else:
            entity = await pipeline.hindi._entity_from_id(channel_ref)
        saved_id = pipeline.hindi.flow.peer_id_of(entity)
        await _hindi_store(context).set_source_channel(anime_name, saved_id)
        await msg.reply_text(
            f"✅ Saved Hindi source channel for {anime_name}: {saved_id}\n"
            "Now /hpost and automatic Hindi uploads will search this channel."
        )
    except Exception as exc:
        await msg.reply_text(
            f"Could not access that channel with USER_SESSION: {type(exc).__name__}: {exc}"
        )


async def hindichannels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """List Hindi destination channels (saved with /addhindichannel)."""
    if not admin(update):
        return
    items = await _hindi_store(context).list_anime_channels()
    if not items:
        await update.effective_message.reply_text("No Hindi destination channels saved yet.")
        return
    text = "Hindi destination channels:\n" + "\n".join(
        f"{i}. {d.get('anime_name')} -> {d.get('channel_id')}" for i, d in enumerate(items, 1)
    )
    for start in range(0, len(text), 3800):
        await update.effective_message.reply_text(text[start:start + 3800])


async def delhindichannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/delhindichannel Anime Name"""
    if not admin(update):
        return
    name = " ".join(context.args or []).strip()
    if not name:
        await update.effective_message.reply_text("Usage: /delhindichannel Anime Name")
        return
    ok = await _hindi_store(context).delete_anime_channel(name)
    await update.effective_message.reply_text(
        f"Deleted the Hindi channel of {name}." if ok else f"No Hindi channel saved for {name}."
    )


async def hindisources(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """List the source anime channels the bot learned through the link-sharing bot."""
    if not admin(update):
        return
    items = await _hindi_store(context).list_source_channels()
    if not items:
        await update.effective_message.reply_text("No Hindi source channels learned yet.")
        return
    text = "Hindi source channels (learned from the link bot):\n" + "\n".join(
        f"{i}. {d.get('anime_name')} -> {d.get('channel_id')}" for i, d in enumerate(items, 1)
    )
    for start in range(0, len(text), 3800):
        await update.effective_message.reply_text(text[start:start + 3800])


async def addhindisource(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/addhindisource Anime Name -100... - set/fix a learned source channel by hand."""
    if not admin(update):
        return
    msg = update.effective_message
    args = list(context.args or [])
    channel_id = _forwarded_channel_id(msg.reply_to_message) if msg.reply_to_message else None
    if not channel_id and args and re.fullmatch(r"-100\d+", args[-1]):
        channel_id = args.pop()
    name = " ".join(args).strip()
    if not name or not channel_id:
        await msg.reply_text("Usage: /addhindisource Anime Name -1001234567890")
        return
    await _hindi_store(context).set_source_channel(name, channel_id)
    await msg.reply_text(f"Saved Hindi source channel for {name}: {channel_id}")


async def delhindisource(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/delhindisource Anime Name - forget it; the link bot is asked again next time."""
    if not admin(update):
        return
    name = " ".join(context.args or []).strip()
    if not name:
        await update.effective_message.reply_text("Usage: /delhindisource Anime Name")
        return
    ok = await _hindi_store(context).delete_source_channel(name)
    await update.effective_message.reply_text(
        f"Forgot the source channel of {name}." if ok else f"No source channel saved for {name}."
    )
