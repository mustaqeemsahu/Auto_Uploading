# Mahiru Auto Anime Uploader — merged update

Complete Render-ready project assembled from the latest full project plus the newer v4 Python updates.

## Runtime
- Telethon user session monitors configured Telegram source channels and follows supported channel/post links.
- python-telegram-bot handles admin commands and publishes episode/announcement posts.
- MongoDB stores episode state, links, posters, channel mappings, source cursors, and log-channel settings.
- Quality links are processed sequentially under one pipeline lock to prevent two releases mixing.

## Admin commands
- `/start` — show command help.
- `/status` — show paused/running state and pending episodes.
- `/ping` — response latency, runtime, and online/paused state.
- `/pause` and `/resume` — pause/resume source processing.
- `/pending` — list pending or partial episodes.
- `/retry` — explains the current manual recovery procedure.
- `/setposter Anime Name` — reply to an anime poster photo to save the announcement poster for that anime.
- `/setdefaultposter` — send a photo with this caption to save the default poster.
- `/episode 1` through `/episode 24` — reply to a poster photo to save the episode-number poster used on episode posts.
- `/addanimechannel Anime Name` — reply to a forwarded post from the anime's destination channel to save its channel ID.
- `/addanimechannel Anime Name -1001234567890` — save a channel ID directly.
- `/animechannels` — list anime-specific channel mappings.
- `/setpoststicker` — reply to a sticker to send it after each announcement-channel post.
- `/setnextposter` — reply to a photo to save the weekly next-episode reminder image.
- `/setlogchannel -1001234567890` — set the log channel, or reply to a forwarded post from that channel with `/setlogchannel`.
- `/directpost Anime Name S01E03` — search configured source-channel history and process the matching WATCH announcement.
- `/post https://t.me/channel/123` — process a source announcement post or a direct quality post with metadata.

## Publishing behavior
1. An episode post is sent to its anime-specific channel when one is configured; otherwise it uses `DESTINATION_CHANNEL`.
2. The episode caption uses bold HTML formatting, two-digit season/episode numbers, fixed `Multi Quality`, and the permanent clickable `➪ Join Main : @Anime_Stream_Zone` blockquote.
3. Episode posts use the `/episode N` poster. If no episode poster exists, the configured default/next-episode poster is used as fallback; if no poster exists, a text post is sent.
4. The announcement channel gets the anime-specific `/setposter` image, with default/next-poster fallback, a clickable anime title, and a bold `Click Here To Watch & Download` button linking to the anime-channel episode post.
5. The configured `/setpoststicker` sticker is sent after the announcement-channel post.
6. A separate weekly reminder post is sent with the configured next-episode poster and the date seven days after the current India date. The linked channel URLs come from environment settings.

## Private channels and access
- A `t.me/c/<channel>/<message>` link identifies a private post; it does not itself grant membership or reveal an invite.
- The Telethon resolver refreshes the logged-in user's dialogs and normalizes Bot API `-100...` IDs to Telethon raw channel IDs. If the same user session has already joined the private channel, it should now find it.
- If the source announcement includes a valid `t.me/+...` or `joinchat/...` invite link, the bot can attempt to join using that invite. Approval-required or restricted channels still require the account owner's permitted access and cannot be bypassed.
- The user session must be the same Telegram account that joined the private channel. After manually joining, restart the Render service so the session/dialog state refreshes.

## Supported automation boundaries
- The source announcement must have a WATCH URL button.
- Quality buttons must contain supported Telegram URLs leading to a bot `/start` payload or a channel post containing such a bot link.
- Callback-only quality buttons, arbitrary web-app flows, and undocumented retrieval-bot menus are not guessed or bypassed.
- Forced-join checks, join requests, protected content, and bot access controls are not bypassed. Only use content you are authorized to download and redistribute.
- Third-party bot behavior can change. Test with one permitted episode before enabling live automation.

## Render setup
Create a Render **Web Service**:
- Build command: `pip install -r requirements.txt`
- Start command: `python bot.py`
- Health check path: `/health`

Set the variables from `.env.example` in Render. Required: `BOT_TOKEN`, `API_ID`, `API_HASH`, `USER_SESSION`, `MONGO_URI`, `SOURCE_CHANNELS`, `DESTINATION_CHANNEL`, and `ADMIN_IDS`. Set `ANNOUNCEMENT_CHANNEL` to the public announcement channel; if omitted, it falls back to `DESTINATION_CHANNEL`.

`USER_SESSION`, `API_HASH`, `BOT_TOKEN`, and `MONGO_URI` are secrets. Never commit them to GitHub or paste them into chat. If a bot token/session has been exposed, revoke or regenerate it.

## Python files
- `bot.py`
- `config.py`
- `database/mongo.py`
- `handlers/admin.py`
- `services/parser.py`
- `services/pipeline.py`
- `services/telegram_bots.py`
