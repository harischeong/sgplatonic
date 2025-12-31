#!/usr/bin/env python3


from dotenv import load_dotenv
load_dotenv()



import logging
import os
import sqlite3
from datetime import datetime
from typing import Optional, Tuple

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)



LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=getattr(logging, LOG_LEVEL, logging.INFO),
)
logger = logging.getLogger(__name__)

# ---- Conversation states ----
ASK_AGE, ASK_GENDER, ASK_LOCATION, ASK_VERIFY_CHOICE, ASK_CONSENT, ASK_VERIFICATION, UPDATE_LOCATION, EDIT_PROFILE, EDIT_AGE, EDIT_GENDER, EDIT_LOCATION = range(11)

# ---- Admin user ID (set via environment variable) ----
ADMIN_USER_ID = int(os.environ.get("ADMIN_USER_ID", "0"))

# ---- DB (SQLite) ----
DB_PATH = os.environ.get("SGPLATONIC_DB_PATH", "sgplatonic.db")


def db_connect() -> sqlite3.Connection:
    # check_same_thread=False is handy if you later run DB ops from different threads;
    # PTB handlers are async but executed in an event loop. This keeps SQLite happy in most deployments.
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def db_init() -> None:
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id           INTEGER PRIMARY KEY,
                age               INTEGER NOT NULL,
                gender            TEXT NOT NULL CHECK(gender IN ('Male','Female')),
                location          TEXT NOT NULL,
                verification_link TEXT,
                verified          INTEGER DEFAULT 0,
                created_at        TEXT NOT NULL,
                updated_at        TEXT NOT NULL
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS matches (
                user_id     INTEGER PRIMARY KEY,
                partner_id  INTEGER NOT NULL,
                matched_at  TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(user_id),
                FOREIGN KEY(partner_id) REFERENCES users(user_id)
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS queue (
                user_id     INTEGER PRIMARY KEY,
                joined_at   TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            );
            """
        )
        # Index for quickly finding who is already a partner
        cur.execute("CREATE INDEX IF NOT EXISTS idx_matches_partner ON matches(partner_id);")
        
        # Migration: add verification columns if they don't exist
        cur.execute("PRAGMA table_info(users)")
        columns = [row[1] for row in cur.fetchall()]
        if "verification_link" not in columns:
            cur.execute("ALTER TABLE users ADD COLUMN verification_link TEXT")
        if "verified" not in columns:
            cur.execute("ALTER TABLE users ADD COLUMN verified INTEGER DEFAULT 0")
        
        conn.commit()
    finally:
        conn.close()


def upsert_user(user_id: int, age: int, gender: str, location: str, verification_link: str = None, verified: int = 0) -> None:
    now = datetime.utcnow().isoformat()
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT user_id, verified FROM users WHERE user_id = ?", (user_id,))
        row = cur.fetchone()
        if row:
            # Preserve existing verification status if not explicitly updating
            existing_verified = row["verified"]
            cur.execute(
                """
                UPDATE users
                SET age = ?, gender = ?, location = ?, verification_link = COALESCE(?, verification_link), 
                    verified = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (age, gender, location, verification_link, verified if verified else existing_verified, now, user_id),
            )
        else:
            cur.execute(
                """
                INSERT INTO users (user_id, age, gender, location, verification_link, verified, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, age, gender, location, verification_link, verified, now, now),
            )
        conn.commit()
    finally:
        conn.close()


def update_user_verification(user_id: int, verification_link: str) -> None:
    """Update just the verification link for a user."""
    now = datetime.utcnow().isoformat()
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE users
            SET verification_link = ?, updated_at = ?
            WHERE user_id = ?
            """,
            (verification_link, now, user_id),
        )
        conn.commit()
    finally:
        conn.close()


def update_user_location(user_id: int, location: str) -> None:
    """Update just the location for a user."""
    now = datetime.utcnow().isoformat()
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE users
            SET location = ?, updated_at = ?
            WHERE user_id = ?
            """,
            (location, now, user_id),
        )
        conn.commit()
    finally:
        conn.close()


def update_user_age(user_id: int, age: int) -> None:
    """Update just the age for an unverified user."""
    now = datetime.utcnow().isoformat()
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE users
            SET age = ?, updated_at = ?
            WHERE user_id = ?
            """,
            (age, now, user_id),
        )
        conn.commit()
    finally:
        conn.close()


def update_user_gender(user_id: int, gender: str) -> None:
    """Update just the gender for an unverified user."""
    now = datetime.utcnow().isoformat()
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            UPDATE users
            SET gender = ?, updated_at = ?
            WHERE user_id = ?
            """,
            (gender, now, user_id),
        )
        conn.commit()
    finally:
        conn.close()


def verify_user(user_id: int) -> bool:
    """Mark a user as verified. Returns False if user doesn't exist."""
    now = datetime.utcnow().isoformat()
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,))
        if not cur.fetchone():
            return False
        cur.execute(
            """
            UPDATE users
            SET verified = 1, updated_at = ?
            WHERE user_id = ?
            """,
            (now, user_id),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def reject_user(user_id: int) -> bool:
    """Remove a user's verification request (delete their profile). Returns False if user doesn't exist."""
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM users WHERE user_id = ?", (user_id,))
        if not cur.fetchone():
            return False
        cur.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
        conn.commit()
        return True
    finally:
        conn.close()


def get_pending_verifications() -> list:
    """Get all users waiting for verification."""
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT user_id, age, gender, location, verification_link, created_at
            FROM users
            WHERE verified = 0 AND verification_link IS NOT NULL
            ORDER BY created_at ASC
            """
        )
        return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def get_user_profile(user_id: int) -> Optional[sqlite3.Row]:
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        return cur.fetchone()
    finally:
        conn.close()


def is_user_verified(user_id: int) -> bool:
    """Check if a user is verified."""
    profile = get_user_profile(user_id)
    return profile and profile["verified"] == 1


def get_partner_id(user_id: int) -> Optional[int]:
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT partner_id FROM matches WHERE user_id = ?", (user_id,))
        row = cur.fetchone()
        return int(row["partner_id"]) if row else None
    finally:
        conn.close()


def clear_match(user_id: int) -> None:
    """Removes match for user and their partner (if any)."""
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT partner_id FROM matches WHERE user_id = ?", (user_id,))
        row = cur.fetchone()
        if not row:
            return
        partner_id = int(row["partner_id"])
        cur.execute("DELETE FROM matches WHERE user_id IN (?, ?)", (user_id, partner_id))
        conn.commit()
    finally:
        conn.close()


def find_unmatched_partner(excluding_user_id: int) -> Optional[int]:
    """
    Finds another registered user who is currently not matched.
    """
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT u.user_id
            FROM users u
            LEFT JOIN matches m ON m.user_id = u.user_id
            WHERE m.user_id IS NULL
              AND u.user_id != ?
            ORDER BY u.updated_at DESC
            LIMIT 1
            """,
            (excluding_user_id,),
        )
        row = cur.fetchone()
        return int(row["user_id"]) if row else None
    finally:
        conn.close()


