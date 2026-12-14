"""Tests for web_app.py. A real server runs on a free port in a
background thread; the agent is replaced with a fake, so no API calls."""
import http.client
import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlencode

import auth
import web_app

SERVER = None
TEMP_DIR = None
ORIGINAL_ASK_AGENT = web_app.ask_agent
ORIGINAL_AUTH_DB = auth.DB_PATH


# Conversation IDs the fake agent was given, in call order.
SEEN_CONVERSATION_IDS = []


def fake_ask_agent(messages, question, conversation_id):
    """Echo the question and remember it, like the real agent would."""
    SEEN_CONVERSATION_IDS.append(conversation_id)
    messages.append({"role": "user", "content": question})
    messages.append({"role": "assistant", "content": "answer"})
    return {
        "text": "You asked: " + question,
        "tool_calls": [{"name": "search_products", "input": {}, "is_error": False}],
        "stop_reason": "end_turn",
    }


def setUpModule():
    global SERVER, TEMP_DIR
    TEMP_DIR = Path(tempfile.mkdtemp())
    auth.DB_PATH = TEMP_DIR / "shop.db"
    web_app.ask_agent = fake_ask_agent
    web_app.LOG_REQUESTS = False   # keep test output clean

    # Port 0 asks the operating system for any free port.
    SERVER = web_app.create_server("127.0.0.1", 0)
    thread = threading.Thread(target=SERVER.serve_forever, daemon=True)
    thread.start()


def tearDownModule():
    SERVER.shutdown()
    SERVER.server_close()
    web_app.LOG_REQUESTS = True
    web_app.ask_agent = ORIGINAL_ASK_AGENT
    auth.DB_PATH = ORIGINAL_AUTH_DB
    shutil.rmtree(TEMP_DIR)


def request(method, path, body=None, headers=None):
    """Send one request (redirects are NOT followed). Returns
    (status, headers dict, body text)."""
    port = SERVER.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    all_headers = {}
    if headers:
        all_headers.update(headers)
    connection.request(method, path, body=body, headers=all_headers)
    response = connection.getresponse()
    response_headers = {}
    for name, value in response.getheaders():
        response_headers[name.lower()] = value
    text = response.read().decode("utf-8")
    connection.close()
    return response.status, response_headers, text


def click_start_chat():
    """Press "Start chat" and return (session_id, cookie header, csrf token)."""
    with web_app.STATE_LOCK:
        web_app.SESSION_STARTS.clear()   # tests start many sessions
    status, headers, text = request("POST", "/start", "")
    cookie = headers["set-cookie"].split(";")[0]
    session_id = cookie.split("=", 1)[1]
    csrf = auth.get_session(session_id)["csrf_token"]
    return session_id, cookie, csrf


def chat(cookie, csrf, question):
    headers = {"Content-Type": "application/json", "Cookie": cookie}
    if csrf is not None:
        headers["X-CSRF-Token"] = csrf
    return request("POST", "/api/chat", json.dumps({"question": question}), headers)


class TestPages(unittest.TestCase):

    def test_home_without_session_shows_start_button(self):
        status, headers, text = request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("Start chat", text)
        self.assertIn('action="/start"', text)

    def test_security_headers(self):
        status, headers, text = request("GET", "/")
        self.assertIn("default-src 'self'", headers["content-security-policy"])
        self.assertEqual(headers["x-frame-options"], "DENY")

    def test_static_files_and_no_path_traversal(self):
        status, headers, text = request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        status, headers, text = request("GET", "/static/../.env")
        self.assertEqual(status, 404)


class TestServer(unittest.TestCase):

    def test_second_server_cannot_share_the_port(self):
        port = SERVER.server_address[1]
        with self.assertRaises(OSError):
            web_app.create_server("127.0.0.1", port)

    def test_unexpected_error_returns_500_page(self):
        original_start_page = web_app.start_page

        def broken_start_page(message=""):
            raise FileNotFoundError("web/missing.html")

        web_app.start_page = broken_start_page
        original_print_exc = web_app.traceback.print_exc
        web_app.traceback.print_exc = lambda: None   # keep test output clean
        try:
            status, headers, text = request("GET", "/")
        finally:
            web_app.start_page = original_start_page
            web_app.traceback.print_exc = original_print_exc
        self.assertEqual(status, 500)
        self.assertIn("Something went wrong", text)


