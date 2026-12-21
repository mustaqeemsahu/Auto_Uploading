"""Button-based admin panels.

/animechannels, /delchannel   -> anime channel list (paginated, tap to view/delete)
/viewposter, /delposter       -> poster list (tap to see the poster, delete it)
/data, /database              -> browse and clean every MongoDB collection

Everything is paginated with inline buttons so long lists never hit Telegram's
4096-character message limit.
"""
import html
import json
import re

from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup, Update
from telegram.ext import ContextTypes

from config import Config
from database.mongo import COLLECTIONS

PAGE_SIZE = 8


def _is_admin(update):
    return bool(update.effective_user and update.effective_user.id in Config.ADMIN_IDS)


def _store(context):
    return context.application.bot_data["store"]


def _pages(total):
    return max(1, -(-total // PAGE_SIZE))


def _clamp(page, total):
    return min(max(int(page), 0), _pages(total) - 1)


def _nav(prefix, page, pages):
    """Prev / page counter / Next row. `prefix` + ':<page>' is the callback data."""
    row = []
    if page > 0:
        row.append(Btn("◀ Prev", callback_data=f"{prefix}:{page - 1}"))
    row.append(Btn(f"{page + 1}/{pages}", callback_data="noop"))
    if page < pages - 1:
        row.append(Btn("Next ▶", callback_data=f"{prefix}:{page + 1}"))
    return row


async def noop_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()


async def _guard(update):
    """Answer the callback and return the query, or None for non-admins."""
    query = update.callback_query
    if not _is_admin(update):
        await query.answer("Not allowed.", show_alert=True)
        return None
    await query.answer()
    return query


# ======================================================================
# Anime channels:  /animechannels  /delchannel
# ======================================================================
async def _channels_page(store, page):
    total = await store.count_docs("anime_channels")
    if not total:
        return "No anime-specific channels saved.", None
    page = _clamp(page, total)
    docs = await store.list_docs(
        "anime_channels", page * PAGE_SIZE, PAGE_SIZE, "anime_name", 1
    )
    rows = [
        [Btn(f"📺 {d.get('anime_name', '?')}"[:60], callback_data=f"ac:v:{d['_id']}:{page}")]
        for d in docs
    ]
    rows.append(_nav("ac:l", page, _pages(total)))
    text = f"<b>Anime channels</b> — {total} saved\nTap one to see its details or delete it."
    return text, Markup(rows)


async def animechannels(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    text, markup = await _channels_page(_store(context), 0)
    await update.effective_message.reply_text(text, reply_markup=markup, parse_mode="HTML")


async def delchannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/delchannel Anime Name | /delchannel -100123... | /delchannel (opens the list)."""
    if not _is_admin(update):
        return
    msg = update.effective_message
    store = _store(context)
    raw = " ".join(context.args or []).strip()
    if not raw:
        text, markup = await _channels_page(store, 0)
        await msg.reply_text(
            text + "\n\nOr use: /delchannel Anime Name",
            reply_markup=markup, parse_mode="HTML",
        )
        return
    if re.fullmatch(r"-?\d{6,}", raw):
        removed = await store.delete_anime_channels_by_channel(raw)
        await msg.reply_text(
            f"Removed {removed} anime mapping(s) for channel {raw}."
            if removed else f"No anime is mapped to channel {raw}."
        )
        return
    if await store.delete_anime_channel(raw):
        await msg.reply_text(f"🗑 Removed the channel mapping for {raw}.")
    else:
        await msg.reply_text(f"No saved channel for '{raw}'. Check /animechannels.")


async def channels_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = await _guard(update)
    if not query:
        return
    store = _store(context)
    parts = query.data.split(":")
    action = parts[1]

    if action == "l":
        text, markup = await _channels_page(store, parts[2])
        await query.edit_message_text(text, reply_markup=markup, parse_mode="HTML")
        return

    oid, page = parts[2], parts[3]
    doc = await store.get_doc("anime_channels", oid)
    if not doc:
        text, markup = await _channels_page(store, page)
        await query.edit_message_text("That channel was already removed.\n\n" + text,
                                      reply_markup=markup, parse_mode="HTML")
        return
    name = html.escape(str(doc.get("anime_name", "?")))

    if action == "v":
        notice = doc.get("notice_message_id")
        text = (
            f"<b>📺 {name}</b>\n"
            f"Channel ID: <code>{html.escape(str(doc.get('channel_id')))}</code>\n"
            f"Current next-episode post: {notice if notice else 'none'}"
        )
        markup = Markup([[
            Btn("🗑 Delete", callback_data=f"ac:d:{oid}:{page}"),
            Btn("⬅ Back", callback_data=f"ac:l:{page}"),
        ]])
        await query.edit_message_text(text, reply_markup=markup, parse_mode="HTML")
    elif action == "d":
        markup = Markup([[
            Btn("✅ Yes, delete", callback_data=f"ac:y:{oid}:{page}"),
            Btn("✖ No", callback_data=f"ac:v:{oid}:{page}"),
        ]])
        await query.edit_message_text(
            f"Delete the channel mapping for <b>{name}</b>?\n"
            "Only the saved mapping is removed; the Telegram channel is untouched. "
            "New episodes will go to the default destination channel.",
            reply_markup=markup, parse_mode="HTML",
        )
    elif action == "y":
        await store.delete_doc("anime_channels", oid)
        text, markup = await _channels_page(store, page)
        await query.edit_message_text(f"🗑 Deleted {name}.\n\n" + text,
                                      reply_markup=markup, parse_mode="HTML")


# ======================================================================
# Posters:  /viewposter  /delposter
# ======================================================================
async def _posters_page(store, page):
    entries = await store.list_posters()
    if not entries:
        return "No posters saved yet.", None
    page = _clamp(page, len(entries))
    chunk = entries[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    rows = [[Btn(e["label"][:60], callback_data=f"pp:s:{e['id']}:{page}")] for e in chunk]
    rows.append(_nav("pp:l", page, _pages(len(entries))))
    text = f"<b>Posters</b> — {len(entries)} saved\nTap one to view it (you can delete it from there)."
    return text, Markup(rows)


async def viewposter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    store = _store(context)
    msg = update.effective_message
    raw = " ".join(context.args or []).strip().casefold()
    if raw:  # /viewposter Anime Name  -> send it straight away
        entry = next(
            (e for e in await store.list_posters() if raw in e["label"].casefold()), None
        )
        if entry:
            await msg.reply_photo(
                entry["file_id"], caption=entry["label"],
                reply_markup=Markup([[Btn("🗑 Delete", callback_data=f"pp:d:{entry['id']}:0")]]),
            )
            return
    text, markup = await _posters_page(store, 0)
    await msg.reply_text(text, reply_markup=markup, parse_mode="HTML")


async def delposter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/delposter Anime Name | default | next | episode 5 | (no args: opens the list)."""
    if not _is_admin(update):
        return
    msg = update.effective_message
    store = _store(context)
    raw = " ".join(context.args or []).strip()
    if not raw:
        text, markup = await _posters_page(store, 0)
        await msg.reply_text(
            text + "\n\nOr use: /delposter Anime Name, /delposter episode 5, "
                   "/delposter default, /delposter next",
            reply_markup=markup, parse_mode="HTML",
        )
        return
    low = raw.casefold()
    episode = re.fullmatch(r"(?:episode|ep|e)\s*0*(\d{1,3})", low)
    if low == "default":
        ok, what = await store.delete_setting_poster("default_poster"), "default poster"
    elif low in ("next", "nextposter", "next-episode"):
        ok, what = await store.delete_setting_poster("next_episode_poster"), "next-episode poster"
    elif episode:
        number = int(episode.group(1))
        ok, what = await store.delete_episode_poster(number), f"Episode {number:02d} poster"
    else:
        ok, what = await store.delete_anime_poster(raw), f"poster for {raw}"
    await msg.reply_text(f"🗑 Deleted the {what}." if ok else f"No saved {what}. Check /viewposter.")


async def posters_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = await _guard(update)
    if not query:
        return
    store = _store(context)
    parts = query.data.split(":")
    action = parts[1]

    if action == "l":
        text, markup = await _posters_page(store, parts[2])
        await query.edit_message_text(text, reply_markup=markup, parse_mode="HTML")
        return

    oid, page = parts[2], parts[3]
    entry = await store.find_poster(oid)

    if action == "s":  # show the poster as a new message
        if not entry:
            await query.answer("That poster no longer exists.", show_alert=True)
            return
        try:
            await context.bot.send_photo(
                chat_id=query.message.chat_id, photo=entry["file_id"], caption=entry["label"],
                reply_markup=Markup([[Btn("🗑 Delete", callback_data=f"pp:d:{oid}:{page}")]]),
            )
        except Exception as exc:
            await query.answer(f"Could not send it: {exc}"[:190], show_alert=True)
        return

    # d / y / n act on the photo message itself (caption edits)
    if action == "d":
        if not entry:
            await query.edit_message_caption("Already deleted.")
            return
        await query.edit_message_caption(
            f"Delete {entry['label']}?",
            reply_markup=Markup([[
                Btn("✅ Yes, delete", callback_data=f"pp:y:{oid}:{page}"),
                Btn("✖ No", callback_data=f"pp:n:{oid}:{page}"),
            ]]),
        )
    elif action == "n":
        label = entry["label"] if entry else "Poster"
        await query.edit_message_caption(
            label,
            reply_markup=Markup([[Btn("🗑 Delete", callback_data=f"pp:d:{oid}:{page}")]]),
        )
    elif action == "y":
        if entry and await store.delete_poster_entry(entry):
            await query.edit_message_caption(f"🗑 Deleted: {entry['label']}")
        else:
            await query.edit_message_caption("Already deleted.")


# ======================================================================
# Database browser:  /data  /database
# ======================================================================
def _doc_label(coll, d):
    if coll == "episodes":
        season = d.get("season")
        episode = d.get("episode")
        tag = f"S{int(season):02d}" if season is not None else "S??"
        tag += f"E{int(episode):02d}" if episode is not None else "E??"
        return f"{d.get('title', '?')} {tag} · {d.get('status', '?')}"
    if coll == "posters":
        return f"poster: {d.get('anime_key')}"
    if coll == "episode_posters":
        return f"Episode {d.get('episode')} poster"
    if coll == "anime_channels":
        return f"{d.get('anime_name')} → {d.get('channel_id')}"
    if coll == "settings":
        return f"setting: {d.get('key')}"
    if coll == "source_cursors":
        return f"source {d.get('source_id')} @ {d.get('message_id')}"
    if coll == "season_stickers":
        return f"Season {d.get('season')} sticker"
    if coll == "finish_jobs":
        return f"{d.get('title')} S{d.get('season')} · {d.get('status')}"
    return str(d.get("_id"))


def _preview(doc):
    text = json.dumps(doc, indent=1, default=str, ensure_ascii=False)
    if len(text) > 3000:
        text = text[:3000] + "\n…(truncated)"
    return html.escape(text)


async def _db_root(store):
    rows = []
    for index, coll in enumerate(COLLECTIONS):
        count = await store.count_docs(coll)
        rows.append([Btn(f"{coll} ({count})", callback_data=f"db:c:{index}:0")])
    return "<b>Database</b>\nTap a collection to browse it and delete unwanted data.", Markup(rows)


async def _db_collection(store, index, page):
    coll = COLLECTIONS[index]
    total = await store.count_docs(coll)
    if not total:
        return f"<b>{coll}</b> is empty.", Markup([[Btn("⬅ Back", callback_data="db:r")]])
    page = _clamp(page, total)
    docs = await store.list_docs(coll, page * PAGE_SIZE, PAGE_SIZE)
    rows = [
        [Btn(_doc_label(coll, d)[:60], callback_data=f"db:i:{index}:{d['_id']}:{page}")]
        for d in docs
    ]
    rows.append(_nav(f"db:c:{index}", page, _pages(total)))
    rows.append([
        Btn("🧹 Clear all", callback_data=f"db:x:{index}"),
        Btn("⬅ Back", callback_data="db:r"),
    ])
    return f"<b>{coll}</b> — {total} document(s)", Markup(rows)


async def data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _is_admin(update):
        return
    text, markup = await _db_root(_store(context))
    await update.effective_message.reply_text(text, reply_markup=markup, parse_mode="HTML")


async def data_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = await _guard(update)
    if not query:
        return
    store = _store(context)
    parts = query.data.split(":")
    action = parts[1]

    async def show(text, markup):
        await query.edit_message_text(text, reply_markup=markup, parse_mode="HTML")

    if action == "r":
        await show(*await _db_root(store))
        return

    index = int(parts[2])
    coll = COLLECTIONS[index]

    if action == "c":
        await show(*await _db_collection(store, index, parts[3]))
    elif action == "x":
        await show(
            f"⚠️ Delete <b>ALL</b> documents in <b>{coll}</b>? This cannot be undone.",
            Markup([[
                Btn("✅ Yes, clear it", callback_data=f"db:z:{index}"),
                Btn("✖ No", callback_data=f"db:c:{index}:0"),
            ]]),
        )
    elif action == "z":
        removed = await store.clear_collection(coll)
        text, markup = await _db_collection(store, index, 0)
        await show(f"🧹 Removed {removed} document(s) from {coll}.\n\n" + text, markup)
    else:
        oid, page = parts[3], parts[4]
        doc = await store.get_doc(coll, oid)
        if not doc:
            text, markup = await _db_collection(store, index, page)
            await show("That document was already removed.\n\n" + text, markup)
            return
        if action == "i":
            await show(
                f"<b>{html.escape(_doc_label(coll, doc))}</b>\n<pre>{_preview(doc)}</pre>",
                Markup([[
                    Btn("🗑 Delete", callback_data=f"db:d:{index}:{oid}:{page}"),
                    Btn("⬅ Back", callback_data=f"db:c:{index}:{page}"),
                ]]),
            )
        elif action == "d":
            await show(
                f"Delete <b>{html.escape(_doc_label(coll, doc))}</b> from {coll}?",
                Markup([[
                    Btn("✅ Yes, delete", callback_data=f"db:y:{index}:{oid}:{page}"),
                    Btn("✖ No", callback_data=f"db:i:{index}:{oid}:{page}"),
                ]]),
            )
        elif action == "y":
            await store.delete_doc(coll, oid)
            text, markup = await _db_collection(store, index, page)
            await show("🗑 Deleted.\n\n" + text, markup)
