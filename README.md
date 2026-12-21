# College Lecture Organizer Telegram Bot

A ready-to-run Telegram bot that organizes lectures from your college Telegram channel **by subject (مادة)** so students can browse, search, and download any lecture easily.

## Features

- **Organized by Subject (مادة):** Inline buttons show every subject and its lecture count (`📘 هياكل البيانات (12)`).
- **Paginated Lecture Lists:** Clean buttons with file icons (`📄` PDF, `🎬` video, `🎧` audio, `🔗` link) and a direct **Open in Channel** link.
- **Search:** `/search <keyword>` searches lecture titles and subject names.
- **Auto-Indexing New Channel Posts:** Add the bot as an **Admin** of your channel and tag posts with `#SubjectName` or `المادة: ...` — the bot adds them automatically.
- **Easy Import of Existing Lectures:** Telegram doesn't let bots read old channel history automatically, so just **Forward** any old post from your channel to the bot in private chat and tap the subject button (or use `/linklecture`).
- **Admin Controls:** Add/rename/delete subjects, rename/move/delete lectures, list all IDs, and export a JSON backup.
- **Zero External Database:** Uses local SQLite (`data/lectures.db`) automatically.

---

## Step-by-Step Setup

### 1. Create Your Bot on Telegram
1. Open Telegram and message **`@BotFather`**.
2. Send `/newbot` and follow the prompts (pick a display name and a username ending in `bot`).
3. Copy the **BOT_TOKEN** it gives you (looks like `123456789:AAH...`).

### 2. Get Your Telegram User ID
1. Message **`@userinfobot`** on Telegram.
2. Copy your numeric **Id** (e.g., `987654321`). This goes into `ADMIN_IDS` so only you can manage subjects and lectures.

### 3. Add the Bot as Admin of Your Channel
1. Open your college lectures channel → **Manage Channel** → **Administrators** → **Add Administrator**.
2. Search for your bot username and add it.
   - Keep **Post Messages** / channel access enabled (reading channel posts works automatically once it is an admin).

### 4. Configure `.env`
1. Copy `.env.example` to `.env` (or let `setup.bat` do it automatically).
2. Open `.env` in Notepad and set:
   ```env
   BOT_TOKEN=paste_your_token_here
   ADMIN_IDS=your_numeric_user_id
   ALLOWED_CHANNELS=
   NOTIFY_ADMINS=true
   ```
   *(Optional: After you forward one message from your channel to the bot, it will show you the channel ID like `-1001234567890` — you can paste it into `ALLOWED_CHANNELS` so the bot only indexes your channel.)*

### 5. Install Python & Run (Windows)
1. Install **Python 3.11 or newer** from https://www.python.org/downloads/
   - **Important:** Check the box **"Add Python to PATH"** during installation.
2. Double-click **`setup.bat`** (only needed once).
3. Double-click **`run.bat`** to start the bot!
4. Open your bot in Telegram and send `/start` or `/admin`.

---

## How to Add Lectures

### Method A: Old Lectures Already in Your Channel (Forward)
1. Forward any lecture message from your channel directly to the bot in private chat.
2. The bot detects the channel, message ID, file type, and suggests a title.
3. Tap the subject button (or **➕ مادة جديدة** to create one). Done!

### Method B: New Lectures (Automatic Indexing)
When posting in your channel, add a hashtag or a `المادة:` line in the caption/text:

**Example 1 (Hashtag):**
```text
#هياكل_البيانات
المحاضرة 3 - Linked Lists
```

**Example 2 (Explicit Labels):**
```text
المادة: هياكل البيانات
العنوان: المحاضرة 3 - Linked Lists
```

**Example 3 (English):**
```text
#Data_Structures
Lecture 3 - Linked Lists
```

### Method C: By Telegram Link or External URL
```text
/linklecture هياكل البيانات | المحاضرة 1 | https://t.me/your_channel/15
```
Also works with Google Drive / YouTube links:
```text
/linklecture Algorithms | Video Lecture 1 | https://youtu.be/...
```

---

## Admin Commands

| Command | Description |
| --- | --- |
| `/admin` | Show stats, channel config, and admin guide |
| `/addsubject <name>` | Add a new subject |
| `/renamesubject <old> \| <new>` | Rename a subject |
| `/deletesubject <name>` | Delete a subject and its lectures (with confirmation) |
| `/linklecture <subject> \| <title> \| <url>` | Add a lecture by channel post link or external URL |
| `/renamelecture <id> \| <new title>` | Rename a lecture |
| `/movelecture <id> \| <new subject>` | Move a lecture to another subject |
| `/deletelecture <id>` | Delete a lecture |
| `/listall` | List all subjects and lecture IDs |
| `/export` | Download a `lectures_backup.json` backup |
| `/channelid` | Instructions to get your channel ID |

## Student Commands

| Command | Description |
| --- | --- |
| `/start` or `/subjects` | Browse all subjects |
| `/search <keyword>` | Search lectures by title or subject |
| `/help` | Usage guide |
| `/cancel` | Cancel the current prompt |

---

## Hosting 24/7 (Optional)
While testing, the bot runs on your PC as long as `run.bat` is open. To keep it online 24/7, deploy this folder to any Python host (e.g., Railway, Render, Fly.io, PythonAnywhere, or a small Linux VPS) and mount a persistent volume for `data/lectures.db`.
