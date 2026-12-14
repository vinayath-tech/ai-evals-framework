"""Chat sessions for the web app.

There are no user accounts. Clicking "Start chat" creates a session:
a random session ID that the browser keeps in a cookie. The session ID
is the only thing that links a browser to its conversation, so it is
treated like a password:
  - it is a long random value (256 bits), so it cannot be guessed;
  - only a SHA-256 hash is stored, so a copy of the database does not
    reveal any working session ID;
  - it expires, and "End session" revokes it.

Stored in the sessions table of data/shop.db, the application's only
database. seed_db.py rebuilds just the catalogue tables there, so
re-seeding never ends anyone's session.
"""
import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_DIR = Path(__file__).parent

# The same file as tools.DB_PATH and seed_db.DEFAULT_DB_PATH (a test
# checks they match). Module-level so tests can point it at a temp file.
DB_PATH = PROJECT_DIR / "data" / "shop.db"

SESSION_HOURS = 24


def open_database():
    path = Path(DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    # Safe to run every time: only creates the table the first time.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            session_hash  TEXT PRIMARY KEY,
            csrf_token    TEXT NOT NULL,
            created_at    TEXT NOT NULL,
            expires_at    TEXT NOT NULL
        )
    """)
    connection.commit()
    return connection


def now_utc():
    return datetime.now(timezone.utc)


def hash_session_id(session_id):
    """SHA-256 is enough here (no salt or slow hash needed) because a
    session ID is random and 256 bits long, unlike a human password."""
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


def create_session(hours=SESSION_HOURS):
    """Start a new session. Returns {"session_id", "csrf_token", "expires_at"}.

    The session ID itself is only returned here (to be put in the
    cookie); the database keeps just its hash.
    """
    session_id = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    created_at = now_utc()
    expires_at = created_at + timedelta(hours=hours)

    connection = open_database()
    try:
        # Tidy up expired sessions whenever a new one starts.
        connection.execute("DELETE FROM sessions WHERE expires_at < ?", (created_at.isoformat(),))
        connection.execute(
            "INSERT INTO sessions (session_hash, csrf_token, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (hash_session_id(session_id), csrf_token, created_at.isoformat(), expires_at.isoformat()),
        )
        connection.commit()
    finally:
        connection.close()

    return {"session_id": session_id, "csrf_token": csrf_token, "expires_at": expires_at.isoformat()}


def get_session(session_id):
    """Return {"session_id", "csrf_token", "expires_at"} for a valid
    session, or None if it is unknown, revoked or expired."""
    if not session_id:
        return None

    session_hash = hash_session_id(session_id)
    connection = open_database()
    try:
        row = connection.execute(
            "SELECT * FROM sessions WHERE session_hash = ?", (session_hash,)
        ).fetchone()
        if row is None:
            return None
        if datetime.fromisoformat(row["expires_at"]) < now_utc():
            connection.execute("DELETE FROM sessions WHERE session_hash = ?", (session_hash,))
            connection.commit()
            return None
        return {"session_id": session_id, "csrf_token": row["csrf_token"], "expires_at": row["expires_at"]}
    finally:
        connection.close()


def revoke_session(session_id):
    """End a session. Returns True if it existed."""
    connection = open_database()
    try:
        cursor = connection.execute(
            "DELETE FROM sessions WHERE session_hash = ?", (hash_session_id(session_id),)
        )
        connection.commit()
        return cursor.rowcount > 0
    finally:
        connection.close()


def csrf_matches(session, sent_token):
    if session is None or not sent_token:
        return False
    # compare_digest takes the same time wherever the strings differ,
    # so timing cannot be used to guess the token.
    return hmac.compare_digest(session["csrf_token"], sent_token)