def create_match(user_id: int, partner_id: int) -> bool:
    """
    Creates a match between user_id and partner_id.
    Returns False if either is already matched (race condition safety).
    """
    now = datetime.utcnow().isoformat()
    conn = db_connect()
    try:
        cur = conn.cursor()
        conn.execute("BEGIN IMMEDIATE;")  # lock for safe pairing

        # Ensure both are still unmatched
        cur.execute("SELECT 1 FROM matches WHERE user_id IN (?, ?)", (user_id, partner_id))
        if cur.fetchone():
            conn.rollback()
            return False

        # Insert two directional rows
        cur.execute(
            "INSERT INTO matches (user_id, partner_id, matched_at) VALUES (?, ?, ?)",
            (user_id, partner_id, now),
        )
        cur.execute(
            "INSERT INTO matches (user_id, partner_id, matched_at) VALUES (?, ?, ?)",
            (partner_id, user_id, now),
        )
        conn.commit()
        return True
    except sqlite3.Error:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---- Queue management ----

def is_in_queue(user_id: int) -> bool:
    """Check if user is already in the matching queue."""
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM queue WHERE user_id = ?", (user_id,))
        return cur.fetchone() is not None
    finally:
        conn.close()


def add_to_queue(user_id: int) -> bool:
    """Add user to the matching queue. Returns False if already in queue."""
    if is_in_queue(user_id):
        return False
    now = datetime.utcnow().isoformat()
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO queue (user_id, joined_at) VALUES (?, ?)",
            (user_id, now),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def remove_from_queue(user_id: int) -> None:
    """Remove user from the matching queue."""
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM queue WHERE user_id = ?", (user_id,))
        conn.commit()
    finally:
        conn.close()


