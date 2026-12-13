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
- `/animechannels` — paginated list of anime-specific channel mappings (tap to view/delete).
- `/setpoststicker` — reply to a sticker to send it after each announcement-channel post.
- `/setnextposter` — reply to a photo to save the weekly next-episode reminder image.
- `/setlogchannel -1001234567890` — set the log channel, or reply to a forwarded post from that channel with `/setlogchannel`.
- `/directpost Anime Name S01E03` — search configured source-channel history and process the matching WATCH announcement.
- `/post https://t.me/channel/123` — process a source announcement post or a direct quality post with metadata.

## New in this update
- `/animechannels` is now a paginated button list (8 per page). Tap an anime to see its channel and delete it, so it never hits Telegram's message-length limit.
- `/delchannel Anime Name` (or `/delchannel -100123...`) removes a saved channel mapping. With no arguments it opens the list.
- `/viewposter` lists every saved poster (anime, episode, default, next-episode); tap one to see it and delete it. `/viewposter Name` sends one directly.
- `/delposter Anime Name`, `/delposter episode 5`, `/delposter default`, `/delposter next` delete a poster. With no arguments it opens the poster list.
- `/data` (or `/database`) browses every MongoDB collection with buttons; open any document to see it and delete it, or clear a collection (always asks to confirm).
- `/setbatchchannel -100123...` (or reply to a forwarded post from it) sets the dump/batch channel used by `/finish`.
- `/finish <Episode 1 post link> [last post link] [redo]` builds a complete season: a batch link per quality plus the season post (see below). `/cancelfinish` stops it safely.

## Channel behavior (anime channel vs default destination)
- **Channel saved with `/addanimechannel`:** the bot deletes the previous "next episode" reminder, posts the episode quality post, sends the sticker, then posts the new next-episode reminder and remembers its message ID for next time.
- **No channel saved (falls back to `DESTINATION_CHANNEL`):** the bot sends only the episode quality post and the sticker. No next-episode reminder is posted, and nothing is deleted.
- The announcement-channel post is unchanged in both cases.
- The first episode after this update cannot delete a reminder that was posted before the update (its ID was not saved); delete that one by hand once.
- Deleting uses the bot first and falls back to the user session (needs admin rights in the channel), because bots can be refused on old messages.

## /finish — complete season (one batch link per quality)
1. Make sure `/setbatchchannel` is set. The bot must be admin there (for stickers), the File Store bot must be admin there, and the user session account must be a member. Use a channel that nothing else posts in.
2. Send `/finish https://t.me/c/<channel>/<Episode 1 post>`.
3. Mahiru reads Title and Season from that post, collects every episode post of that season up to the channel's last one, and reads the **audio of the last episode post** for the final post (so half-dual/half-sub anime get the right language).
4. For each quality in order (480p, 720p, 1080p, HDRip, 4K): episode 1..N are opened from their store links, renamed (`FINISH_RENAME=false` skips this) and sent to the batch channel, followed by a sticker. The File Store `/batch` flow then runs for that quality (first file -> that sticker) and gives **that quality's own batch link**.
5. In the anime channel the bot posts: **season sticker -> season quality post -> sticker -> END OF SEASON sticker -> "join our network" post**. The season post has the poster, Name / Season / Episodes / Quality / Language / Provider lines, and one button per quality pointing at its batch link.
- Set the extras once: `/setseasonsticker 4` (reply to the sticker, one per season), `/setendsticker`, `/setnetworkposter`; the normal post sticker comes from `/setpoststicker`. Anything not set is skipped. Optional `ADULT_CHANNEL_URL` adds the Adult/Hanime line to the network post.
- Progress is saved after every file, batch and post. If a step fails the job stops and tells you where; send the same `/finish` again to resume. Nothing is re-sent or posted twice.
- A finished season is not rebuilt unless you add `redo`.

## Queue time-out
A normal queue job (new episode, `/post`, `/directpost`) that is stuck for 30 minutes (`QUEUE_JOB_TIMEOUT`, seconds) is skipped with a log message and the queue moves to the next anime. It stays in `/pending` and can be retried. `/finish` is not capped as a whole (a season takes hours); each single step (one file, one batch) has the `FINISH_STEP_TIMEOUT` limit (default 30 min), then it stops and can be resumed.

New optional variables: `BATCH_CHANNEL`, `FINISH_RENAME`, `FINISH_STEP_TIMEOUT`, `QUEUE_JOB_TIMEOUT`, `BATCH_TIMEOUT`, `ADULT_CHANNEL_URL`.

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
- `handlers/panels.py`
- `services/parser.py`
- `services/pipeline.py`
- `services/telegram_bots.py`