class TestStartChat(unittest.TestCase):

    def test_start_creates_session_cookie(self):
        with web_app.STATE_LOCK:
            web_app.SESSION_STARTS.clear()
        status, headers, text = request("POST", "/start", "")
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/")
        cookie = headers["set-cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        session_id = cookie.split(";")[0].split("=", 1)[1]
        self.assertIsNotNone(auth.get_session(session_id))

    def test_chat_page_shows_short_session_id_only(self):
        session_id, cookie, csrf = click_start_chat()
        status, headers, text = request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn(session_id[:8] + "…", text)
        self.assertNotIn(session_id, text)   # the full ID never appears in the page
        self.assertIn(csrf, text)

    def test_start_twice_keeps_existing_session(self):
        session_id, cookie, csrf = click_start_chat()
        status, headers, text = request("POST", "/start", "", {"Cookie": cookie})
        self.assertEqual(status, 303)
        self.assertNotIn("set-cookie", headers)

    def test_start_is_rate_limited(self):
        with web_app.STATE_LOCK:
            web_app.SESSION_STARTS.clear()
        for number in range(web_app.MAX_SESSION_STARTS_PER_HOUR):
            status, headers, text = request("POST", "/start", "")
            self.assertEqual(status, 303)
        status, headers, text = request("POST", "/start", "")
        self.assertEqual(status, 429)
        self.assertIn("Too many", text)

    def test_cross_site_start_blocked(self):
        status, headers, text = request("POST", "/start", "", {"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        self.assertIn("Start chat", text)   # a page, not raw JSON
        status, headers, text = request("POST", "/start", "", {"Origin": "null"})
        self.assertEqual(status, 403)

    def test_same_site_start_allowed(self):
        # What a browser sends when the button on our own page is clicked.
        with web_app.STATE_LOCK:
            web_app.SESSION_STARTS.clear()
        port = SERVER.server_address[1]
        status, headers, text = request("POST", "/start", "", {"Origin": "http://127.0.0.1:" + str(port)})
        self.assertEqual(status, 303)

    def test_referrer_policy_lets_browsers_send_origin(self):
        # "no-referrer" makes browsers send "Origin: null" on our own
        # posts, which the cross-site check would then block.
        status, headers, text = request("GET", "/")
        self.assertEqual(headers["referrer-policy"], "same-origin")

    def test_made_up_cookie_shows_start_page(self):
        status, headers, text = request("GET", "/", headers={"Cookie": "session=made-up"})
        self.assertIn("Start chat", text)


class TestEndSession(unittest.TestCase):

    def test_end_session(self):
        session_id, cookie, csrf = click_start_chat()
        status, headers, text = request("POST", "/logout", urlencode({"csrf_token": csrf}), {
            "Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie,
        })
        self.assertEqual(status, 200)
        self.assertIn("Your session has ended", text)
        self.assertIn("Max-Age=0", headers["set-cookie"])
        self.assertIsNone(auth.get_session(session_id))
        # The old cookie no longer opens the chat.
        status, headers, text = request("GET", "/", headers={"Cookie": cookie})
        self.assertIn("Start chat", text)

    def test_end_session_needs_csrf(self):
        session_id, cookie, csrf = click_start_chat()
        status, headers, text = request("POST", "/logout", urlencode({"csrf_token": "wrong"}), {
            "Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie,
        })
        self.assertEqual(status, 403)
        self.assertIsNotNone(auth.get_session(session_id))


class TestChatApi(unittest.TestCase):

    def test_chat_requires_session(self):
        status, headers, text = chat("session=made-up", "x", "hello")
        self.assertEqual(status, 401)

    def test_chat_requires_csrf_token(self):
        session_id, cookie, csrf = click_start_chat()
        status, headers, text = chat(cookie, None, "hello")
        self.assertEqual(status, 403)
        status, headers, text = chat(cookie, "wrong-token", "hello")
        self.assertEqual(status, 403)

    def test_chat_answers(self):
        session_id, cookie, csrf = click_start_chat()
        status, headers, text = chat(cookie, csrf, "Is the speaker in stock?")
        self.assertEqual(status, 200)
        data = json.loads(text)
        self.assertIn("Is the speaker in stock?", data["answer"])
        self.assertEqual(data["tools"], ["search_products"])

    def test_conversation_is_per_session_and_reset_clears_it(self):
        session_id, cookie, csrf = click_start_chat()
        other_id, other_cookie, other_csrf = click_start_chat()
        chat(cookie, csrf, "first")
        chat(cookie, csrf, "second")
        chat(other_cookie, other_csrf, "someone else")
        self.assertEqual(len(web_app.CONVERSATIONS[session_id]), 4)
        self.assertEqual(len(web_app.CONVERSATIONS[other_id]), 2)

        status, headers, text = request("POST", "/api/reset", "{}", {
            "Content-Type": "application/json", "Cookie": cookie, "X-CSRF-Token": csrf,
        })
        self.assertEqual(status, 200)
        self.assertNotIn(session_id, web_app.CONVERSATIONS)
        self.assertIn(other_id, web_app.CONVERSATIONS)

    def test_trace_conversation_id_is_not_the_session_id(self):
        session_id, cookie, csrf = click_start_chat()
        SEEN_CONVERSATION_IDS.clear()
        chat(cookie, csrf, "first")
        chat(cookie, csrf, "second")
        first_id = SEEN_CONVERSATION_IDS[0]
        # Same chat -> same Langfuse session; never the session ID (a credential).
        self.assertEqual(SEEN_CONVERSATION_IDS[1], first_id)
        self.assertTrue(first_id.startswith("conv-"))
        self.assertNotIn(session_id, first_id)
        self.assertNotIn(first_id, session_id)

        # "New conversation" starts a new Langfuse session.
        request("POST", "/api/reset", "{}", {
            "Content-Type": "application/json", "Cookie": cookie, "X-CSRF-Token": csrf,
        })
        chat(cookie, csrf, "third")
        self.assertNotEqual(SEEN_CONVERSATION_IDS[2], first_id)

    def test_empty_and_long_questions_rejected(self):
        session_id, cookie, csrf = click_start_chat()
        status, headers, text = chat(cookie, csrf, "   ")
        self.assertEqual(status, 400)
        status, headers, text = chat(cookie, csrf, "x" * (web_app.MAX_QUESTION_LENGTH + 1))
        self.assertEqual(status, 400)

    def test_large_body_rejected(self):
        session_id, cookie, csrf = click_start_chat()
        status, headers, text = request("POST", "/api/chat", "x" * (web_app.MAX_BODY_BYTES + 1), {
            "Content-Type": "application/json", "Cookie": cookie, "X-CSRF-Token": csrf,
        })
        self.assertEqual(status, 413)

    def test_bad_json_rejected(self):
        session_id, cookie, csrf = click_start_chat()
        status, headers, text = request("POST", "/api/chat", "not json", {
            "Content-Type": "application/json", "Cookie": cookie, "X-CSRF-Token": csrf,
        })
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