def find_queue_partner(excluding_user_id: int) -> Optional[int]:
    """
    Find another user in the queue who matches criteria:
    - Same gender
    - Same location
    - Age within 3 years
    Returns the user_id of the oldest matching queued user, or None if no match found.
    """
    # First get the searching user's profile
    searcher_profile = get_user_profile(excluding_user_id)
    if not searcher_profile:
        return None
    
    searcher_age = searcher_profile["age"]
    searcher_gender = searcher_profile["gender"]
    searcher_location = searcher_profile["location"]
    
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT q.user_id 
            FROM queue q
            JOIN users u ON u.user_id = q.user_id
            WHERE q.user_id != ?
              AND u.gender = ?
              AND u.location = ?
              AND ABS(u.age - ?) <= 3
            ORDER BY q.joined_at ASC
            LIMIT 1
            """,
            (excluding_user_id, searcher_gender, searcher_location, searcher_age),
        )
        row = cur.fetchone()
        return int(row["user_id"]) if row else None
    finally:
        conn.close()


def get_all_queued_users() -> list:
    """Get all users currently in the queue."""
    conn = db_connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM queue ORDER BY joined_at ASC")
        return [int(row["user_id"]) for row in cur.fetchall()]
    finally:
        conn.close()


# ---- Conversation: /start -> age -> gender -> location -> verification ----

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user = update.effective_user
    if not user or not update.message:
        return ConversationHandler.END

    # Check if user already has a profile
    existing_profile = get_user_profile(user.id)
    
    if existing_profile:
        # User has existing profile
        if existing_profile["verified"] == 1:
            # Verified user - show profile and allow location update only
            keyboard = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("📍 Update Location", callback_data="update:location")],
                ]
            )
            
            await update.message.reply_text(
                "👋 Welcome back to *SGPlatonic*!\n\n"
                f"Your verified profile:\n"
                f"• *Age:* {existing_profile['age']} (locked)\n"
                f"• *Gender:* {existing_profile['gender']} (locked)\n"
                f"• *Location:* {existing_profile['location']}\n\n"
                "✅ You are verified and can use /getmatch to find a match.\n\n"
                "You can only update your location. Age and gender cannot be changed.",
                parse_mode="Markdown",
                reply_markup=keyboard,
            )
            return UPDATE_LOCATION
        
        elif existing_profile["verification_link"]:
            # User submitted verification but not yet verified
            await update.message.reply_text(
                "👋 Welcome back to *SGPlatonic*!\n\n"
                f"Your profile:\n"
                f"• *Age:* {existing_profile['age']}\n"
                f"• *Gender:* {existing_profile['gender']}\n"
                f"• *Location:* {existing_profile['location']}\n\n"
                "⏳ *Your verification is pending.*\n"
                "Please wait for a human admin to verify your document.\n"
                "You will be notified once verified.",
                parse_mode="Markdown",
            )
            return ConversationHandler.END
        
        else:
            # User has profile but not verified - show edit options and verification
            keyboard = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("✏️ Edit Profile", callback_data="editprofile:menu")],
                    [InlineKeyboardButton("✅ Verify my account", callback_data="wantverify:yes")],
                    [InlineKeyboardButton("⏭️ Continue without verifying", callback_data="wantverify:no")],
                ]
            )
            
            await update.message.reply_text(
                "👋 Welcome back to *SGPlatonic*!\n\n"
                f"Your profile:\n"
                f"• *Age:* {existing_profile['age']}\n"
                f"• *Gender:* {existing_profile['gender']}\n"
                f"• *Location:* {existing_profile['location']}\n"
                f"• *Status:* ⚠️ Unverified\n\n"
                "You can edit your profile or verify your account.\n\n"
                "• *Verified users* get a ✅ badge and others can trust their info\n"
                "• *Unverified users* can still match and chat, but messages show \"(age and gender unverified)\"\n\n"
                "You can use /getmatch anytime to find a match.",
                parse_mode="Markdown",
                reply_markup=keyboard,
            )
            return EDIT_PROFILE
    
    # New user - start fresh
    await update.message.reply_text(
        "👋 Welcome to *SGPlatonic*!\n\n"
        "This bot helps people make new platonic friends in Singapore.\n\n"
        "*Do not use this bot to find a romantic partner. This is a platonic friendship bot.*\n\n"
        "To get started, please answer a few questions.\n\n"
        "*Question 1/4:* What is your age? (Enter a number)",
        parse_mode="Markdown",
    )

    # reset any in-progress answers
    context.user_data.clear()
    return ASK_AGE


async def ask_age(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.effective_user:
        return ASK_AGE

    text = (update.message.text or "").strip()
    try:
        age = int(text)
    except ValueError:
        await update.message.reply_text("Please enter your age as an integer (e.g. 25).")
        return ASK_AGE

    # reasonable bounds (you can change/remove this)
    if age < 18 or age > 120:
        await update.message.reply_text("Please enter a valid age (between 18 and 120). You must be 18 or older to use this service.")
        return ASK_AGE

    context.user_data["age"] = age

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Male", callback_data="gender:Male"),
                InlineKeyboardButton("Female", callback_data="gender:Female"),
            ]
        ]
    )

    await update.message.reply_text(
        "*Question 2/4:* What is your gender?",
        parse_mode="Markdown",
        reply_markup=keyboard,
    )
    return ASK_GENDER


async def ask_gender(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not update.effective_user:
        return ASK_GENDER

    await query.answer()

    data = query.data or ""
    if not data.startswith("gender:"):
        await query.message.reply_text("Please pick *Male* or *Female* using the buttons.")
        return ASK_GENDER

    gender = data.split(":", 1)[1]
    if gender not in ("Male", "Female"):
        await query.message.reply_text("Please pick *Male* or *Female* using the buttons.")
        return ASK_GENDER

    context.user_data["gender"] = gender

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🧭 North", callback_data="location:North"),
                InlineKeyboardButton("🧭 South", callback_data="location:South"),
            ],
            [
                InlineKeyboardButton("🧭 East", callback_data="location:East"),
                InlineKeyboardButton("🧭 West", callback_data="location:West"),
            ],
        ]
    )

    await query.message.reply_text(
        "*Question 3/4:* Preferred region to meet up?",
        parse_mode="Markdown",
        reply_markup=keyboard,
    )
    return ASK_LOCATION


async def ask_location(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not update.effective_user:
        return ASK_LOCATION

    await query.answer()

    data = query.data or ""
    if not data.startswith("location:"):
        await query.message.reply_text("Please pick a location using the buttons.")
        return ASK_LOCATION

    location = data.split(":", 1)[1]
    if location not in ("North", "South", "East", "West"):
        await query.message.reply_text("Please pick a location using the buttons.")
        return ASK_LOCATION

    context.user_data["location"] = location

    # ensure all required variables exist
    age = context.user_data.get("age")
    gender = context.user_data.get("gender")
    if age is None or gender is None:
        await query.message.reply_text(
            "Something went wrong — I'm missing your age or gender. Please /start again."
        )
        return ConversationHandler.END

    user_id = update.effective_user.id
    # Save profile (not verified yet, no verification link yet)
    upsert_user(user_id=user_id, age=age, gender=gender, location=location, verified=0)

    # Ask if user wants to verify (optional)
    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("✅ Yes, verify my account", callback_data="wantverify:yes")],
            [InlineKeyboardButton("⏭️ Skip for now", callback_data="wantverify:no")],
        ]
    )

    await query.message.reply_text(
        "✅ *Profile saved!*\n\n"
        "Would you like to verify your age and gender?\n\n"
        "• *Verified users* get a ✅ badge and others can trust their info\n"
        "• *Unverified users* can still match and chat, but messages show \"(age and gender unverified)\"\n\n"
        "You can always verify later using /start.",
        parse_mode="Markdown",
        reply_markup=keyboard,
    )
    return ASK_VERIFY_CHOICE


async def handle_verify_choice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the choice of whether to verify or not."""
    query = update.callback_query
    if not query or not update.effective_user:
        return ASK_VERIFY_CHOICE

    await query.answer()

    data = query.data or ""
    if not data.startswith("wantverify:"):
        return ASK_VERIFY_CHOICE

    choice = data.split(":", 1)[1]

    if choice == "no":
        # User skipped verification - can still use app
        await query.message.reply_text(
            "✅ *You're all set!*\n\n"
            "You can now use /getmatch to find someone to chat with.\n\n"
            "Note: Your messages will show \"(age and gender unverified)\" to your match.\n"
            "You can verify anytime by using /start.",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    # User wants to verify - show PDPA consent
    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("✅ I Consent", callback_data="consent:yes")],
            [InlineKeyboardButton("❌ I Do Not Consent", callback_data="consent:no")],
        ]
    )

    await query.message.reply_text(
        "*Verification - Data Protection Notice*\n\n"
        "To verify your identity, we require a photo of your *Passport* or *Driver's License*.\n\n"
        "📋 *Before you proceed, please read:*\n\n"
        "• *What we access:* Your passport or driver's license photo\n"
        "• *Purpose:* To verify your age and gender only\n"
        "• *Processing time:* Your document will be viewed for approximately 1 minute after opening the link\n"
        "• *Data retention:* We will NOT retain, store, or keep any copy of your document\n\n"
        "By clicking 'I Consent', you agree to share your verification document for the purpose stated above.",
        parse_mode="Markdown",
        reply_markup=keyboard,
    )
    return ASK_CONSENT


