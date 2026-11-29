import re
from telegram import Update
from telegram.ext import ContextTypes
from config import Config

def admin(update):
    return bool(update.effective_user and update.effective_user.id in Config.ADMIN_IDS)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    await update.effective_message.reply_text(
        "Welcome to Mahiru Auto Anime Uploader!\n"
        "Commands: /status /pause /resume /setposter /episode /setpoststicker /setnextposter /pending /retry"
    )

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    store = context.application.bot_data["store"]
    pending = await store.list_pending(100)
    await update.effective_message.reply_text(
        f"Mahiru Status: {'PAUSED' if context.application.bot_data.get('paused') else 'RUNNING'}\n"
        f"Pending/partial episodes: {len(pending)}\n"
        f"Sources: {len(Config.SOURCE_CHANNELS)}\n"
        f"Rename: {Config.RENAME_BOT}\nFile Store: {Config.FILE_STORE_BOT}"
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
    if not admin(update): return
    msg = update.effective_message
    if not msg.photo or not context.args:
        await msg.reply_text("Send a poster photo with caption: /setposter Anime Name")
        return
    name = " ".join(context.args).strip().lower()
    await context.application.bot_data["store"].set_poster(name, msg.photo[-1].file_id)
    await msg.reply_text(f"Poster saved for {name}.")

async def pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update): return
    docs = await context.application.bot_data["store"].list_pending(15)
    if not docs:
        await update.effective_message.reply_text("No pending episodes.")
        return
    lines = [f"• {d.get('title')} S{d.get('season')} E{d.get('episode')} — {d.get('status')}" for d in docs]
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
    await context.application.bot_data["store"].set_default_poster(
        msg.photo[-1].file_id
    )
    await msg.reply_text("Default poster saved.")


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

    if not channel_id and args and re.fullmatch(r"-100\\d+", args[-1]):
        channel_id = args.pop()

    anime_name = " ".join(args).strip()
    if not anime_name or not channel_id:
        await msg.reply_text(
            "Usage:\\n"
            "1) Forward a post from the anime channel, then reply:\\n"
            "/addanimechannel Anime Name\\n\\n"
            "2) Or provide its ID:\\n"
            "/addanimechannel Anime Name -1001234567890"
        )
        return

    await context.application.bot_data["store"].set_anime_channel(
        anime_name, channel_id
    )
    await msg.reply_text(
        f"Saved destination for {anime_name}: {channel_id}\\n"
        "Mahiru will publish that anime's episode post there."
    )


async def animechannels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update):
        return
    docs = await context.application.bot_data["store"].list_anime_channels()
    if not docs:
        await update.effective_message.reply_text("No anime-specific channels saved.")
        return
    lines = [
        f"• {doc.get('anime_name')}: {doc.get('channel_id')}"
        for doc in docs
    ]
    await update.effective_message.reply_text("\\n".join(lines))


async def setpoststicker(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reply to a Telegram sticker with /setpoststicker to save it for announcements."""
    if not admin(update):
        return
    msg = update.effective_message
    replied = msg.reply_to_message
    if not replied or not replied.sticker:
        await msg.reply_text(
            "Reply to the sticker you want Mahiru to send after every episode post "
            "with /setpoststicker."
        )
        return
    await context.application.bot_data["store"].set_post_sticker(
        replied.sticker.file_id
    )
    await msg.reply_text("Sticker saved! Mahiru will send it after each episode post.")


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
