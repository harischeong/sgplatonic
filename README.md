# SGPlatonic Bot

A Telegram bot that helps people make new **platonic friends** in Singapore. Users can create profiles, optionally verify their identity, and get matched with others based on gender, location, and age proximity.

## Features

- **Profile Creation** — Users provide age, gender, and preferred meetup location
- **Optional Verification** — Users can verify their identity via document submission
- **Smart Matching** — Matches users with same gender, same location, and age within 3 years
- **Anonymous Chat** — Matched users can chat through the bot
- **Queue System** — Persistent queue for users waiting to be matched
- **Admin Panel** — Verify or reject user documents

## Prerequisites

- Python 3.8+
- A Telegram Bot Token (from [@BotFather](https://t.me/BotFather))

## Setup

### 1. Clone the repository

```bash
git clone <your-repo-url>
cd telegrambot
```

### 2. Create a virtual environment (recommended)

```bash
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate
```

### 3. Install dependencies

```bash
pip install python-telegram-bot python-dotenv
```

### 4. Configure environment variables

Copy the example environment file:

```bash
cp .env.example .env
```

Edit `.env` and fill in your values:

```env
TELEGRAM_BOT_TOKEN=your_bot_token_here
ADMIN_USER_ID=your_telegram_user_id
```

| Variable | Required | Description |
|----------|----------|-------------|
| `TELEGRAM_BOT_TOKEN` | ✅ Yes | Bot token from [@BotFather](https://t.me/BotFather) |
| `ADMIN_USER_ID` | No | Your Telegram user ID for admin commands. Get it from [@userinfobot](https://t.me/userinfobot) |
| `SGPLATONIC_DB_PATH` | No | SQLite database path (default: `sgplatonic.db`) |
| `LOG_LEVEL` | No | Logging level: DEBUG, INFO, WARNING, ERROR (default: `INFO`) |

### 5. Run the bot

```bash
python tutorial.py
```

## Bot Commands

### User Commands

| Command | Description |
|---------|-------------|
| `/start` | Create or view your profile |
| `/getmatch` | Find a match to chat with |
| `/endmatch` | End your current match |
| `/cancelqueue` | Remove yourself from the matching queue |
| `/cancel` | Cancel profile creation |

### Admin Commands

| Command | Description |
|---------|-------------|
| `/pending` | List all pending verification requests |
| `/verify <user_id>` | Approve a user's verification |
| `/reject <user_id>` | Reject a user's verification |

## How Matching Works

1. User completes their profile (age, gender, location)
2. User runs `/getmatch`
3. Bot searches the queue for a compatible match:
   - **Same gender**
   - **Same location** (North/South/East/West)
   - **Age within 3 years**
4. If found, both users are notified and can start chatting
5. If not found, user joins the queue and waits

## Verification Flow

1. User chooses to verify during or after profile creation
2. User consents to data processing terms
3. User uploads ID document (passport/driver's license) to Google Drive
4. User shares the link with the bot
5. Admin reviews and runs `/verify <user_id>` or `/reject <user_id>`
6. User is notified of the result

Verified users get a ✅ badge. Unverified users can still match, but their messages show "(age and gender unverified)".

## Database

The bot uses SQLite with three tables:

- `users` — User profiles and verification status
- `matches` — Active matches between users
- `queue` — Users waiting to be matched

The database is created automatically on first run.

## License

MIT

