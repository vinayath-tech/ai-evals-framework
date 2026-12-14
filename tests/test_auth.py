"""Tests for auth.py: chat sessions."""
import shutil
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

import auth


class TestSessions(unittest.TestCase):
    """Each test gets an empty sessions database in a temp folder."""

    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp())
        self.original_path = auth.DB_PATH
        auth.DB_PATH = self.temp_dir / "shop.db"

    def tearDown(self):
        auth.DB_PATH = self.original_path
        shutil.rmtree(self.temp_dir)

    def test_session_round_trip(self):
        session = auth.create_session()
        found = auth.get_session(session["session_id"])
        self.assertIsNotNone(found)
        self.assertEqual(found["csrf_token"], session["csrf_token"])

    def test_session_ids_are_long_and_unique(self):
        first = auth.create_session()["session_id"]
        second = auth.create_session()["session_id"]
        self.assertNotEqual(first, second)
        self.assertGreaterEqual(len(first), 40)

    def test_session_id_not_stored_in_plain_text(self):
        session_id = auth.create_session()["session_id"]
        raw = auth.DB_PATH.read_bytes()
        self.assertNotIn(session_id.encode("utf-8"), raw)

    def test_unknown_and_empty_ids(self):
        self.assertIsNone(auth.get_session("not-a-real-id"))
        self.assertIsNone(auth.get_session(""))
        self.assertIsNone(auth.get_session(None))

    def test_expired_session(self):
        session = auth.create_session()
        connection = auth.open_database()
        past = (auth.now_utc() - timedelta(minutes=1)).isoformat()
        connection.execute("UPDATE sessions SET expires_at = ?", (past,))
        connection.commit()
        connection.close()
        self.assertIsNone(auth.get_session(session["session_id"]))

    def test_lifetime(self):
        session = auth.create_session(hours=2)
        expires = auth.datetime.fromisoformat(session["expires_at"])
        minutes_left = (expires - auth.now_utc()).total_seconds() / 60
        self.assertTrue(115 < minutes_left <= 120)

    def test_revoke(self):
        first = auth.create_session()
        second = auth.create_session()
        self.assertTrue(auth.revoke_session(first["session_id"]))
        self.assertIsNone(auth.get_session(first["session_id"]))
        self.assertIsNotNone(auth.get_session(second["session_id"]))
        self.assertFalse(auth.revoke_session(first["session_id"]))

    def test_csrf_check(self):
        session = auth.get_session(auth.create_session()["session_id"])
        self.assertTrue(auth.csrf_matches(session, session["csrf_token"]))
        self.assertFalse(auth.csrf_matches(session, "wrong"))
        self.assertFalse(auth.csrf_matches(session, None))
        self.assertFalse(auth.csrf_matches(None, "anything"))


if __name__ == "__main__":
    unittest.main()
