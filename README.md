<div align="center">

# ✦ MAHIRU AUTO ANIME UPLOADER ✦

### A Telegram-powered anime publishing automation system

**English + Hindi • Episode Detection • Quality Routing • Rename Pipeline • Auto Publishing**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Telegram](https://img.shields.io/badge/Platform-Telegram-26A5E4?logo=telegram&logoColor=white)
![Database](https://img.shields.io/badge/Database-MongoDB-47A248?logo=mongodb&logoColor=white)
![Hosting](https://img.shields.io/badge/Hosting-Render-46E3B7?logo=render&logoColor=111111)
![Status](https://img.shields.io/badge/Project-Personal%20Automation-8A63D2)

*Built to make repetitive anime episode publishing more organized, consistent, and hands-free.*

</div>

---

## ✨ Overview

**Mahiru Auto Anime Uploader** is a Telegram automation project that watches configured source channels, identifies anime episode announcements, retrieves the matching media, routes it through rename and file-store bots, and publishes formatted episode posts to destination channels.

The project keeps the **English and Hindi pipelines separate** so each can use its own source channels, channel mappings, rename bot, file-store bot, dump channel, database settings, and publishing destinations.

## 🖼️ Screenshots

A look at the publishing workflow and its Telegram output:

<table>
<tr>
<td width="50%"><img src="docs/screenshots/quality-selection.png" alt="Quality selection" width="100%"/><br/><sub><b>Quality selection</b> — choose the available episode quality.</sub></td>
<td width="50%"><img src="docs/screenshots/english-quality-pipeline.png" alt="English episode quality pipeline" width="100%"/><br/><sub><b>English pipeline</b> — formatted episode media posts.</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/hindi-quality-post.png" alt="Hindi episode quality post" width="100%"/><br/><sub><b>Hindi publishing</b> — season, episode, audio, and quality details.</sub></td>
<td width="50%"><img src="docs/screenshots/hindi-multi-quality.png" alt="Hindi multiple quality posts" width="100%"/><br/><sub><b>Multiple qualities</b> — separate quality versions for an episode.</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/screenshots/rename-thumbnail-flow.png" alt="Rename bot thumbnail workflow" width="100%"/><br/><sub><b>Thumbnail setup</b> — poster sent to the rename bot.</sub></td>
<td width="50%"><img src="docs/screenshots/episode-announcement.png" alt="Episode announcement" width="100%"/><br/><sub><b>Episode announcements</b> — channel-ready release messages.</sub></td>
</tr>
</table>

## 🚀 Key Features

- **Automatic source monitoring** — watches configured Telegram source channels.
- **Episode and season parsing** — detects anime names, season numbers, episode numbers, and multi-episode announcements.
- **Quality-based processing** — handles available quality versions in sequence.
- **Separate English and Hindi workflows** — independent channel mappings and bot integrations.
- **Hindi direct episode lookup** — `/hpost Anime Name SxxExx` can locate an episode in its saved anime channel without requiring a source announcement link.
- **Rename-bot integration** — sends the selected poster/thumbnail and media through the configured rename bot.
- **File-store integration** — forwards processed media to the configured file-store bot to generate share links.
- **Poster management** — anime-specific posters with a shared default fallback poster.
- **Episode and release announcements** — formatted captions and clickable watch links.
- **Sticker support** — configurable stickers for supported publishing steps.
- **Batch/season finishing tools** — tools for processing completed season batches.
- **Queue handling and recovery commands** — monitor pending jobs and retry failed work.
- **Health endpoints** — suitable for deployment behind a hosting health check.

## 🎞️ Media & File Handling

The workflow is designed around Telegram media messages and anime publishing assets, including:

| Media / asset | How it is used |
|---|---|
| Poster photos | Anime poster, announcement poster, and fallback artwork |
| Video files | Episode media sent through rename and file-store stages |
| Thumbnail images | Artwork attached to renamed episode videos |
| Stickers | Optional channel branding between configured posts |
| Captions / metadata | Anime title, season, episode, audio, and quality labels |
| Share links | File-store links used by watch/download buttons |

**File-size note:** the maximum file size depends on the Telegram account, bot, rename service, file-store service, and hosting limits in use. Some third-party rename bots enforce a 2 GB limit for non-premium users. Oversized files should be skipped and handled manually rather than assumed to upload successfully.

## 🔄 Workflow at a Glance

```mermaid
flowchart TD
    A[Source channel post] --> B[Detect anime / season / episode]
    B --> C{English or Hindi?}
    C -->|English| D[Find WATCH target and quality options]
    C -->|Hindi| E[Resolve saved anime channel and episode]
    D --> F[Send poster to English rename bot]
    E --> G[Send poster to Hindi rename bot]
    F --> H[Process quality video]
    G --> H
    H --> I[Rename media]
    I --> J[Send to file-store bot]
    J --> K[Collect share link]
    K --> L[Publish episode post]
    L --> M[Publish announcement / release post]
```

## 🧩 Technology Stack

- **Python** — application logic and asynchronous processing.
- **python-telegram-bot** — bot commands, callbacks, and admin controls.
- **Telethon** — user-session access to permitted Telegram channels and messages.
- **MongoDB** — anime/channel mappings, poster settings, and workflow data.
- **Flask / HTTP health endpoint** — hosting health checks.
- **Render + UptimeRobot** — example deployment and keep-alive setup.

## ⚙️ Configuration

Configure secrets and channel settings through environment variables. Keep credentials out of source control.

| Variable | Purpose |
|---|---|
| `BOT_TOKEN` | Telegram bot token |
| `API_ID` / `API_HASH` | Telegram application credentials |
| `USER_SESSION` | Telethon user session string |
| `MONGO_URI` | MongoDB connection URI |
| `MONGO_DB` | English database name |
| `SOURCE_CHANNELS` | English source channel IDs |
| `DESTINATION_CHANNEL` | Default English destination |
| `ANNOUNCEMENT_CHANNEL` | English announcement destination |
| `LOG_CHANNEL` | Job/error log channel |
| `BATCH_CHANNEL` | English batch/dump channel |
| `RENAME_BOT` | English rename bot username |
| `FILE_STORE_BOT` | English file-store bot username |
| `HINDI_MONGO_URI` | Optional separate Hindi MongoDB URI; falls back to `MONGO_URI` |
| `HINDI_MONGO_DB` | Hindi database name |
| `HINDI_SOURCE_CHANNELS` | Hindi source channel IDs |
| `HINDI_RENAME_BOT` | Hindi rename bot username |
| `HINDI_FILE_STORE_BOT` | Hindi file-store bot username |
| `HINDI_DUMP_CHANNEL` | Hindi dump channel ID |
| `HINDI_DESTINATION_CHANNEL` | Hindi episode destination |
| `HINDI_ANNOUNCEMENT_CHANNEL` | Hindi announcement destination |
| `HINDI_BATCH_CHANNEL` | Hindi batch channel |

Use your project's `config.py` as the final reference for defaults and optional settings. **Never commit `.env`, bot tokens, API hashes, MongoDB credentials, or user-session strings.**

## 🤖 Admin Commands

Commands below are registered in the current project build. Some commands require a reply to a photo, a channel ID, or an episode link.

### General

| Command | Use |
|---|---|
| `/start` | Show the bot welcome/help message |
| `/status` | Show current bot status |
| `/ping` | Check responsiveness |
| `/pause` | Pause automatic processing |
| `/resume` | Resume automatic processing |
| `/pending` | View pending jobs |
| `/retry` | Retry a failed job |
| `/data` or `/database` | Open database information/tools |

### Posters, channels & publishing

| Command | Use |
|---|---|
| `/setposter Anime Name` | Reply to a poster photo to save an anime-specific poster |
| `/defaultposter` | Save the shared fallback poster for English and Hindi |
| `/setdefaultposter` | Alternate command for the shared default poster |
| `/episode 01` | Reply to a photo to set an episode poster |
| `/addanimechannel` | Map an anime to its English destination channel |
| `/animechannels` | View configured anime channel mappings |
| `/delchannel` | Delete an anime channel mapping |
| `/viewposter` | View saved poster settings |
| `/delposter` | Delete a saved poster |
| `/setpoststicker` | Set the publishing sticker |
| `/setpostersticker` | Alias for `/setpoststicker` |
| `/setnextposter` | Set the next-release poster |
| `/setlogchannel` | Configure the log channel |
| `/setbatchchannel` | Configure the batch channel |
| `/post` | Queue a post using a Telegram post link |
| `/directpost` | Queue a direct episode post using its anime/episode details |
| `/finish` | Process/finish a season batch |
| `/cancelfinish` | Cancel an active finish operation |

### Hindi workflow

| Command | Use |
|---|---|
| `/hpost Naruto Shippuden S19E03` | Find and queue a specific episode from the saved Hindi anime channel |
| `/hindipost` | Hindi source-post workflow |
| `/hfinish` | Finish a Hindi batch/season workflow |
| `/addhindichannel` | Add a Hindi anime channel mapping |
| `/hindichannels` | View saved Hindi channel mappings |
| `/delhindichannel` | Delete a Hindi channel mapping |
| `/addhindisource` | Add a Hindi source channel |
| `/hindisources` | View Hindi source channels |
| `/delhindisource` | Remove a Hindi source channel |

### Season / network styling

| Command | Use |
|---|---|
| `/setseasonsticker` | Set the season-completion sticker |
| `/setendsticker` | Set the ending sticker |
| `/setnetworkposter` | Set the network/season-ending poster |

> Admin command arguments and reply requirements can vary by handler. Check the relevant handler before using a command in production.

## 🛠️ Installation & Deployment

1. Clone or download the project repository.
2. Install the dependencies listed in `requirements.txt`.
3. Create the required Telegram bot and API credentials.
4. Configure MongoDB and the required environment variables.
5. Ensure the Telethon user account has legitimate access to the configured source channels and destinations.
6. Run the application using the project's entry point (commonly `python bot.py`).
7. Deploy to your preferred Python host. For Render, configure the web service and health-check path used by your app.
8. Set up UptimeRobot only if your hosting plan and deployment strategy require an external keep-alive check.

Example dependency installation:

```bash
pip install -r requirements.txt
```

Example start command:

```bash
python bot.py
```

## 📁 Suggested Repository Layout

```text
Mahiru-Auto-Anime-Uploader/
├── bot.py
├── config.py
├── database/
│   └── mongo.py
├── handlers/
│   └── admin.py
├── services/
│   ├── hindi.py
│   ├── parser.py
│   ├── pipeline.py
│   └── telegram_bots.py
├── docs/
│   ├── screenshots/
│   └── videos/
├── requirements.txt
└── README.md
```

*Your repository may contain additional modules; keep its actual folder structure when applying this README.*

## 🎬 Video Demonstrations

GitHub README files can display uploaded video assets through repository links or GitHub-hosted attachments. Add your own short screen recordings to `docs/videos/` (for example, `english-upload-demo.mp4` and `hindi-upload-demo.mp4`) and link them here once available. No demo video was supplied with this README package, so no fictional demo link is included.

## 🔐 Security & Responsible Use

- Keep bot tokens, API credentials, MongoDB URIs, and user sessions private.
- Grant only the Telegram permissions the bot genuinely needs.
- Use the user session only in channels and chats where the account is authorized.
- Respect channel ownership, copyright, platform rules, and the permissions attached to every media source.
- Do not publish protected or restricted content without the required rights and authorization.
- Back up MongoDB before changing schemas or running bulk operations.

## 🧯 Troubleshooting

| Symptom | Things to check |
|---|---|
| Source post is skipped | Confirm the source channel is configured and the post matches the expected announcement format. |
| Episode not found in Hindi channel | Check the saved anime-to-channel mapping, season/episode caption, and whether the episode has actually been published there. |
| Rename bot does not accept thumbnail | Confirm the poster was sent in the expected format and allow the rename bot time to reply. |
| File is too large | Check the rename bot/file-store size limits; handle oversized episodes manually. |
| Share link is missing | Confirm the file-store bot completed its link-generation step. |
| Bot cannot delete an old post | Verify the exact destination chat, admin rights, and delete-message permission for the account performing the deletion. |
| Jobs remain pending | Check logs, queue state, network connectivity, and whether a previous bot interaction is waiting for a reply. |

## 🙌 Credits

**Project owner & workflow design:** Mahiru Auto Anime Uploader project owner.

**AI-assisted documentation:** README structure, technical writing, workflow diagrams, and presentation prepared with **ChatGPT (OpenAI)** — your AI coding/documentation buddy 😝

**Built with:** Python, Telegram, Telethon, python-telegram-bot, MongoDB, and the open-source ecosystem.

---

<div align="center">

### ✦ MAHIRU AUTO ANIME UPLOADER ✦

*Automate the workflow. Keep the uploads organized. Enjoy the anime.*

<sub>Documentation prepared with AI assistance. Update this README whenever commands, integrations, or deployment settings change.</sub>

</div>
