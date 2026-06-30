from __future__ import annotations

import base64
import hashlib
import hmac
import json
import mimetypes
import os
import queue
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = Path(os.getenv("APP_DATA_DIR", BASE_DIR / "data"))
DB_PATH = Path(os.getenv("APP_DB_PATH", DATA_DIR / "app.sqlite3"))

COOKIE_NAME = "omnicore_connect_session"
COOKIE_SECURE_MODE = os.getenv("APP_COOKIE_SECURE", "auto").strip().lower()
SESSION_TTL_SECONDS = int(os.getenv("APP_SESSION_TTL_SECONDS", str(60 * 60 * 24 * 14)))
PASSWORD_ITERATIONS = 600_000
MAX_AVATAR_BYTES = 5 * 1024 * 1024
MAX_JSON_BYTES = MAX_AVATAR_BYTES + 512_000
MAX_MESSAGE_CHARS = 2_000
MAX_BIO_CHARS = 280
MAX_STATUS_CHARS = 80
MAX_DISPLAY_NAME_CHARS = 40
MAX_EMAIL_CHARS = 254

USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{3,24}$")
CHANNEL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,29}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
AVATAR_RE = re.compile(r"^data:image/(png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=]+$")
TRUTHY = {"1", "true", "yes", "on"}
FALSY = {"0", "false", "no", "off"}

subscribers: dict[int, set[queue.Queue[dict]]] = {}
subscribers_lock = threading.Lock()
dm_subscribers: dict[int, set[queue.Queue[dict]]] = {}
dm_subscribers_lock = threading.Lock()
rate_limit: dict[str, list[float]] = {}
rate_limit_lock = threading.Lock()


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(message)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso() -> str:
    return utc_now().replace(microsecond=0).isoformat()


def parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value)


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def unb64(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)
    return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, iteration_text, salt_text, digest_text = stored.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        iterations = int(iteration_text)
        salt = unb64(salt_text)
        expected = unb64(digest_text)
    except (ValueError, TypeError):
        return False

    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def db_session():
    conn = get_db()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_column(db: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in columns:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with db_session() as db:
        db.executescript(
            """
            PRAGMA journal_mode = WAL;

            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                display_name TEXT NOT NULL DEFAULT '',
                email TEXT,
                bio TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT '',
                avatar_data TEXT NOT NULL DEFAULT '',
                theme TEXT NOT NULL DEFAULT 'system',
                onboarding_completed INTEGER NOT NULL DEFAULT 0,
                profile_public INTEGER NOT NULL DEFAULT 1,
                allow_friend_requests INTEGER NOT NULL DEFAULT 1,
                notifications_enabled INTEGER NOT NULL DEFAULT 1,
                compact_mode INTEGER NOT NULL DEFAULT 0,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                token_hash TEXT NOT NULL UNIQUE,
                csrf_token TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS servers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                slug TEXT NOT NULL,
                invite_code TEXT NOT NULL UNIQUE,
                avatar_data TEXT NOT NULL DEFAULT '',
                owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS server_members (
                server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                role TEXT NOT NULL DEFAULT 'member',
                joined_at TEXT NOT NULL,
                PRIMARY KEY (server_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                position INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE (server_id, name COLLATE NOCASE)
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                deleted_at TEXT,
                deleted_by INTEGER REFERENCES users(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS friend_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                requester_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                addressee_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                responded_at TEXT,
                CHECK (requester_id != addressee_id)
            );

            CREATE TABLE IF NOT EXISTS friendships (
                user_low_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                user_high_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_low_id, user_high_id),
                CHECK (user_low_id < user_high_id)
            );

            CREATE TABLE IF NOT EXISTS user_blocks (
                blocker_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                blocked_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL,
                PRIMARY KEY (blocker_id, blocked_id),
                CHECK (blocker_id != blocked_id)
            );

            CREATE TABLE IF NOT EXISTS dm_conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_low_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                user_high_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL,
                last_message_at TEXT,
                UNIQUE (user_low_id, user_high_id),
                CHECK (user_low_id < user_high_id)
            );

            CREATE TABLE IF NOT EXISTS dm_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL REFERENCES dm_conversations(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                deleted_at TEXT,
                deleted_by INTEGER REFERENCES users(id) ON DELETE SET NULL
            );

            CREATE INDEX IF NOT EXISTS idx_sessions_token_hash ON sessions(token_hash);
            CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at);
            CREATE INDEX IF NOT EXISTS idx_server_members_user ON server_members(user_id);
            CREATE INDEX IF NOT EXISTS idx_channels_server ON channels(server_id, position);
            CREATE INDEX IF NOT EXISTS idx_messages_channel_id ON messages(channel_id, id);
            CREATE INDEX IF NOT EXISTS idx_dm_conversations_low ON dm_conversations(user_low_id);
            CREATE INDEX IF NOT EXISTS idx_dm_conversations_high ON dm_conversations(user_high_id);
            CREATE INDEX IF NOT EXISTS idx_dm_messages_conversation ON dm_messages(conversation_id, id);
            CREATE INDEX IF NOT EXISTS idx_friend_requests_addressee ON friend_requests(addressee_id, status);
            CREATE INDEX IF NOT EXISTS idx_friend_requests_requester ON friend_requests(requester_id, status);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_friend_requests_pending_pair
                ON friend_requests(requester_id, addressee_id)
                WHERE status = 'pending';
            """
        )
        ensure_column(db, "users", "display_name", "TEXT NOT NULL DEFAULT ''")
        ensure_column(db, "users", "email", "TEXT")
        ensure_column(db, "users", "bio", "TEXT NOT NULL DEFAULT ''")
        ensure_column(db, "users", "status", "TEXT NOT NULL DEFAULT ''")
        ensure_column(db, "users", "avatar_data", "TEXT NOT NULL DEFAULT ''")
        ensure_column(db, "users", "theme", "TEXT NOT NULL DEFAULT 'system'")
        ensure_column(db, "users", "onboarding_completed", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(db, "users", "profile_public", "INTEGER NOT NULL DEFAULT 1")
        ensure_column(db, "users", "allow_friend_requests", "INTEGER NOT NULL DEFAULT 1")
        ensure_column(db, "users", "notifications_enabled", "INTEGER NOT NULL DEFAULT 1")
        ensure_column(db, "users", "compact_mode", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(db, "users", "updated_at", "TEXT NOT NULL DEFAULT ''")
        ensure_column(db, "servers", "avatar_data", "TEXT NOT NULL DEFAULT ''")
        ensure_column(db, "messages", "deleted_at", "TEXT")
        ensure_column(db, "messages", "deleted_by", "INTEGER REFERENCES users(id) ON DELETE SET NULL")
        ensure_column(db, "dm_conversations", "last_message_at", "TEXT")
        ensure_column(db, "dm_messages", "deleted_at", "TEXT")
        ensure_column(db, "dm_messages", "deleted_by", "INTEGER REFERENCES users(id) ON DELETE SET NULL")
        db.execute("UPDATE users SET display_name = username WHERE display_name = ''")
        db.execute("UPDATE users SET updated_at = created_at WHERE updated_at = ''")
        db.execute("DELETE FROM sessions WHERE expires_at <= ?", (utc_iso(),))


def normalize_username(username: str) -> str:
    username = username.strip()
    if not USERNAME_RE.match(username):
        raise HttpError(400, "Use 3-24 letters, numbers, underscores, or hyphens for the username.")
    return username


def normalize_display_name(display_name: str) -> str:
    display_name = " ".join(str(display_name).strip().split())
    if not display_name:
        raise HttpError(400, "Display name is required.")
    if len(display_name) > MAX_DISPLAY_NAME_CHARS:
        raise HttpError(400, f"Display names cannot exceed {MAX_DISPLAY_NAME_CHARS} characters.")
    return display_name


def normalize_optional_email(email: str | None) -> str | None:
    email = str(email or "").strip().lower()
    if not email:
        return None
    if len(email) > MAX_EMAIL_CHARS or not EMAIL_RE.match(email):
        raise HttpError(400, "Use a valid email address.")
    return email


def normalize_limited_text(value: str, limit: int, label: str) -> str:
    value = str(value or "").strip()
    if len(value) > limit:
        raise HttpError(400, f"{label} cannot exceed {limit} characters.")
    return value


def normalize_bool(value, default: bool = False) -> int:
    if value is None:
        return 1 if default else 0
    return 1 if bool(value) else 0


def normalize_theme(value: str) -> str:
    value = str(value or "system").strip().lower()
    if value not in {"system", "midnight", "aurora", "ember"}:
        raise HttpError(400, "Unsupported theme.")
    return value


def should_secure_cookie(headers) -> bool:
    if COOKIE_SECURE_MODE in TRUTHY:
        return True
    if COOKIE_SECURE_MODE in FALSY:
        return False

    forwarded_proto = str(headers.get("X-Forwarded-Proto", "")).split(",", 1)[0].strip().lower()
    if forwarded_proto == "https":
        return True

    forwarded = str(headers.get("Forwarded", "")).lower()
    if "proto=https" in forwarded:
        return True

    cf_visitor = str(headers.get("CF-Visitor", "")).lower()
    if '"scheme":"https"' in cf_visitor or "'scheme':'https'" in cf_visitor:
        return True

    return False


def normalize_avatar(value: str | None) -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    if len(value.encode("utf-8")) > MAX_AVATAR_BYTES:
        raise HttpError(400, "Profile pictures need to be under 5 MB.")
    if not AVATAR_RE.match(value):
        raise HttpError(400, "Profile picture must be a PNG, JPEG, WebP, or GIF data URL.")
    return value


def normalize_server_name(name: str) -> str:
    name = " ".join(name.strip().split())
    if not (2 <= len(name) <= 50):
        raise HttpError(400, "Server names need 2-50 characters.")
    return name


def normalize_channel_name(name: str) -> str:
    name = name.strip().lower().replace(" ", "-")
    name = re.sub(r"-+", "-", name)
    if not CHANNEL_RE.match(name):
        raise HttpError(400, "Channel names need 1-30 lowercase letters, numbers, or hyphens.")
    return name


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "server"


def row_get(row: sqlite3.Row, key: str, default=None):
    return row[key] if key in row.keys() else default


def user_initial(profile: dict) -> str:
    source = profile.get("displayName") or profile.get("username") or "?"
    return source.strip()[:1].upper() or "?"


def row_to_user(row: sqlite3.Row) -> dict:
    display_name = row_get(row, "display_name") or row["username"]
    return {
        "id": row["id"],
        "username": row["username"],
        "displayName": display_name,
        "email": row_get(row, "email"),
        "bio": row_get(row, "bio", ""),
        "status": row_get(row, "status", ""),
        "avatarData": row_get(row, "avatar_data", ""),
        "theme": row_get(row, "theme", "system"),
        "onboardingCompleted": bool(row_get(row, "onboarding_completed", 0)),
        "profilePublic": bool(row_get(row, "profile_public", 1)),
        "allowFriendRequests": bool(row_get(row, "allow_friend_requests", 1)),
        "notificationsEnabled": bool(row_get(row, "notifications_enabled", 1)),
        "compactMode": bool(row_get(row, "compact_mode", 0)),
        "createdAt": row_get(row, "created_at"),
    }


def row_to_public_user(row: sqlite3.Row, relationship: str | None = None) -> dict:
    profile = {
        "id": row["id"],
        "username": row["username"],
        "displayName": row_get(row, "display_name") or row["username"],
        "bio": row_get(row, "bio", ""),
        "status": row_get(row, "status", ""),
        "avatarData": row_get(row, "avatar_data", ""),
        "profilePublic": bool(row_get(row, "profile_public", 1)),
        "allowFriendRequests": bool(row_get(row, "allow_friend_requests", 1)),
        "createdAt": row_get(row, "created_at"),
    }
    if relationship is not None:
        profile["relationship"] = relationship
    if not profile["profilePublic"] and relationship != "friend":
        profile["bio"] = ""
        profile["status"] = ""
    return profile


def row_to_channel(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "serverId": row["server_id"], "name": row["name"]}


def row_to_server(row: sqlite3.Row, channels: list[dict] | None = None) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "slug": row["slug"],
        "inviteCode": row["invite_code"],
        "avatarData": row_get(row, "avatar_data", ""),
        "ownerId": row["owner_id"],
        "role": row["role"] if "role" in row.keys() else None,
        "channels": channels or [],
    }


def row_to_message(row: sqlite3.Row) -> dict:
    is_deleted = bool(row_get(row, "deleted_at"))
    return {
        "id": row["id"],
        "channelId": row["channel_id"],
        "content": "" if is_deleted else row["content"],
        "createdAt": row["created_at"],
        "deletedAt": row_get(row, "deleted_at"),
        "isDeleted": is_deleted,
        "user": {
            "id": row["user_id"],
            "username": row["username"],
            "displayName": row_get(row, "display_name") or row["username"],
            "avatarData": row_get(row, "avatar_data", ""),
        },
    }


def row_to_dm_message(row: sqlite3.Row) -> dict:
    is_deleted = bool(row_get(row, "deleted_at"))
    return {
        "id": row["id"],
        "conversationId": row["conversation_id"],
        "content": "" if is_deleted else row["content"],
        "createdAt": row["created_at"],
        "deletedAt": row_get(row, "deleted_at"),
        "isDeleted": is_deleted,
        "user": {
            "id": row["user_id"],
            "username": row["username"],
            "displayName": row_get(row, "display_name") or row["username"],
            "avatarData": row_get(row, "avatar_data", ""),
        },
    }


def create_user(db: sqlite3.Connection, username: str, password: str) -> sqlite3.Row:
    username = normalize_username(username)
    if len(password) < 8:
        raise HttpError(400, "Passwords need at least 8 characters.")
    now = utc_iso()
    try:
        cursor = db.execute(
            """
            INSERT INTO users (
                username, display_name, password_hash, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (username, username, hash_password(password), now, now),
        )
    except sqlite3.IntegrityError as exc:
        raise HttpError(409, "That username is already taken.") from exc
    return db.execute("SELECT * FROM users WHERE id = ?", (cursor.lastrowid,)).fetchone()


def create_session(db: sqlite3.Connection, user_id: int) -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(24)
    expires_at = (utc_now() + timedelta(seconds=SESSION_TTL_SECONDS)).replace(microsecond=0).isoformat()
    db.execute(
        """
        INSERT INTO sessions (user_id, token_hash, csrf_token, expires_at, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (user_id, hash_token(token), csrf_token, expires_at, utc_iso()),
    )
    return token, csrf_token


def create_server(db: sqlite3.Connection, owner_id: int, name: str) -> dict:
    name = normalize_server_name(name)
    base_slug = slugify(name)
    invite_code = secrets.token_urlsafe(8)
    now = utc_iso()
    cursor = db.execute(
        """
        INSERT INTO servers (name, slug, invite_code, owner_id, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (name, base_slug, invite_code, owner_id, now),
    )
    server_id = cursor.lastrowid
    db.execute(
        "INSERT INTO server_members (server_id, user_id, role, joined_at) VALUES (?, ?, 'owner', ?)",
        (server_id, owner_id, now),
    )
    channel = create_channel(db, owner_id, server_id, "general")
    server_row = db.execute(
        """
        SELECT s.*, sm.role
        FROM servers s
        JOIN server_members sm ON sm.server_id = s.id
        WHERE s.id = ? AND sm.user_id = ?
        """,
        (server_id, owner_id),
    ).fetchone()
    return row_to_server(server_row, [channel])


def create_channel(db: sqlite3.Connection, user_id: int, server_id: int, name: str) -> dict:
    name = normalize_channel_name(name)
    require_server_member(db, user_id, server_id)
    next_position = db.execute(
        "SELECT COALESCE(MAX(position), -1) + 1 AS next_position FROM channels WHERE server_id = ?",
        (server_id,),
    ).fetchone()["next_position"]
    try:
        cursor = db.execute(
            """
            INSERT INTO channels (server_id, name, position, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (server_id, name, next_position, utc_iso()),
        )
    except sqlite3.IntegrityError as exc:
        raise HttpError(409, "That channel already exists.") from exc
    row = db.execute("SELECT * FROM channels WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return row_to_channel(row)


def require_server_member(db: sqlite3.Connection, user_id: int, server_id: int) -> sqlite3.Row:
    row = db.execute(
        "SELECT * FROM server_members WHERE server_id = ? AND user_id = ?",
        (server_id, user_id),
    ).fetchone()
    if row is None:
        raise HttpError(403, "You are not a member of that server.")
    return row


def require_server_owner(db: sqlite3.Connection, user_id: int, server_id: int) -> sqlite3.Row:
    row = db.execute(
        """
        SELECT s.*, sm.role
        FROM servers s
        JOIN server_members sm ON sm.server_id = s.id
        WHERE s.id = ? AND sm.user_id = ?
        """,
        (server_id, user_id),
    ).fetchone()
    if row is None:
        raise HttpError(404, "Server not found.")
    if row["owner_id"] != user_id or row["role"] != "owner":
        raise HttpError(403, "Only the server owner can do that.")
    return row


def require_channel_member(db: sqlite3.Connection, user_id: int, channel_id: int) -> sqlite3.Row:
    row = db.execute(
        """
        SELECT c.*, s.name AS server_name
        FROM channels c
        JOIN servers s ON s.id = c.server_id
        JOIN server_members sm ON sm.server_id = s.id
        WHERE c.id = ? AND sm.user_id = ?
        """,
        (channel_id, user_id),
    ).fetchone()
    if row is None:
        raise HttpError(404, "Channel not found.")
    return row


def get_servers_for_user(db: sqlite3.Connection, user_id: int) -> list[dict]:
    server_rows = db.execute(
        """
        SELECT s.*, sm.role
        FROM servers s
        JOIN server_members sm ON sm.server_id = s.id
        WHERE sm.user_id = ?
        ORDER BY sm.joined_at ASC, s.id ASC
        """,
        (user_id,),
    ).fetchall()
    servers = []
    for server_row in server_rows:
        channel_rows = db.execute(
            "SELECT * FROM channels WHERE server_id = ? ORDER BY position ASC, id ASC",
            (server_row["id"],),
        ).fetchall()
        servers.append(row_to_server(server_row, [row_to_channel(row) for row in channel_rows]))
    return servers


def relationship_between(db: sqlite3.Connection, viewer_id: int, target_id: int) -> str:
    if viewer_id == target_id:
        return "self"
    blocked = db.execute(
        """
        SELECT blocker_id
        FROM user_blocks
        WHERE (blocker_id = ? AND blocked_id = ?) OR (blocker_id = ? AND blocked_id = ?)
        """,
        (viewer_id, target_id, target_id, viewer_id),
    ).fetchone()
    if blocked is not None:
        return "blocked_by_you" if blocked["blocker_id"] == viewer_id else "blocked_you"

    low, high = sorted((viewer_id, target_id))
    friendship = db.execute(
        "SELECT 1 FROM friendships WHERE user_low_id = ? AND user_high_id = ?",
        (low, high),
    ).fetchone()
    if friendship is not None:
        return "friend"

    pending = db.execute(
        """
        SELECT requester_id
        FROM friend_requests
        WHERE status = 'pending'
          AND ((requester_id = ? AND addressee_id = ?) OR (requester_id = ? AND addressee_id = ?))
        ORDER BY id DESC
        LIMIT 1
        """,
        (viewer_id, target_id, target_id, viewer_id),
    ).fetchone()
    if pending is None:
        return "none"
    return "outgoing_request" if pending["requester_id"] == viewer_id else "incoming_request"


def friendship_pair(user_id: int, friend_id: int) -> tuple[int, int]:
    if user_id == friend_id:
        raise HttpError(400, "Choose another user.")
    return tuple(sorted((user_id, friend_id)))


def require_dm_friendship(db: sqlite3.Connection, user_id: int, target_id: int) -> tuple[int, int]:
    low, high = friendship_pair(user_id, target_id)
    target = db.execute("SELECT id FROM users WHERE id = ?", (target_id,)).fetchone()
    if target is None:
        raise HttpError(404, "User not found.")
    if relationship_between(db, user_id, target_id) != "friend":
        raise HttpError(403, "Direct messages are only available with friends.")
    return low, high


def require_dm_member(db: sqlite3.Connection, user_id: int, conversation_id: int) -> sqlite3.Row:
    row = db.execute(
        """
        SELECT *
        FROM dm_conversations
        WHERE id = ? AND (user_low_id = ? OR user_high_id = ?)
        """,
        (conversation_id, user_id, user_id),
    ).fetchone()
    if row is None:
        raise HttpError(404, "Conversation not found.")
    return row


def other_dm_user_id(conversation: sqlite3.Row, user_id: int) -> int:
    return conversation["user_high_id"] if conversation["user_low_id"] == user_id else conversation["user_low_id"]


def get_dm_conversation(db: sqlite3.Connection, conversation_id: int, user_id: int) -> dict:
    row = db.execute(
        """
        SELECT
            dc.*,
            u.id AS other_id,
            u.username AS other_username,
            u.display_name AS other_display_name,
            u.status AS other_status,
            u.bio AS other_bio,
            u.avatar_data AS other_avatar_data
        FROM dm_conversations dc
        JOIN users u ON u.id = CASE WHEN dc.user_low_id = ? THEN dc.user_high_id ELSE dc.user_low_id END
        WHERE dc.id = ? AND (dc.user_low_id = ? OR dc.user_high_id = ?)
        """,
        (user_id, conversation_id, user_id, user_id),
    ).fetchone()
    if row is None:
        raise HttpError(404, "Conversation not found.")
    return row_to_dm_conversation(row)


def row_to_dm_conversation(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "createdAt": row["created_at"],
        "lastMessageAt": row_get(row, "last_message_at") or row["created_at"],
        "user": {
            "id": row["other_id"],
            "username": row["other_username"],
            "displayName": row_get(row, "other_display_name") or row["other_username"],
            "status": row_get(row, "other_status", ""),
            "bio": row_get(row, "other_bio", ""),
            "avatarData": row_get(row, "other_avatar_data", ""),
        },
    }


def profile_for_user(db: sqlite3.Connection, viewer_id: int, target_id: int) -> dict:
    row = db.execute("SELECT * FROM users WHERE id = ?", (target_id,)).fetchone()
    if row is None:
        raise HttpError(404, "User not found.")
    relation = relationship_between(db, viewer_id, target_id)
    return row_to_public_user(row, relation)


def row_to_friend_request(row: sqlite3.Row, viewer_id: int) -> dict:
    other_prefix = "requester" if row["requester_id"] != viewer_id else "addressee"
    return {
        "id": row["id"],
        "status": row["status"],
        "direction": "incoming" if row["addressee_id"] == viewer_id else "outgoing",
        "createdAt": row["created_at"],
        "user": {
            "id": row[f"{other_prefix}_id"],
            "username": row[f"{other_prefix}_username"],
            "displayName": row[f"{other_prefix}_display_name"] or row[f"{other_prefix}_username"],
            "status": row[f"{other_prefix}_status"] or "",
            "avatarData": row[f"{other_prefix}_avatar_data"] or "",
        },
    }


def compact_user(row: sqlite3.Row, prefix: str = "") -> dict:
    return {
        "id": row[f"{prefix}id"],
        "username": row[f"{prefix}username"],
        "displayName": row[f"{prefix}display_name"] or row[f"{prefix}username"],
        "status": row[f"{prefix}status"] or "",
        "bio": row[f"{prefix}bio"] or "",
        "avatarData": row[f"{prefix}avatar_data"] or "",
    }


def publish_message(message: dict) -> None:
    publish_channel_event(message["channelId"], "message", message, message["id"])


def publish_dm_message(message: dict) -> None:
    publish_dm_event(message["conversationId"], "message", message, message["id"])


def publish_channel_event(channel_id: int, event: str, payload: dict, event_id: int | None = None) -> None:
    with subscribers_lock:
        queues = list(subscribers.get(channel_id, set()))
    for item_queue in queues:
        try:
            item_queue.put_nowait({"event": event, "payload": payload, "id": event_id})
        except queue.Full:
            pass


def publish_dm_event(conversation_id: int, event: str, payload: dict, event_id: int | None = None) -> None:
    with dm_subscribers_lock:
        queues = list(dm_subscribers.get(conversation_id, set()))
    for item_queue in queues:
        try:
            item_queue.put_nowait({"event": event, "payload": payload, "id": event_id})
        except queue.Full:
            pass


def subscribe(channel_id: int) -> queue.Queue[dict]:
    item_queue: queue.Queue[dict] = queue.Queue(maxsize=100)
    with subscribers_lock:
        subscribers.setdefault(channel_id, set()).add(item_queue)
    return item_queue


def unsubscribe(channel_id: int, item_queue: queue.Queue[dict]) -> None:
    with subscribers_lock:
        channel_subscribers = subscribers.get(channel_id)
        if not channel_subscribers:
            return
        channel_subscribers.discard(item_queue)
        if not channel_subscribers:
            subscribers.pop(channel_id, None)


def subscribe_dm(conversation_id: int) -> queue.Queue[dict]:
    item_queue: queue.Queue[dict] = queue.Queue(maxsize=100)
    with dm_subscribers_lock:
        dm_subscribers.setdefault(conversation_id, set()).add(item_queue)
    return item_queue


def unsubscribe_dm(conversation_id: int, item_queue: queue.Queue[dict]) -> None:
    with dm_subscribers_lock:
        conversation_subscribers = dm_subscribers.get(conversation_id)
        if not conversation_subscribers:
            return
        conversation_subscribers.discard(item_queue)
        if not conversation_subscribers:
            dm_subscribers.pop(conversation_id, None)


def check_rate_limit(key: str, limit: int, window_seconds: int) -> None:
    now = time.monotonic()
    cutoff = now - window_seconds
    with rate_limit_lock:
        attempts = [stamp for stamp in rate_limit.get(key, []) if stamp > cutoff]
        if len(attempts) >= limit:
            raise HttpError(429, "Too many attempts. Wait a minute and try again.")
        attempts.append(now)
        rate_limit[key] = attempts


class AppHandler(BaseHTTPRequestHandler):
    server_version = "OmniCoreConnect/0.1"

    def do_GET(self) -> None:
        self.handle_request("GET")

    def do_POST(self) -> None:
        self.handle_request("POST")

    def handle_request(self, method: str) -> None:
        try:
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/"):
                self.route_api(method, parsed.path, parse_qs(parsed.query))
            elif method == "GET":
                self.serve_static(parsed.path)
            else:
                raise HttpError(405, "Method not allowed.")
        except HttpError as exc:
            self.send_json(exc.status, {"error": exc.message})
        except BrokenPipeError:
            pass
        except Exception as exc:  # pragma: no cover - keeps the dev server alive.
            self.log_error("Unhandled error: %s", exc)
            self.send_json(500, {"error": "Something went wrong."})

    def route_api(self, method: str, path: str, query: dict[str, list[str]]) -> None:
        if method == "GET" and path == "/api/session":
            self.api_session()
            return
        if method == "POST" and path == "/api/signup":
            self.api_signup()
            return
        if method == "POST" and path == "/api/login":
            self.api_login()
            return
        if method == "POST" and path == "/api/logout":
            self.api_logout()
            return
        if method == "GET" and path == "/api/me":
            self.api_me()
            return
        if method == "POST" and path == "/api/me/profile":
            self.api_update_profile()
            return
        if method == "POST" and path == "/api/me/account":
            self.api_update_account()
            return
        if method == "POST" and path == "/api/me/password":
            self.api_change_password()
            return
        if method == "POST" and path == "/api/me/preferences":
            self.api_update_preferences()
            return
        if method == "POST" and path == "/api/me/onboarding":
            self.api_finish_onboarding()
            return
        if method == "POST" and path == "/api/me/delete":
            self.api_delete_account()
            return
        if method == "GET" and path == "/api/friends":
            self.api_friends()
            return
        if method == "GET" and path == "/api/users/search":
            self.api_search_users(query)
            return
        if method == "GET" and path == "/api/servers":
            self.api_list_servers()
            return
        if method == "POST" and path == "/api/servers":
            self.api_create_server()
            return
        if method == "POST" and path == "/api/servers/join":
            self.api_join_server()
            return
        if method == "GET" and path == "/api/dms":
            self.api_list_dms()
            return
        if method == "POST" and path == "/api/dms/start":
            self.api_start_dm()
            return

        channel_match = re.fullmatch(r"/api/channels/(\d+)/(messages|events)", path)
        if channel_match:
            channel_id = int(channel_match.group(1))
            action = channel_match.group(2)
            if method == "GET" and action == "messages":
                self.api_channel_messages(channel_id, query)
                return
            if method == "POST" and action == "messages":
                self.api_post_message(channel_id)
                return
            if method == "GET" and action == "events":
                self.api_channel_events(channel_id)
                return

        dm_match = re.fullmatch(r"/api/dms/(\d+)/(messages|events)", path)
        if dm_match:
            conversation_id = int(dm_match.group(1))
            action = dm_match.group(2)
            if method == "GET" and action == "messages":
                self.api_dm_messages(conversation_id, query)
                return
            if method == "POST" and action == "messages":
                self.api_post_dm_message(conversation_id)
                return
            if method == "GET" and action == "events":
                self.api_dm_events(conversation_id)
                return

        server_channel_match = re.fullmatch(r"/api/servers/(\d+)/channels", path)
        if server_channel_match and method == "POST":
            self.api_create_channel(int(server_channel_match.group(1)))
            return

        server_avatar_match = re.fullmatch(r"/api/servers/(\d+)/avatar", path)
        if server_avatar_match and method == "POST":
            self.api_update_server_avatar(int(server_avatar_match.group(1)))
            return

        server_leave_match = re.fullmatch(r"/api/servers/(\d+)/leave", path)
        if server_leave_match and method == "POST":
            self.api_leave_server(int(server_leave_match.group(1)))
            return

        user_profile_match = re.fullmatch(r"/api/users/(\d+)/profile", path)
        if user_profile_match and method == "GET":
            self.api_public_profile(int(user_profile_match.group(1)))
            return

        friend_request_match = re.fullmatch(r"/api/friends/requests/(\d+)/(accept|decline|cancel)", path)
        if friend_request_match and method == "POST":
            self.api_friend_request_action(int(friend_request_match.group(1)), friend_request_match.group(2))
            return

        friend_action_match = re.fullmatch(r"/api/friends/(\d+)/(request|remove|block|unblock)", path)
        if friend_action_match and method == "POST":
            self.api_friend_action(int(friend_action_match.group(1)), friend_action_match.group(2))
            return

        message_delete_match = re.fullmatch(r"/api/messages/(\d+)/delete", path)
        if message_delete_match and method == "POST":
            self.api_delete_message(int(message_delete_match.group(1)))
            return

        dm_message_delete_match = re.fullmatch(r"/api/dm-messages/(\d+)/delete", path)
        if dm_message_delete_match and method == "POST":
            self.api_delete_dm_message(int(dm_message_delete_match.group(1)))
            return

        raise HttpError(404, "Not found.")

    def api_session(self) -> None:
        current = self.current_user()
        if current is None:
            self.send_json(200, {"user": None})
            return
        self.send_json(200, {"user": row_to_user(current), "csrfToken": current["csrf_token"]})

    def api_signup(self) -> None:
        check_rate_limit(f"signup:{self.client_address[0]}", 8, 60)
        body = self.read_json()
        with db_session() as db:
            user = create_user(db, str(body.get("username", "")), str(body.get("password", "")))
            token, csrf_token = create_session(db, user["id"])
        self.send_json(
            201,
            {"user": row_to_user(user), "csrfToken": csrf_token},
            headers={"Set-Cookie": self.session_cookie(token)},
        )

    def api_login(self) -> None:
        check_rate_limit(f"login:{self.client_address[0]}", 10, 60)
        body = self.read_json()
        username = str(body.get("username", "")).strip()
        password = str(body.get("password", ""))
        with db_session() as db:
            user = db.execute("SELECT * FROM users WHERE username = ? COLLATE NOCASE", (username,)).fetchone()
            if user is None or not verify_password(password, user["password_hash"]):
                raise HttpError(401, "Invalid username or password.")
            db.execute("DELETE FROM sessions WHERE expires_at <= ?", (utc_iso(),))
            token, csrf_token = create_session(db, user["id"])
        self.send_json(
            200,
            {"user": row_to_user(user), "csrfToken": csrf_token},
            headers={"Set-Cookie": self.session_cookie(token)},
        )

    def api_logout(self) -> None:
        token = self.session_token()
        if token:
            with db_session() as db:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
        self.send_json(200, {"ok": True}, headers={"Set-Cookie": self.expired_session_cookie()})

    def api_me(self) -> None:
        user = self.require_user()
        self.send_json(200, {"user": row_to_user(user)})

    def api_update_profile(self) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        username = normalize_username(str(body.get("username", user["username"])))
        display_name = normalize_display_name(str(body.get("displayName", user["display_name"] or username)))
        bio = normalize_limited_text(str(body.get("bio", "")), MAX_BIO_CHARS, "Bio")
        status = normalize_limited_text(str(body.get("status", "")), MAX_STATUS_CHARS, "Status")
        avatar_data = normalize_avatar(body.get("avatarData"))
        now = utc_iso()
        with db_session() as db:
            try:
                db.execute(
                    """
                    UPDATE users
                    SET username = ?, display_name = ?, bio = ?, status = ?, avatar_data = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (username, display_name, bio, status, avatar_data, now, user["id"]),
                )
            except sqlite3.IntegrityError as exc:
                raise HttpError(409, "That username is already taken.") from exc
            updated = db.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        self.send_json(200, {"user": row_to_user(updated)})

    def api_update_account(self) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        username = normalize_username(str(body.get("username", user["username"])))
        email = normalize_optional_email(body.get("email"))
        now = utc_iso()
        with db_session() as db:
            try:
                db.execute(
                    "UPDATE users SET username = ?, email = ?, updated_at = ? WHERE id = ?",
                    (username, email, now, user["id"]),
                )
            except sqlite3.IntegrityError as exc:
                raise HttpError(409, "That username is already taken.") from exc
            updated = db.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        self.send_json(200, {"user": row_to_user(updated), "message": "Account updated."})

    def api_change_password(self) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        current_password = str(body.get("currentPassword", ""))
        new_password = str(body.get("newPassword", ""))
        if not verify_password(current_password, user["password_hash"]):
            raise HttpError(401, "Current password is incorrect.")
        if len(new_password) < 8:
            raise HttpError(400, "New password needs at least 8 characters.")
        with db_session() as db:
            db.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (hash_password(new_password), utc_iso(), user["id"]),
            )
        self.send_json(200, {"ok": True, "message": "Password changed."})

    def api_update_preferences(self) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        theme = normalize_theme(str(body.get("theme", user["theme"])))
        profile_public = normalize_bool(body.get("profilePublic"), True)
        allow_friend_requests = normalize_bool(body.get("allowFriendRequests"), True)
        notifications_enabled = normalize_bool(body.get("notificationsEnabled"), True)
        compact_mode = normalize_bool(body.get("compactMode"), False)
        with db_session() as db:
            db.execute(
                """
                UPDATE users
                SET theme = ?, profile_public = ?, allow_friend_requests = ?,
                    notifications_enabled = ?, compact_mode = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    theme,
                    profile_public,
                    allow_friend_requests,
                    notifications_enabled,
                    compact_mode,
                    utc_iso(),
                    user["id"],
                ),
            )
            updated = db.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        self.send_json(200, {"user": row_to_user(updated), "message": "Preferences saved."})

    def api_finish_onboarding(self) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        username = normalize_username(str(body.get("username", user["username"])))
        display_name = normalize_display_name(str(body.get("displayName", user["display_name"] or username)))
        bio = normalize_limited_text(str(body.get("bio", "")), MAX_BIO_CHARS, "Bio")
        status = normalize_limited_text(str(body.get("status", "")), MAX_STATUS_CHARS, "Status")
        avatar_data = normalize_avatar(body.get("avatarData"))
        theme = normalize_theme(str(body.get("theme", user["theme"])))
        with db_session() as db:
            try:
                db.execute(
                    """
                    UPDATE users
                    SET username = ?, display_name = ?, bio = ?, status = ?, avatar_data = ?,
                        theme = ?, onboarding_completed = 1, updated_at = ?
                    WHERE id = ?
                    """,
                    (username, display_name, bio, status, avatar_data, theme, utc_iso(), user["id"]),
                )
            except sqlite3.IntegrityError as exc:
                raise HttpError(409, "That username is already taken.") from exc
            updated = db.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        self.send_json(200, {"user": row_to_user(updated), "message": "Profile setup complete."})

    def api_delete_account(self) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        if str(body.get("confirm", "")).strip() != "DELETE":
            raise HttpError(400, "Type DELETE to confirm account deletion.")
        if not verify_password(str(body.get("password", "")), user["password_hash"]):
            raise HttpError(401, "Password is incorrect.")
        with db_session() as db:
            db.execute("DELETE FROM users WHERE id = ?", (user["id"],))
        self.send_json(200, {"ok": True}, headers={"Set-Cookie": self.expired_session_cookie()})

    def api_search_users(self, query: dict[str, list[str]]) -> None:
        user = self.require_user()
        search = (query.get("q", [""])[0] or "").strip()
        if len(search) < 2:
            self.send_json(200, {"users": []})
            return
        like = f"%{search}%"
        with db_session() as db:
            rows = db.execute(
                """
                SELECT *
                FROM users u
                WHERE u.id != ?
                  AND (u.username LIKE ? COLLATE NOCASE OR u.display_name LIKE ? COLLATE NOCASE)
                  AND NOT EXISTS (
                    SELECT 1 FROM user_blocks b
                    WHERE (b.blocker_id = ? AND b.blocked_id = u.id)
                       OR (b.blocker_id = u.id AND b.blocked_id = ?)
                  )
                ORDER BY u.display_name COLLATE NOCASE, u.username COLLATE NOCASE
                LIMIT 12
                """,
                (user["id"], like, like, user["id"], user["id"]),
            ).fetchall()
            users = [row_to_public_user(row, relationship_between(db, user["id"], row["id"])) for row in rows]
        self.send_json(200, {"users": users})

    def api_public_profile(self, target_id: int) -> None:
        user = self.require_user()
        with db_session() as db:
            profile = profile_for_user(db, user["id"], target_id)
        self.send_json(200, {"profile": profile})

    def api_friends(self) -> None:
        user = self.require_user()
        with db_session() as db:
            friend_rows = db.execute(
                """
                SELECT u.*
                FROM friendships f
                JOIN users u ON u.id = CASE WHEN f.user_low_id = ? THEN f.user_high_id ELSE f.user_low_id END
                WHERE f.user_low_id = ? OR f.user_high_id = ?
                ORDER BY u.display_name COLLATE NOCASE, u.username COLLATE NOCASE
                """,
                (user["id"], user["id"], user["id"]),
            ).fetchall()
            request_rows = db.execute(
                """
                SELECT
                    fr.*,
                    rq.id AS requester_id,
                    rq.username AS requester_username,
                    rq.display_name AS requester_display_name,
                    rq.status AS requester_status,
                    rq.avatar_data AS requester_avatar_data,
                    ad.id AS addressee_id,
                    ad.username AS addressee_username,
                    ad.display_name AS addressee_display_name,
                    ad.status AS addressee_status,
                    ad.avatar_data AS addressee_avatar_data
                FROM friend_requests fr
                JOIN users rq ON rq.id = fr.requester_id
                JOIN users ad ON ad.id = fr.addressee_id
                WHERE fr.status = 'pending'
                  AND (fr.requester_id = ? OR fr.addressee_id = ?)
                ORDER BY fr.created_at DESC
                """,
                (user["id"], user["id"]),
            ).fetchall()
            blocked_rows = db.execute(
                """
                SELECT u.*
                FROM user_blocks b
                JOIN users u ON u.id = b.blocked_id
                WHERE b.blocker_id = ?
                ORDER BY u.display_name COLLATE NOCASE, u.username COLLATE NOCASE
                """,
                (user["id"],),
            ).fetchall()
        requests = [row_to_friend_request(row, user["id"]) for row in request_rows]
        self.send_json(
            200,
            {
                "friends": [row_to_public_user(row, "friend") for row in friend_rows],
                "incoming": [item for item in requests if item["direction"] == "incoming"],
                "outgoing": [item for item in requests if item["direction"] == "outgoing"],
                "blocked": [row_to_public_user(row, "blocked_by_you") for row in blocked_rows],
            },
        )

    def api_friend_action(self, target_id: int, action: str) -> None:
        user = self.require_user()
        self.require_csrf(user)
        if target_id == user["id"]:
            raise HttpError(400, "Choose another user.")
        with db_session() as db:
            target = db.execute("SELECT * FROM users WHERE id = ?", (target_id,)).fetchone()
            if target is None:
                raise HttpError(404, "User not found.")
            low, high = friendship_pair(user["id"], target_id)
            if action == "request":
                if not target["allow_friend_requests"]:
                    raise HttpError(403, "This user is not accepting friend requests.")
                if relationship_between(db, user["id"], target_id) == "friend":
                    raise HttpError(409, "You are already friends.")
                if relationship_between(db, user["id"], target_id) in {"blocked_by_you", "blocked_you"}:
                    raise HttpError(403, "Friend request unavailable.")
                incoming = db.execute(
                    """
                    SELECT id FROM friend_requests
                    WHERE requester_id = ? AND addressee_id = ? AND status = 'pending'
                    """,
                    (target_id, user["id"]),
                ).fetchone()
                if incoming is not None:
                    self.accept_friend_request(db, user["id"], incoming["id"])
                    db.commit()
                    self.send_json(200, {"message": "Friend request accepted."})
                    return
                try:
                    db.execute(
                        """
                        INSERT INTO friend_requests (requester_id, addressee_id, status, created_at)
                        VALUES (?, ?, 'pending', ?)
                        """,
                        (user["id"], target_id, utc_iso()),
                    )
                except sqlite3.IntegrityError as exc:
                    raise HttpError(409, "Friend request already sent.") from exc
                db.commit()
                self.send_json(201, {"message": "Friend request sent."})
                return
            if action == "remove":
                db.execute("DELETE FROM friendships WHERE user_low_id = ? AND user_high_id = ?", (low, high))
                db.execute(
                    """
                    UPDATE friend_requests
                    SET status = 'canceled', responded_at = ?
                    WHERE status = 'pending'
                      AND ((requester_id = ? AND addressee_id = ?) OR (requester_id = ? AND addressee_id = ?))
                    """,
                    (utc_iso(), user["id"], target_id, target_id, user["id"]),
                )
                db.commit()
                self.send_json(200, {"message": "Friend removed."})
                return
            if action == "block":
                db.execute(
                    "INSERT OR IGNORE INTO user_blocks (blocker_id, blocked_id, created_at) VALUES (?, ?, ?)",
                    (user["id"], target_id, utc_iso()),
                )
                db.execute("DELETE FROM friendships WHERE user_low_id = ? AND user_high_id = ?", (low, high))
                db.execute(
                    """
                    UPDATE friend_requests
                    SET status = 'canceled', responded_at = ?
                    WHERE status = 'pending'
                      AND ((requester_id = ? AND addressee_id = ?) OR (requester_id = ? AND addressee_id = ?))
                    """,
                    (utc_iso(), user["id"], target_id, target_id, user["id"]),
                )
                db.commit()
                self.send_json(200, {"message": "User blocked."})
                return
            if action == "unblock":
                db.execute("DELETE FROM user_blocks WHERE blocker_id = ? AND blocked_id = ?", (user["id"], target_id))
                db.commit()
                self.send_json(200, {"message": "User unblocked."})
                return
        raise HttpError(404, "Not found.")

    def accept_friend_request(self, db: sqlite3.Connection, user_id: int, request_id: int) -> None:
        request = db.execute(
            "SELECT * FROM friend_requests WHERE id = ? AND status = 'pending'",
            (request_id,),
        ).fetchone()
        if request is None:
            raise HttpError(404, "Friend request not found.")
        if request["addressee_id"] != user_id:
            raise HttpError(403, "Only the recipient can accept this request.")
        if relationship_between(db, user_id, request["requester_id"]) in {"blocked_by_you", "blocked_you"}:
            raise HttpError(403, "Friend request unavailable.")
        low, high = friendship_pair(request["requester_id"], request["addressee_id"])
        db.execute(
            "INSERT OR IGNORE INTO friendships (user_low_id, user_high_id, created_at) VALUES (?, ?, ?)",
            (low, high, utc_iso()),
        )
        db.execute(
            "UPDATE friend_requests SET status = 'accepted', responded_at = ? WHERE id = ?",
            (utc_iso(), request_id),
        )

    def api_friend_request_action(self, request_id: int, action: str) -> None:
        user = self.require_user()
        self.require_csrf(user)
        with db_session() as db:
            request = db.execute(
                "SELECT * FROM friend_requests WHERE id = ? AND status = 'pending'",
                (request_id,),
            ).fetchone()
            if request is None:
                raise HttpError(404, "Friend request not found.")
            if action == "accept":
                self.accept_friend_request(db, user["id"], request_id)
                db.commit()
                self.send_json(200, {"message": "Friend request accepted."})
                return
            if action == "decline":
                if request["addressee_id"] != user["id"]:
                    raise HttpError(403, "Only the recipient can decline this request.")
                db.execute(
                    "UPDATE friend_requests SET status = 'declined', responded_at = ? WHERE id = ?",
                    (utc_iso(), request_id),
                )
                db.commit()
                self.send_json(200, {"message": "Friend request declined."})
                return
            if action == "cancel":
                if request["requester_id"] != user["id"]:
                    raise HttpError(403, "Only the sender can cancel this request.")
                db.execute(
                    "UPDATE friend_requests SET status = 'canceled', responded_at = ? WHERE id = ?",
                    (utc_iso(), request_id),
                )
                db.commit()
                self.send_json(200, {"message": "Friend request canceled."})
                return
        raise HttpError(404, "Not found.")

    def api_list_servers(self) -> None:
        user = self.require_user()
        with db_session() as db:
            servers = get_servers_for_user(db, user["id"])
        self.send_json(200, {"servers": servers})

    def api_create_server(self) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        with db_session() as db:
            server = create_server(db, user["id"], str(body.get("name", "")))
        self.send_json(201, {"server": server})

    def api_join_server(self) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        invite_code = str(body.get("inviteCode", "")).strip()
        if not invite_code:
            raise HttpError(400, "Invite code is required.")
        with db_session() as db:
            server = db.execute("SELECT * FROM servers WHERE invite_code = ?", (invite_code,)).fetchone()
            if server is None:
                raise HttpError(404, "Invite code not found.")
            db.execute(
                """
                INSERT OR IGNORE INTO server_members (server_id, user_id, role, joined_at)
                VALUES (?, ?, 'member', ?)
                """,
                (server["id"], user["id"], utc_iso()),
            )
            server_with_channels = next(
                item for item in get_servers_for_user(db, user["id"]) if item["id"] == server["id"]
            )
        self.send_json(200, {"server": server_with_channels})

    def api_update_server_avatar(self, server_id: int) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        avatar_data = normalize_avatar(body.get("avatarData"))
        with db_session() as db:
            require_server_owner(db, user["id"], server_id)
            db.execute("UPDATE servers SET avatar_data = ? WHERE id = ?", (avatar_data, server_id))
            server = next(item for item in get_servers_for_user(db, user["id"]) if item["id"] == server_id)
        self.send_json(200, {"server": server, "message": "Server image updated."})

    def api_leave_server(self, server_id: int) -> None:
        user = self.require_user()
        self.require_csrf(user)
        message = "Left server."
        deleted = False
        with db_session() as db:
            membership = require_server_member(db, user["id"], server_id)
            server = db.execute("SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone()
            if server is None:
                raise HttpError(404, "Server not found.")
            if membership["role"] == "owner" or server["owner_id"] == user["id"]:
                replacement = db.execute(
                    """
                    SELECT user_id
                    FROM server_members
                    WHERE server_id = ? AND user_id != ?
                    ORDER BY joined_at ASC, user_id ASC
                    LIMIT 1
                    """,
                    (server_id, user["id"]),
                ).fetchone()
                if replacement is None:
                    db.execute("DELETE FROM servers WHERE id = ?", (server_id,))
                    message = "Server deleted."
                    deleted = True
                else:
                    db.execute("UPDATE servers SET owner_id = ? WHERE id = ?", (replacement["user_id"], server_id))
                    db.execute(
                        "UPDATE server_members SET role = 'owner' WHERE server_id = ? AND user_id = ?",
                        (server_id, replacement["user_id"]),
                    )
                    db.execute("DELETE FROM server_members WHERE server_id = ? AND user_id = ?", (server_id, user["id"]))
            else:
                db.execute("DELETE FROM server_members WHERE server_id = ? AND user_id = ?", (server_id, user["id"]))
        self.send_json(200, {"message": message, "deleted": deleted})

    def api_create_channel(self, server_id: int) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        with db_session() as db:
            channel = create_channel(db, user["id"], server_id, str(body.get("name", "")))
        self.send_json(201, {"channel": channel})

    def api_channel_messages(self, channel_id: int, query: dict[str, list[str]]) -> None:
        user = self.require_user()
        before = query.get("before", [None])[0]
        limit_text = query.get("limit", ["50"])[0]
        try:
            limit = min(max(int(limit_text), 1), 100)
        except ValueError as exc:
            raise HttpError(400, "Invalid limit.") from exc
        with db_session() as db:
            require_channel_member(db, user["id"], channel_id)
            params: list[int] = [channel_id]
            where = "WHERE m.channel_id = ?"
            if before:
                try:
                    before_id = int(before)
                except ValueError as exc:
                    raise HttpError(400, "Invalid before cursor.") from exc
                where += " AND m.id < ?"
                params.append(before_id)
            rows = db.execute(
                f"""
                SELECT m.*, u.username, u.display_name, u.avatar_data
                FROM messages m
                JOIN users u ON u.id = m.user_id
                {where}
                ORDER BY m.id DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
        messages = [row_to_message(row) for row in reversed(rows)]
        self.send_json(200, {"messages": messages})

    def api_post_message(self, channel_id: int) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        content = str(body.get("content", "")).strip()
        if not content:
            raise HttpError(400, "Message cannot be empty.")
        if len(content) > MAX_MESSAGE_CHARS:
            raise HttpError(400, f"Messages cannot exceed {MAX_MESSAGE_CHARS} characters.")

        with db_session() as db:
            require_channel_member(db, user["id"], channel_id)
            cursor = db.execute(
                """
                INSERT INTO messages (channel_id, user_id, content, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (channel_id, user["id"], content, utc_iso()),
            )
            row = db.execute(
                """
                SELECT m.*, u.username, u.display_name, u.avatar_data
                FROM messages m
                JOIN users u ON u.id = m.user_id
                WHERE m.id = ?
                """,
                (cursor.lastrowid,),
            ).fetchone()
        message = row_to_message(row)
        publish_message(message)
        self.send_json(201, {"message": message})

    def api_delete_message(self, message_id: int) -> None:
        user = self.require_user()
        self.require_csrf(user)
        with db_session() as db:
            row = db.execute(
                """
                SELECT m.*, c.server_id, u.username, u.display_name, u.avatar_data
                FROM messages m
                JOIN channels c ON c.id = m.channel_id
                JOIN users u ON u.id = m.user_id
                WHERE m.id = ?
                """,
                (message_id,),
            ).fetchone()
            if row is None:
                raise HttpError(404, "Message not found.")
            require_server_member(db, user["id"], row["server_id"])
            if row["user_id"] != user["id"]:
                raise HttpError(403, "You can only delete your own messages in this MVP.")
            if row_get(row, "deleted_at"):
                message = row_to_message(row)
            else:
                db.execute(
                    "UPDATE messages SET deleted_at = ?, deleted_by = ? WHERE id = ?",
                    (utc_iso(), user["id"], message_id),
                )
                row = db.execute(
                    """
                    SELECT m.*, u.username, u.display_name, u.avatar_data
                    FROM messages m
                    JOIN users u ON u.id = m.user_id
                    WHERE m.id = ?
                    """,
                    (message_id,),
                ).fetchone()
                message = row_to_message(row)
        publish_channel_event(message["channelId"], "message_deleted", message, message["id"])
        self.send_json(200, {"message": message})

    def api_list_dms(self) -> None:
        user = self.require_user()
        with db_session() as db:
            rows = db.execute(
                """
                SELECT
                    dc.*,
                    u.id AS other_id,
                    u.username AS other_username,
                    u.display_name AS other_display_name,
                    u.status AS other_status,
                    u.bio AS other_bio,
                    u.avatar_data AS other_avatar_data
                FROM dm_conversations dc
                JOIN users u ON u.id = CASE WHEN dc.user_low_id = ? THEN dc.user_high_id ELSE dc.user_low_id END
                WHERE dc.user_low_id = ? OR dc.user_high_id = ?
                ORDER BY COALESCE(dc.last_message_at, dc.created_at) DESC, dc.id DESC
                """,
                (user["id"], user["id"], user["id"]),
            ).fetchall()
        self.send_json(200, {"conversations": [row_to_dm_conversation(row) for row in rows]})

    def api_start_dm(self) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        try:
            target_id = int(body.get("userId"))
        except (TypeError, ValueError) as exc:
            raise HttpError(400, "User is required.") from exc
        with db_session() as db:
            low, high = require_dm_friendship(db, user["id"], target_id)
            now = utc_iso()
            db.execute(
                """
                INSERT OR IGNORE INTO dm_conversations (user_low_id, user_high_id, created_at)
                VALUES (?, ?, ?)
                """,
                (low, high, now),
            )
            row = db.execute(
                "SELECT id FROM dm_conversations WHERE user_low_id = ? AND user_high_id = ?",
                (low, high),
            ).fetchone()
            conversation = get_dm_conversation(db, row["id"], user["id"])
        self.send_json(200, {"conversation": conversation})

    def api_dm_messages(self, conversation_id: int, query: dict[str, list[str]]) -> None:
        user = self.require_user()
        before = query.get("before", [None])[0]
        limit_text = query.get("limit", ["50"])[0]
        try:
            limit = min(max(int(limit_text), 1), 100)
        except ValueError as exc:
            raise HttpError(400, "Invalid limit.") from exc
        with db_session() as db:
            require_dm_member(db, user["id"], conversation_id)
            params: list[int] = [conversation_id]
            where = "WHERE dm.conversation_id = ?"
            if before:
                try:
                    before_id = int(before)
                except ValueError as exc:
                    raise HttpError(400, "Invalid before cursor.") from exc
                where += " AND dm.id < ?"
                params.append(before_id)
            rows = db.execute(
                f"""
                SELECT dm.*, u.username, u.display_name, u.avatar_data
                FROM dm_messages dm
                JOIN users u ON u.id = dm.user_id
                {where}
                ORDER BY dm.id DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
        messages = [row_to_dm_message(row) for row in reversed(rows)]
        self.send_json(200, {"messages": messages})

    def api_post_dm_message(self, conversation_id: int) -> None:
        user = self.require_user()
        self.require_csrf(user)
        body = self.read_json()
        content = str(body.get("content", "")).strip()
        if not content:
            raise HttpError(400, "Message cannot be empty.")
        if len(content) > MAX_MESSAGE_CHARS:
            raise HttpError(400, f"Messages cannot exceed {MAX_MESSAGE_CHARS} characters.")

        with db_session() as db:
            conversation = require_dm_member(db, user["id"], conversation_id)
            target_id = other_dm_user_id(conversation, user["id"])
            require_dm_friendship(db, user["id"], target_id)
            now = utc_iso()
            cursor = db.execute(
                """
                INSERT INTO dm_messages (conversation_id, user_id, content, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (conversation_id, user["id"], content, now),
            )
            db.execute(
                "UPDATE dm_conversations SET last_message_at = ? WHERE id = ?",
                (now, conversation_id),
            )
            row = db.execute(
                """
                SELECT dm.*, u.username, u.display_name, u.avatar_data
                FROM dm_messages dm
                JOIN users u ON u.id = dm.user_id
                WHERE dm.id = ?
                """,
                (cursor.lastrowid,),
            ).fetchone()
        message = row_to_dm_message(row)
        publish_dm_message(message)
        self.send_json(201, {"message": message})

    def api_delete_dm_message(self, message_id: int) -> None:
        user = self.require_user()
        self.require_csrf(user)
        with db_session() as db:
            row = db.execute(
                """
                SELECT dm.*, u.username, u.display_name, u.avatar_data
                FROM dm_messages dm
                JOIN users u ON u.id = dm.user_id
                WHERE dm.id = ?
                """,
                (message_id,),
            ).fetchone()
            if row is None:
                raise HttpError(404, "Message not found.")
            require_dm_member(db, user["id"], row["conversation_id"])
            if row["user_id"] != user["id"]:
                raise HttpError(403, "You can only delete your own messages in this MVP.")
            if row_get(row, "deleted_at"):
                message = row_to_dm_message(row)
            else:
                db.execute(
                    "UPDATE dm_messages SET deleted_at = ?, deleted_by = ? WHERE id = ?",
                    (utc_iso(), user["id"], message_id),
                )
                row = db.execute(
                    """
                    SELECT dm.*, u.username, u.display_name, u.avatar_data
                    FROM dm_messages dm
                    JOIN users u ON u.id = dm.user_id
                    WHERE dm.id = ?
                    """,
                    (message_id,),
                ).fetchone()
                message = row_to_dm_message(row)
        publish_dm_event(message["conversationId"], "message_deleted", message, message["id"])
        self.send_json(200, {"message": message})

    def api_dm_events(self, conversation_id: int) -> None:
        user = self.require_user()
        with db_session() as db:
            require_dm_member(db, user["id"], conversation_id)
        last_id = self.headers.get("Last-Event-ID")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.security_headers()
        self.end_headers()
        self.write_sse("ready", {"conversationId": conversation_id})

        if last_id and last_id.isdigit():
            with db_session() as db:
                rows = db.execute(
                    """
                    SELECT dm.*, u.username, u.display_name, u.avatar_data
                    FROM dm_messages dm
                    JOIN users u ON u.id = dm.user_id
                    WHERE dm.conversation_id = ? AND dm.id > ?
                    ORDER BY dm.id ASC
                    LIMIT 100
                    """,
                    (conversation_id, int(last_id)),
                ).fetchall()
            for row in rows:
                self.write_sse("message", row_to_dm_message(row), event_id=row["id"])

        item_queue = subscribe_dm(conversation_id)
        try:
            while True:
                try:
                    item = item_queue.get(timeout=25)
                    self.write_sse(item["event"], item["payload"], event_id=item["id"])
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        finally:
            unsubscribe_dm(conversation_id, item_queue)

    def api_channel_events(self, channel_id: int) -> None:
        user = self.require_user()
        with db_session() as db:
            require_channel_member(db, user["id"], channel_id)
        last_id = self.headers.get("Last-Event-ID")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.security_headers()
        self.end_headers()
        self.write_sse("ready", {"channelId": channel_id})

        if last_id and last_id.isdigit():
            with db_session() as db:
                rows = db.execute(
                    """
                    SELECT m.*, u.username, u.display_name, u.avatar_data
                    FROM messages m
                    JOIN users u ON u.id = m.user_id
                    WHERE m.channel_id = ? AND m.id > ?
                    ORDER BY m.id ASC
                    LIMIT 100
                    """,
                    (channel_id, int(last_id)),
                ).fetchall()
            for row in rows:
                self.write_sse("message", row_to_message(row), event_id=row["id"])

        item_queue = subscribe(channel_id)
        try:
            while True:
                try:
                    item = item_queue.get(timeout=25)
                    self.write_sse(item["event"], item["payload"], event_id=item["id"])
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        finally:
            unsubscribe(channel_id, item_queue)

    def current_user(self) -> sqlite3.Row | None:
        token = self.session_token()
        if not token:
            return None
        with db_session() as db:
            row = db.execute(
                """
                SELECT u.*, s.csrf_token, s.expires_at, s.id AS session_id
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (hash_token(token),),
            ).fetchone()
        if row is None or parse_utc(row["expires_at"]) <= utc_now():
            return None
        return row

    def require_user(self) -> sqlite3.Row:
        user = self.current_user()
        if user is None:
            raise HttpError(401, "Sign in first.")
        return user

    def require_csrf(self, user: sqlite3.Row) -> None:
        received = self.headers.get("X-CSRF-Token", "")
        expected = user["csrf_token"]
        if not received or not hmac.compare_digest(received, expected):
            raise HttpError(403, "Security token missing or expired.")

    def session_token(self) -> str | None:
        raw_cookie = self.headers.get("Cookie")
        if not raw_cookie:
            return None
        parsed = cookies.SimpleCookie()
        try:
            parsed.load(raw_cookie)
        except cookies.CookieError:
            return None
        morsel = parsed.get(COOKIE_NAME)
        return morsel.value if morsel else None

    def read_json(self) -> dict:
        content_type = self.headers.get("Content-Type", "")
        if "application/json" not in content_type:
            raise HttpError(415, "Send JSON.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise HttpError(400, "Invalid request size.") from exc
        if length <= 0:
            return {}
        if length > MAX_JSON_BYTES:
            raise HttpError(413, "Request body is too large.")
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise HttpError(400, "Invalid JSON.") from exc

    def send_json(self, status: int, payload: dict, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.security_headers()
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def write_sse(self, event: str, payload: dict, event_id: int | None = None) -> None:
        if event_id is not None:
            self.wfile.write(f"id: {event_id}\n".encode("utf-8"))
        self.wfile.write(f"event: {event}\n".encode("utf-8"))
        data = json.dumps(payload, separators=(",", ":"))
        self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
        self.wfile.flush()

    def session_cookie(self, token: str) -> str:
        secure = "; Secure" if should_secure_cookie(self.headers) else ""
        return f"{COOKIE_NAME}={token}; Path=/; Max-Age={SESSION_TTL_SECONDS}; HttpOnly; SameSite=Lax{secure}"

    def expired_session_cookie(self) -> str:
        secure = "; Secure" if should_secure_cookie(self.headers) else ""
        return f"{COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{secure}"

    def security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
        )

    def serve_static(self, request_path: str) -> None:
        if request_path in {"", "/"}:
            request_path = "/index.html"
        decoded = unquote(request_path.lstrip("/"))
        candidate = (STATIC_DIR / decoded).resolve()
        if not candidate.is_file() or not candidate.is_relative_to(STATIC_DIR.resolve()):
            raise HttpError(404, "Not found.")
        content = candidate.read_bytes()
        content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.security_headers()
        self.end_headers()
        self.wfile.write(content)


def run() -> None:
    init_db()
    host = os.getenv("APP_HOST", "127.0.0.1")
    port = int(os.getenv("APP_PORT", "8000"))
    httpd = ThreadingHTTPServer((host, port), AppHandler)
    print(f"OmniCore: Connect running at http://{host}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    run()