async def handle_consent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle PDPA consent response."""
    query = update.callback_query
    if not query or not update.effective_user:
        return ASK_CONSENT

    await query.answer()

    data = query.data or ""
    if not data.startswith("consent:"):
        return ASK_CONSENT

    choice = data.split(":", 1)[1]

    if choice == "no":
        # User did not consent - can still use app unverified
        await query.message.reply_text(
            "👌 *No problem!*\n\n"
            "You can still use /getmatch to find someone to chat with.\n\n"
            "Note: Your messages will show \"(age and gender unverified)\" to your match.\n"
            "You can verify anytime by using /start.",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    # User consented - ask for verification link
    await query.message.reply_text(
        "✅ *Consent recorded. Thank you!*\n\n"
        "Please upload your document (Passport or Driver's License) to Google Drive, "
        "then send the sharing link here.\n\n"
        "📌 *Important:* Ensure `sgplatonic@gmail.com` can view your document!\n"
        "You may delete the document after your account is approved.\n\n"
        "⚠️ Your age and gender cannot be changed after verification.",
        parse_mode="Markdown",
    )
    return ASK_VERIFICATION


async def ask_verification(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the verification link submission."""
    if not update.message or not update.effective_user:
        return ASK_VERIFICATION

    text = (update.message.text or "").strip()
    
    # Basic URL validation
    if not text.startswith(("http://", "https://")):
        await update.message.reply_text(
            "Please send a valid URL starting with http:// or https://\n\n"
            "Upload your document to Google Drive, "
            "then send the link here."
        )
        return ASK_VERIFICATION

    user_id = update.effective_user.id
    
    # Update the user's verification link
    update_user_verification(user_id, text)

    await update.message.reply_text(
        "✅ Verification document received!\n\n"
        "⏳ Please wait while a human admin reviews your document.\n"
        "You will be notified once your account is verified.\n\n"
        "After verification, you can use /getmatch to find a match.",
        parse_mode="Markdown",
    )
    
    # Notify admin if configured
    if ADMIN_USER_ID:
        profile = get_user_profile(user_id)
        if profile:
            try:
                logger.info(f"Sending verification notification to admin {ADMIN_USER_ID} for user {user_id}")
                await context.bot.send_message(
                    chat_id=ADMIN_USER_ID,
                    text=f"🔔 New Verification Request\n\n"
                         f"User ID: {user_id}\n"
                         f"Age: {profile['age']}\n"
                         f"Gender: {profile['gender']}\n"
                         f"Location: {profile['location']}\n"
                         f"Document: {text}\n\n"
                         f"Use /verify {user_id} to approve\n"
                         f"Use /reject {user_id} to reject",
                )
                logger.info(f"Successfully sent verification notification to admin")
            except Exception as e:
                logger.error(f"Failed to notify admin: {e}")
    else:
        logger.warning("ADMIN_USER_ID not configured, skipping notification")

    return ConversationHandler.END


