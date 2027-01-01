import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from telegram.ext import Application, CommandHandler, CallbackQueryHandler
from config import Config
from database.mongo import MongoStore
from database.routed import RoutedStore
from services.pipeline import MahiruPipeline
from handlers.admin import (start, status, ping, pause, resume, setposter, setdefaultposter, defaultposter, pending, retry, episodeposter, addanimechannel, setpoststicker, setnextposter, setlogchannel, directpost, post_link, setbatchchannel, finish, redo_command, repost_command, hindi_redo_command, hindi_repost_command, cancelfinish, setseasonsticker, setendsticker, setnetworkposter, hindipost, hpost, hfinish, hcancelfinish, hindichannels, addhindichannel, delhindichannel, hindisources, addhindisource, delhindisource, sethindichannel)
from handlers.panels import (animechannels, delchannel, viewposter, delposter, data, channels_cb, posters_cb, data_cb, noop_cb)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
log = logging.getLogger("mahiru")


class HealthHandler(BaseHTTPRequestHandler):
    """Small HTTP endpoint used by Render to verify the web service is alive."""

    def do_GET(self):
        if self.path not in ("/", "/health", "/healthz"):
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not found")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Mahiru Auto Anime Uploader is running")

    def log_message(self, format, *args):
        log.info("Health check: " + format, *args)


def start_health_server():
    """Bind an HTTP health server to Render's assigned port."""
    port = int(os.environ.get("PORT", "10000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    thread = threading.Thread(
        target=server.serve_forever,
        name="render-health-server",
        daemon=True,
    )
    thread.start()
    log.info("Render health server listening on 0.0.0.0:%s", port)
    return server

async def post_init(app):
    store = MongoStore(Config.MONGO_URI, Config.MONGO_DB)
    await store.connect()
    app.bot_data["store"] = store

    # Hindi has its own database (same server by default, own cluster if
    # HINDI_MONGO_URI is set). Posters/stickers/log channel stay shared.
    hindi_raw = MongoStore(Config.HINDI_MONGO_URI, Config.HINDI_MONGO_DB)
    await hindi_raw.connect()
    hindi_store = RoutedStore(store, hindi_raw)
    app.bot_data["hindi_raw_store"] = hindi_raw
    app.bot_data["hindi_store"] = hindi_store

    app.bot_data["paused"] = False
    import time
    app.bot_data["started_at"] = time.time()
    app.bot_data["pipeline"] = MahiruPipeline(app, store, hindi_store)
    await app.bot_data["pipeline"].start()
    log.info("Mahiru Auto Anime Uploader is online")

async def post_shutdown(app):
    pipeline = app.bot_data.get("pipeline")
    if pipeline:
        await pipeline.stop()
    for name in ("store", "hindi_raw_store"):
        item = app.bot_data.get(name)
        if item:
            await item.close()

def main():
    Config.validate()
    health_server = start_health_server()
    app = (Application.builder()
        .token(Config.BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build())
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("ping", ping))
    app.add_handler(CommandHandler("pause", pause))
    app.add_handler(CommandHandler("resume", resume))
    app.add_handler(CommandHandler("setposter", setposter))
    app.add_handler(CommandHandler("setdefaultposter", setdefaultposter))
    app.add_handler(CommandHandler("defaultposter", defaultposter))
    app.add_handler(CommandHandler("episode", episodeposter))
    app.add_handler(CommandHandler("addanimechannel", addanimechannel))
    app.add_handler(CommandHandler("animechannels", animechannels))
    app.add_handler(CommandHandler("setpoststicker", setpoststicker))
    app.add_handler(CommandHandler("setpostersticker", setpoststicker))
    app.add_handler(CommandHandler("setnextposter", setnextposter))
    app.add_handler(CommandHandler("setlogchannel", setlogchannel))
    app.add_handler(CommandHandler("directpost", directpost))
    app.add_handler(CommandHandler("post", post_link))
    app.add_handler(CommandHandler("pending", pending))
    app.add_handler(CommandHandler("retry", retry))
    app.add_handler(CommandHandler("delchannel", delchannel))
    app.add_handler(CommandHandler("viewposter", viewposter))
    app.add_handler(CommandHandler("delposter", delposter))
    app.add_handler(CommandHandler("data", data))
    app.add_handler(CommandHandler("database", data))
    app.add_handler(CommandHandler("setbatchchannel", setbatchchannel))
    app.add_handler(CommandHandler("finish", finish))
    app.add_handler(CommandHandler("redo", redo_command))
    app.add_handler(CommandHandler("repost", repost_command))
    app.add_handler(CommandHandler("hredo", hindi_redo_command))
    app.add_handler(CommandHandler("hrepost", hindi_repost_command))
    app.add_handler(CommandHandler("cancelfinish", cancelfinish))
    app.add_handler(CommandHandler("setseasonsticker", setseasonsticker))
    app.add_handler(CommandHandler("setendsticker", setendsticker))
    app.add_handler(CommandHandler("setnetworkposter", setnetworkposter))
    app.add_handler(CommandHandler("hindipost", hindipost))
    app.add_handler(CommandHandler("hpost", hpost))
    app.add_handler(CommandHandler("sethindichannel", sethindichannel))
    app.add_handler(CommandHandler("hfinish", hfinish))
    app.add_handler(CommandHandler("hcancelfinish", hcancelfinish))
    app.add_handler(CommandHandler("hindichannels", hindichannels))
    app.add_handler(CommandHandler("addhindichannel", addhindichannel))
    app.add_handler(CommandHandler("delhindichannel", delhindichannel))
    app.add_handler(CommandHandler("hindisources", hindisources))
    app.add_handler(CommandHandler("addhindisource", addhindisource))
    app.add_handler(CommandHandler("delhindisource", delhindisource))
    app.add_handler(CallbackQueryHandler(channels_cb, pattern=r"^ac:"))
    app.add_handler(CallbackQueryHandler(posters_cb, pattern=r"^pp:"))
    app.add_handler(CallbackQueryHandler(data_cb, pattern=r"^db:"))
    app.add_handler(CallbackQueryHandler(noop_cb, pattern=r"^noop$"))
    try:
        app.run_polling(drop_pending_updates=True)
    finally:
        health_server.shutdown()
        health_server.server_close()

if __name__ == "__main__":
    main()