async def handle_location_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle location update for verified users."""
    query = update.callback_query
    if not query or not update.effective_user:
        return UPDATE_LOCATION

    await query.answer()

    data = query.data or ""
    
    if data == "update:location":
        # Show location selection
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🧭 North", callback_data="newlocation:North"),
                    InlineKeyboardButton("🧭 South", callback_data="newlocation:South"),
                ],
                [
                    InlineKeyboardButton("🧭 East", callback_data="newlocation:East"),
                    InlineKeyboardButton("🧭 West", callback_data="newlocation:West"),
                ],
            ]
        )
        await query.message.reply_text(
            "Select your new location:",
            reply_markup=keyboard,
        )
        return UPDATE_LOCATION
    
    elif data.startswith("newlocation:"):
        location = data.split(":", 1)[1]
        if location not in ("North", "South", "East", "West"):
            await query.message.reply_text("Please pick a location using the buttons.")
            return UPDATE_LOCATION

        user_id = update.effective_user.id
        update_user_location(user_id, location)
        
        profile = get_user_profile(user_id)
        await query.message.reply_text(
            f"✅ Location updated to *{location}*!\n\n"
            f"Your profile:\n"
            f"• *Age:* {profile['age']} (locked)\n"
            f"• *Gender:* {profile['gender']} (locked)\n"
            f"• *Location:* {profile['location']}\n\n"
            "Use /getmatch to find a match.",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    return UPDATE_LOCATION


async def handle_edit_profile(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle edit profile menu and choices for unverified users."""
    query = update.callback_query
    if not query or not update.effective_user:
        return EDIT_PROFILE

    await query.answer()

    data = query.data or ""
    user_id = update.effective_user.id
    
    # Check if user is verified (shouldn't be able to edit age/gender if verified)
    profile = get_user_profile(user_id)
    if not profile:
        await query.message.reply_text("Please complete your profile first with /start.")
        return ConversationHandler.END
    
    if data == "editprofile:menu":
        # Show edit options based on verification status
        if profile["verified"]:
            # Verified users can only edit location
            keyboard = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("📍 Change Location", callback_data="editprofile:location")],
                    [InlineKeyboardButton("🔙 Back", callback_data="editprofile:back")],
                ]
            )
            await query.message.reply_text(
                "✏️ *Edit Profile*\n\n"
                "As a verified user, you can only change your location.\n"
                "Age and gender are locked.",
                parse_mode="Markdown",
                reply_markup=keyboard,
            )
        else:
            # Unverified users can edit all fields
            keyboard = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🎂 Change Age", callback_data="editprofile:age")],
                    [InlineKeyboardButton("👤 Change Gender", callback_data="editprofile:gender")],
                    [InlineKeyboardButton("📍 Change Location", callback_data="editprofile:location")],
                    [InlineKeyboardButton("🔙 Back", callback_data="editprofile:back")],
                ]
            )
            await query.message.reply_text(
                "✏️ *Edit Profile*\n\n"
                "What would you like to change?",
                parse_mode="Markdown",
                reply_markup=keyboard,
            )
        return EDIT_PROFILE
    
    elif data == "editprofile:age":
        if profile["verified"]:
            await query.message.reply_text("❌ You cannot change your age as a verified user.")
            return EDIT_PROFILE
        
        await query.message.reply_text(
            f"Your current age is *{profile['age']}*.\n\n"
            "Please enter your new age:",
            parse_mode="Markdown",
        )
        return EDIT_AGE
    
    elif data == "editprofile:gender":
        if profile["verified"]:
            await query.message.reply_text("❌ You cannot change your gender as a verified user.")
            return EDIT_PROFILE
        
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Male", callback_data="editgender:Male"),
                    InlineKeyboardButton("Female", callback_data="editgender:Female"),
                ],
                [InlineKeyboardButton("🔙 Cancel", callback_data="editgender:cancel")],
            ]
        )
        await query.message.reply_text(
            f"Your current gender is *{profile['gender']}*.\n\n"
            "Select your new gender:",
            parse_mode="Markdown",
            reply_markup=keyboard,
        )
        return EDIT_GENDER
    
    elif data == "editprofile:location":
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🧭 North", callback_data="editlocation:North"),
                    InlineKeyboardButton("🧭 South", callback_data="editlocation:South"),
                ],
                [
                    InlineKeyboardButton("🧭 East", callback_data="editlocation:East"),
                    InlineKeyboardButton("🧭 West", callback_data="editlocation:West"),
                ],
                [InlineKeyboardButton("🔙 Cancel", callback_data="editlocation:cancel")],
            ]
        )
        await query.message.reply_text(
            f"Your current location is *{profile['location']}*.\n\n"
            "Select your new location:",
            parse_mode="Markdown",
            reply_markup=keyboard,
        )
        return EDIT_LOCATION
    
    elif data == "editprofile:back":
        # Go back to main menu based on verification status
        if profile["verified"]:
            keyboard = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("📍 Update Location", callback_data="update:location")],
                ]
            )
            await query.message.reply_text(
                f"Your verified profile:\n"
                f"• *Age:* {profile['age']} (locked)\n"
                f"• *Gender:* {profile['gender']} (locked)\n"
                f"• *Location:* {profile['location']}\n\n"
                "✅ You are verified and can use /getmatch to find a match.",
                parse_mode="Markdown",
                reply_markup=keyboard,
            )
            return UPDATE_LOCATION
        else:
            keyboard = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("✏️ Edit Profile", callback_data="editprofile:menu")],
                    [InlineKeyboardButton("✅ Verify my account", callback_data="wantverify:yes")],
                    [InlineKeyboardButton("⏭️ Continue without verifying", callback_data="wantverify:no")],
                ]
            )
            await query.message.reply_text(
                f"Your profile:\n"
                f"• *Age:* {profile['age']}\n"
                f"• *Gender:* {profile['gender']}\n"
                f"• *Location:* {profile['location']}\n"
                f"• *Status:* ⚠️ Unverified\n\n"
                "You can edit your profile or verify your account.\n\n"
                "Use /getmatch to find a match.",
                parse_mode="Markdown",
                reply_markup=keyboard,
            )
            return EDIT_PROFILE
    
    # Handle verify choice from edit profile state
    elif data == "wantverify:yes":
        # User wants to verify - show PDPA consent
        keyboard = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("✅ I Consent", callback_data="consent:yes")],
                [InlineKeyboardButton("❌ I Do Not Consent", callback_data="consent:no")],
            ]
        )

        await query.message.reply_text(
            "*Verification - Data Protection Notice*\n\n"
            "To verify your identity, we require a photo of your *Passport* or *Driver's License*.\n\n"
            "📋 *Before you proceed, please read:*\n\n"
            "• *What we access:* Your passport or driver's license photo\n"
            "• *Purpose:* To verify your age and gender only\n"
            "• *Processing time:* Your document will be viewed for approximately 1 minute after opening the link\n"
            "• *Data retention:* We will NOT retain, store, or keep any copy of your document\n\n"
            "By clicking 'I Consent', you agree to share your verification document for the purpose stated above.",
            parse_mode="Markdown",
            reply_markup=keyboard,
        )
        return ASK_CONSENT
    
    elif data == "wantverify:no":
        # User skipped verification
        await query.message.reply_text(
            "✅ *You're all set!*\n\n"
            "You can now use /getmatch to find someone to chat with.\n\n"
            "Note: Your messages will show \"(age and gender unverified)\" to your match.\n"
            "You can verify anytime by using /start.",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    return EDIT_PROFILE


async def handle_edit_age(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle age update for unverified users."""
    if not update.message or not update.effective_user:
        return EDIT_AGE

    user_id = update.effective_user.id
    
    # Check verification status
    if is_user_verified(user_id):
        await update.message.reply_text("❌ You cannot change your age as a verified user.")
        return ConversationHandler.END
    
    text = (update.message.text or "").strip()
    try:
        age = int(text)
    except ValueError:
        await update.message.reply_text("Please enter your age as an integer (e.g. 25).")
        return EDIT_AGE

    if age < 18 or age > 120:
        await update.message.reply_text("Please enter a valid age (between 18 and 120).")
        return EDIT_AGE

    update_user_age(user_id, age)
    
    profile = get_user_profile(user_id)
    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("✏️ Edit Profile", callback_data="editprofile:menu")],
            [InlineKeyboardButton("✅ Verify my account", callback_data="wantverify:yes")],
            [InlineKeyboardButton("⏭️ Continue without verifying", callback_data="wantverify:no")],
        ]
    )
    
    await update.message.reply_text(
        f"✅ Age updated to *{age}*!\n\n"
        f"Your profile:\n"
        f"• *Age:* {profile['age']}\n"
        f"• *Gender:* {profile['gender']}\n"
        f"• *Location:* {profile['location']}\n"
        f"• *Status:* ⚠️ Unverified\n\n"
        "Use /getmatch to find a match.",
        parse_mode="Markdown",
        reply_markup=keyboard,
    )
    return EDIT_PROFILE


async def handle_edit_gender(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle gender update for unverified users."""
    query = update.callback_query
    if not query or not update.effective_user:
        return EDIT_GENDER

    await query.answer()

    user_id = update.effective_user.id
    data = query.data or ""
    
    if data == "editgender:cancel":
        # Go back to edit menu
        profile = get_user_profile(user_id)
        keyboard = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("🎂 Change Age", callback_data="editprofile:age")],
                [InlineKeyboardButton("👤 Change Gender", callback_data="editprofile:gender")],
                [InlineKeyboardButton("📍 Change Location", callback_data="editprofile:location")],
                [InlineKeyboardButton("🔙 Back", callback_data="editprofile:back")],
            ]
        )
        await query.message.reply_text(
            "✏️ *Edit Profile*\n\n"
            "What would you like to change?",
            parse_mode="Markdown",
            reply_markup=keyboard,
        )
        return EDIT_PROFILE
    
    if not data.startswith("editgender:"):
        await query.message.reply_text("Please select a gender using the buttons.")
        return EDIT_GENDER

    gender = data.split(":", 1)[1]
    if gender not in ("Male", "Female"):
        await query.message.reply_text("Please select Male or Female using the buttons.")
        return EDIT_GENDER

    # Check verification status
    if is_user_verified(user_id):
        await query.message.reply_text("❌ You cannot change your gender as a verified user.")
        return ConversationHandler.END

    update_user_gender(user_id, gender)
    
    profile = get_user_profile(user_id)
    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("✏️ Edit Profile", callback_data="editprofile:menu")],
            [InlineKeyboardButton("✅ Verify my account", callback_data="wantverify:yes")],
            [InlineKeyboardButton("⏭️ Continue without verifying", callback_data="wantverify:no")],
        ]
    )
    
    await query.message.reply_text(
        f"✅ Gender updated to *{gender}*!\n\n"
        f"Your profile:\n"
        f"• *Age:* {profile['age']}\n"
        f"• *Gender:* {profile['gender']}\n"
        f"• *Location:* {profile['location']}\n"
        f"• *Status:* ⚠️ Unverified\n\n"
        "Use /getmatch to find a match.",
        parse_mode="Markdown",
        reply_markup=keyboard,
    )
    return EDIT_PROFILE


async def handle_edit_location(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle location update for unverified users."""
    query = update.callback_query
    if not query or not update.effective_user:
        return EDIT_LOCATION

    await query.answer()

    user_id = update.effective_user.id
    data = query.data or ""
    
    if data == "editlocation:cancel":
        # Go back to edit menu
        profile = get_user_profile(user_id)
        if profile["verified"]:
            keyboard = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("📍 Change Location", callback_data="editprofile:location")],
                    [InlineKeyboardButton("🔙 Back", callback_data="editprofile:back")],
                ]
            )
            await query.message.reply_text(
                "✏️ *Edit Profile*\n\n"
                "As a verified user, you can only change your location.",
                parse_mode="Markdown",
                reply_markup=keyboard,
            )
        else:
            keyboard = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🎂 Change Age", callback_data="editprofile:age")],
                    [InlineKeyboardButton("👤 Change Gender", callback_data="editprofile:gender")],
                    [InlineKeyboardButton("📍 Change Location", callback_data="editprofile:location")],
                    [InlineKeyboardButton("🔙 Back", callback_data="editprofile:back")],
                ]
            )
            await query.message.reply_text(
                "✏️ *Edit Profile*\n\n"
                "What would you like to change?",
                parse_mode="Markdown",
                reply_markup=keyboard,
            )
        return EDIT_PROFILE
    
    if not data.startswith("editlocation:"):
        await query.message.reply_text("Please select a location using the buttons.")
        return EDIT_LOCATION

    location = data.split(":", 1)[1]
    if location not in ("North", "South", "East", "West"):
        await query.message.reply_text("Please select a location using the buttons.")
        return EDIT_LOCATION

    update_user_location(user_id, location)
    
    profile = get_user_profile(user_id)
    
    if profile["verified"]:
        await query.message.reply_text(
            f"✅ Location updated to *{location}*!\n\n"
            f"Your profile:\n"
            f"• *Age:* {profile['age']} (locked)\n"
            f"• *Gender:* {profile['gender']} (locked)\n"
            f"• *Location:* {profile['location']}\n\n"
            "Use /getmatch to find a match.",
            parse_mode="Markdown",
        )
        return ConversationHandler.END
    else:
        keyboard = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("✏️ Edit Profile", callback_data="editprofile:menu")],
                [InlineKeyboardButton("✅ Verify my account", callback_data="wantverify:yes")],
                [InlineKeyboardButton("⏭️ Continue without verifying", callback_data="wantverify:no")],
            ]
        )
        
        await query.message.reply_text(
            f"✅ Location updated to *{location}*!\n\n"
            f"Your profile:\n"
            f"• *Age:* {profile['age']}\n"
            f"• *Gender:* {profile['gender']}\n"
            f"• *Location:* {profile['location']}\n"
            f"• *Status:* ⚠️ Unverified\n\n"
            "Use /getmatch to find a match.",
            parse_mode="Markdown",
            reply_markup=keyboard,
        )
        return EDIT_PROFILE


async def cancelprofilechange(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Stop updating your profile."""
    if update.message:
        await update.message.reply_text("Okay, cancelled. Send /start to begin again.")
    context.user_data.clear()
    return ConversationHandler.END


# ---- Admin commands ----

async def verify_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin command to verify a user."""
    if not update.message or not update.effective_user:
        return
    
    if update.effective_user.id != ADMIN_USER_ID:
        await update.message.reply_text("⛔ You are not authorized to use this command.")
        return
    
    if not context.args:
        await update.message.reply_text("Usage: /verify <user_id>")
        return
    
    try:
        target_user_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Invalid user ID. Usage: /verify <user_id>")
        return
    
    if verify_user(target_user_id):
        await update.message.reply_text(f"✅ User `{target_user_id}` has been verified!", parse_mode="Markdown")
        
        # Notify the user
        try:
            await context.bot.send_message(
                chat_id=target_user_id,
                text="🎉 *Your account has been verified!*\n\n"
                     "You can now use /getmatch to find a match.\n"
                     "Welcome to SGPlatonic!",
                parse_mode="Markdown",
            )
        except Exception as e:
            logger.error(f"Failed to notify verified user {target_user_id}: {e}")
    else:
        await update.message.reply_text(f"❌ User `{target_user_id}` not found.", parse_mode="Markdown")


async def reject_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin command to reject a user's verification."""
    if not update.message or not update.effective_user:
        return
    
    if update.effective_user.id != ADMIN_USER_ID:
        await update.message.reply_text("⛔ You are not authorized to use this command.")
        return
    
    if not context.args:
        await update.message.reply_text("Usage: /reject <user_id>")
        return
    
    try:
        target_user_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Invalid user ID. Usage: /reject <user_id>")
        return
    
    if reject_user(target_user_id):
        await update.message.reply_text(f"❌ User `{target_user_id}` has been rejected and removed.", parse_mode="Markdown")
        
        # Notify the user
        try:
            await context.bot.send_message(
                chat_id=target_user_id,
                text="❌ *Your verification was rejected.*\n\n"
                     "Your submitted document was not accepted.\n"
                     "Please use /start to register again with a valid passport or driver's license.",
                parse_mode="Markdown",
            )
        except Exception as e:
            logger.error(f"Failed to notify rejected user {target_user_id}: {e}")
    else:
        await update.message.reply_text(f"❌ User `{target_user_id}` not found.", parse_mode="Markdown")


async def pending_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin command to list pending verifications."""
    if not update.message or not update.effective_user:
        return
    
    if update.effective_user.id != ADMIN_USER_ID:
        await update.message.reply_text("⛔ You are not authorized to use this command.")
        return
    
    pending = get_pending_verifications()
    
    if not pending:
        await update.message.reply_text("✅ No pending verifications.")
        return
    
    text = f"📋 *Pending Verifications ({len(pending)}):*\n\n"
    for user in pending:
        text += (
            f"👤 User ID: `{user['user_id']}`\n"
            f"   Age: {user['age']}, Gender: {user['gender']}\n"
            f"   Location: {user['location']}\n"
            f"   Doc: {user['verification_link']}\n"
            f"   `/verify {user['user_id']}` or `/reject {user['user_id']}`\n\n"
        )
    
    await update.message.reply_text(text, parse_mode="Markdown")


# ---- Matching ----

async def getmatch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return

    user_id = update.effective_user.id

    profile = get_user_profile(user_id)
    if not profile:
        await update.message.reply_text("Please complete your profile first with /start.")
        return

    partner_id = get_partner_id(user_id)
    if partner_id:
        await update.message.reply_text(
            "You already have a match! Send a message anytime and I'll relay it."
        )
        return

    # Check if user is already in queue
    if is_in_queue(user_id):
        await update.message.reply_text(
            "⏳ You're already in the queue!\n\n"
            "Finding you a match, please stay on the chat as this may take a while depending on other users. "
            "Use /cancelqueue to remove yourself from the queue or /start to change your location."
        )
        return

    # Look for another user in the queue to match with
    candidate_id = find_queue_partner(excluding_user_id=user_id)
    
    if candidate_id:
        # Found someone in queue - try to match
        ok = create_match(user_id, candidate_id)
        if not ok:
            # Race condition - add to queue instead
            add_to_queue(user_id)
            await update.message.reply_text(
                "⏳ Finding you a match, this may take some time depending on other users."
            )
            return
        
        # Successfully matched - remove partner from queue and notify both
        remove_from_queue(candidate_id)
        
        # Get partner's profile to show details
        partner_profile = get_user_profile(candidate_id)
        user_profile = get_user_profile(user_id)
        
        if partner_profile:
            verified_status = "" if partner_profile["verified"] else " (age and gender unverified)"
            await update.message.reply_text(
                f"🎉 Match found with a {partner_profile['age']} year old {partner_profile['gender']}{verified_status} "
                f"in {partner_profile['location']}! Send your first message now or end match with /endmatch!"
            )
        else:
            await update.message.reply_text("🎉 You're matched! Send a message and I'll deliver it to your match.")
        
        # Notify the partner with the user's profile
        if user_profile:
            verified_status = "" if user_profile["verified"] else " (age and gender unverified)"
            await context.bot.send_message(
                chat_id=candidate_id,
                text=f"🎉 Match found with a {user_profile['age']} year old {user_profile['gender']}{verified_status} "
                     f"in {user_profile['location']}! Send your first message now or end match with /endmatch!",
            )
        else:
            await context.bot.send_message(
                chat_id=candidate_id,
                text="🎉 You're matched! Send a message here and I'll deliver it to your match.",
            )
    else:
        # No one in queue - add user to queue
        add_to_queue(user_id)
        await update.message.reply_text(
            "⏳ Finding you a match, this may take some time depending on other users."
        )


async def endmatch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Optional utility command: break current match."""
    if not update.message or not update.effective_user:
        return
    user_id = update.effective_user.id
    partner_id = get_partner_id(user_id)
    if not partner_id:
        await update.message.reply_text("You don't have an active match.")
        return

    clear_match(user_id)
    await update.message.reply_text("Match ended. You can /getmatch again anytime.")
    await context.bot.send_message(chat_id=partner_id, text="Your match ended the chat. You can /getmatch again.")


async def cancelqueue(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Remove user from the matching queue."""
    if not update.message or not update.effective_user:
        return
    user_id = update.effective_user.id
    
    if not is_in_queue(user_id):
        await update.message.reply_text("You're not in the queue.")
        return
    
    remove_from_queue(user_id)
    await update.message.reply_text("✅ You've been removed from the queue. Use /getmatch to search again.")


# ---- Relay messages between matched users ----

async def relay_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return

    user_id = update.effective_user.id

    # Must have completed profile
    profile = get_user_profile(user_id)
    if not profile:
        await update.message.reply_text("Please complete your profile first with /start.")
        return

    partner_id = get_partner_id(user_id)
    if not partner_id:
        await update.message.reply_text("You're not matched yet. Use /getmatch.")
        return

    text = update.message.text or ""
    if not text.strip():
        return

    # Deliver to partner (show warning if sender is unverified)
    if profile["verified"]:
        await context.bot.send_message(chat_id=partner_id, text=f"Use /endmatch to end the chat! \n\n 💬 From your match:\n{text}")
    else:
        await context.bot.send_message(chat_id=partner_id, text=f"Use /endmatch to end the chat! \n\n 💬 From your match (age and gender unverified):\n{text}")
    
    # Confirm to sender that message was delivered
    await update.message.reply_text("✅ Message sent to your match!")


def is_compatible_match(profile1: sqlite3.Row, profile2: sqlite3.Row) -> bool:
    """
    Check if two users are compatible for matching:
    - Same gender
    - Same location
    - Age within 3 years
    """
    if profile1["gender"] != profile2["gender"]:
        return False
    if profile1["location"] != profile2["location"]:
        return False
    if abs(profile1["age"] - profile2["age"]) > 3:
        return False
    return True


async def process_queue_on_startup(app: Application) -> None:
    """
    Process the queue on startup to match any users who were waiting.
    This ensures persistence across bot restarts.
    Matches users based on: same gender, same location, age within 3 years.
    """
    queued_users = get_all_queued_users()
    logger.info(f"Processing queue on startup: {len(queued_users)} users in queue")
    
    # Get all profiles for queued users
    user_profiles = {}
    for user_id in queued_users:
        profile = get_user_profile(user_id)
        if profile:
            user_profiles[user_id] = profile
    
    # Try to match users in pairs based on compatibility
    matched = set()
    for i, user_id in enumerate(queued_users):
        if user_id in matched:
            continue
        if user_id not in user_profiles:
            continue
        
        user_profile = user_profiles[user_id]
        
        # Find the next compatible unmatched user in queue
        for partner_id in queued_users[i + 1:]:
            if partner_id in matched:
                continue
            if partner_id not in user_profiles:
                continue
            
            partner_profile = user_profiles[partner_id]
            
            # Check compatibility: same gender, same location, age within 3 years
            if not is_compatible_match(user_profile, partner_profile):
                continue
            
            # Try to create the match
            ok = create_match(user_id, partner_id)
            if ok:
                # Remove both from queue
                remove_from_queue(user_id)
                remove_from_queue(partner_id)
                matched.add(user_id)
                matched.add(partner_id)
                
                # Include verification status in notifications
                partner_verified = "" if partner_profile["verified"] else " (age and gender unverified)"
                user_verified = "" if user_profile["verified"] else " (age and gender unverified)"
                
                try:
                    await app.bot.send_message(
                        chat_id=user_id,
                        text=f"🎉 Match found with a {partner_profile['age']} year old {partner_profile['gender']}{partner_verified} "
                             f"in {partner_profile['location']}! Send your first message now or end match with /endmatch!",
                    )
                except Exception as e:
                    logger.error(f"Failed to notify user {user_id}: {e}")
                
                try:
                    await app.bot.send_message(
                        chat_id=partner_id,
                        text=f"🎉 Match found with a {user_profile['age']} year old {user_profile['gender']}{user_verified} "
                             f"in {user_profile['location']}! Send your first message now!",
                    )
                except Exception as e:
                    logger.error(f"Failed to notify partner {partner_id}: {e}")
                
                logger.info(f"Matched users {user_id} and {partner_id} from queue on startup")
                break
    
    remaining = len(get_all_queued_users())
    logger.info(f"Queue processing complete. {len(matched)} users matched, {remaining} still waiting.")


def main() -> None:
    db_init()

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN env var")

    app = Application.builder().token(token).build()

    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            ASK_AGE: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_age)],
            ASK_GENDER: [CallbackQueryHandler(ask_gender, pattern=r"^gender:(Male|Female)$")],
            ASK_LOCATION: [CallbackQueryHandler(ask_location, pattern=r"^location:(North|South|East|West)$")],
            ASK_VERIFY_CHOICE: [CallbackQueryHandler(handle_verify_choice, pattern=r"^wantverify:(yes|no)$")],
            ASK_CONSENT: [CallbackQueryHandler(handle_consent, pattern=r"^consent:(yes|no)$")],
            ASK_VERIFICATION: [MessageHandler(filters.TEXT & ~filters.COMMAND, ask_verification)],
            UPDATE_LOCATION: [CallbackQueryHandler(handle_location_update, pattern=r"^(update:location|newlocation:(North|South|East|West))$")],
            EDIT_PROFILE: [CallbackQueryHandler(handle_edit_profile, pattern=r"^(editprofile:(menu|age|gender|location|back)|wantverify:(yes|no))$")],
            EDIT_AGE: [MessageHandler(filters.TEXT & ~filters.COMMAND, handle_edit_age)],
            EDIT_GENDER: [CallbackQueryHandler(handle_edit_gender, pattern=r"^editgender:(Male|Female|cancel)$")],
            EDIT_LOCATION: [CallbackQueryHandler(handle_edit_location, pattern=r"^editlocation:(North|South|East|West|cancel)$")],
        },
        fallbacks=[CommandHandler("cancel", cancelprofilechange)],
        name="sgplatonic_onboarding",
        persistent=False,  # we persist to DB ourselves
    )

    # Admin commands should be registered BEFORE the ConversationHandler
    # so they work regardless of conversation state
    app.add_handler(CommandHandler("verify", verify_command))
    app.add_handler(CommandHandler("reject", reject_command))
    app.add_handler(CommandHandler("pending", pending_command))
    
    app.add_handler(conv)
    app.add_handler(CommandHandler("getmatch", getmatch))
    app.add_handler(CommandHandler("endmatch", endmatch))
    app.add_handler(CommandHandler("cancelqueue", cancelqueue))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, relay_message))

    # Process queue on startup to match any pending users (persistence)
    app.post_init = process_queue_on_startup

    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
