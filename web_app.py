"""Web app for the shopping assistant.

There are no accounts or sign-in. The home page has a "Start chat"
button; clicking it creates a new session ID, which the browser keeps
in an HttpOnly cookie. Every chat request must come with that cookie
(and the session's CSRF token), and "End session" revokes it.

Built on the standard library's http.server, so there is nothing extra
to install. Pages live in web/.

Run:  python web_app.py          then open http://127.0.0.1:8000

Settings (environment or .env):
    WEB_HOST       default 127.0.0.1 (this computer only)
    WEB_PORT       default 8000
    COOKIE_SECURE  set to 1 when the app is served over HTTPS
"""
import html
import json
import os
import socket
import threading
import time
import traceback
from datetime import datetime
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import anthropic

import agent
import auth
import tools
import tracing

PROJECT_DIR = Path(__file__).parent
WEB_DIR = PROJECT_DIR / "web"

SESSION_COOKIE = "session"
MAX_BODY_BYTES = 10_000
MAX_QUESTION_LENGTH = 1000

# Anyone who can reach the page can start a session, and every session
# can spend API credit, so limit how many new sessions one address can
# start per hour.
MAX_SESSION_STARTS_PER_HOUR = 20

# Only these files can be downloaded. A fixed list means a request like
# /static/../.env can never reach a file outside web/.
STATIC_FILES = {
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
}

# Sent with every response. The Content-Security-Policy only allows
# scripts and styles from our own files, so even if an answer contained
# HTML or script it could not run.
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # "same-origin", not "no-referrer": with "no-referrer" browsers send
    # "Origin: null" on our own form posts, and same_origin() then blocks
    # every button click. "same-origin" still sends nothing to other sites.
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}

# Conversation history per session ID, kept in memory. A server restart
# clears conversations, but sessions themselves keep working.
CONVERSATIONS = {}
# Session ID -> random conversation ID, used only to group a chat's traces
# in Langfuse. The session ID itself is a credential and is never traced.
CONVERSATION_IDS = {}
# Sessions with a question in progress, so one session cannot send two
# questions at once and mix up its own history.
BUSY_SESSIONS = set()
# Client address -> list of times (seconds) it started a session.
SESSION_STARTS = {}
# ThreadingHTTPServer handles each request in its own thread; this lock
# stops two threads changing the dicts/sets above at the same time.
STATE_LOCK = threading.Lock()

AGENT_CLIENT = None

# Tests set this to False to keep their output clean.
LOG_REQUESTS = True


def ask_agent(messages, question, conversation_id):
    """Send a question to the agent. Tests replace this function so they
    never call the real API."""
    return agent.answer_question(AGENT_CLIENT, messages, question, conversation_id)


def cookie_is_secure():
    return os.environ.get("COOKIE_SECURE", "") == "1"


# ---------------------------------------------------------------------------
# Page rendering
# ---------------------------------------------------------------------------

def render_template(file_name, values):
    """Fill {{name}} placeholders in a web/ file. Every value is
    HTML-escaped, so no value can ever become HTML."""
    text = (WEB_DIR / file_name).read_text(encoding="utf-8")
    for name in values:
        text = text.replace("{{" + name + "}}", html.escape(str(values[name])))
    return text


def start_page(message=""):
    message_class = "notice hidden"
    if message:
        message_class = "notice"
    return render_template("start.html", {
        "message": message,
        "message_class": message_class,
        "session_hours": auth.SESSION_HOURS,
    })


def session_label(session_id):
    """Only the first 8 characters are shown on the page. That is enough
    to tell sessions apart but useless for taking one over."""
    return session_id[:8] + "…"


def chat_page(session):
    return render_template("chat.html", {
        "session_label": session_label(session["session_id"]),
        "expires_at": session["expires_at"][:16].replace("T", " "),
        "csrf_token": session["csrf_token"],
        "model": agent.get_model(),
    })


def seconds_until(iso_time):
    """Cookie lifetime: exactly as long as the session has left."""
    remaining = datetime.fromisoformat(iso_time) - auth.now_utc()
    return max(0, int(remaining.total_seconds()))


# ---------------------------------------------------------------------------
# Logic kept outside the handler class so it reads top to bottom
# ---------------------------------------------------------------------------

def allow_session_start(client_address):
    """Record a session start for this address. Returns False if it has
    already started too many in the last hour."""
    now = time.time()
    one_hour_ago = now - 3600
    with STATE_LOCK:
        recent = []
        for started_at in SESSION_STARTS.get(client_address, []):
            if started_at > one_hour_ago:
                recent.append(started_at)
        if len(recent) >= MAX_SESSION_STARTS_PER_HOUR:
            SESSION_STARTS[client_address] = recent
            return False
        recent.append(now)
        SESSION_STARTS[client_address] = recent
        return True


def handle_chat(session, body):
    """Answer one question. Returns (status_code, response_dict)."""
    try:
        data = json.loads(body)
    except ValueError:
        return 400, {"error": "Request body must be JSON."}

    question = data.get("question") if isinstance(data, dict) else None
    if not isinstance(question, str) or question.strip() == "":
        return 400, {"error": "Please type a question."}
    question = question.strip()
    if len(question) > MAX_QUESTION_LENGTH:
        return 400, {"error": "Questions can be at most " + str(MAX_QUESTION_LENGTH) + " characters."}

    session_id = session["session_id"]
    with STATE_LOCK:
        if session_id in BUSY_SESSIONS:
            return 429, {"error": "Please wait for the current answer first."}
        BUSY_SESSIONS.add(session_id)
        if session_id not in CONVERSATIONS:
            CONVERSATIONS[session_id] = []
            CONVERSATION_IDS[session_id] = tracing.new_conversation_id()
        messages = CONVERSATIONS[session_id]
        conversation_id = CONVERSATION_IDS[session_id]

    history_length = len(messages)
    try:
        result = ask_agent(messages, question, conversation_id)
    except anthropic.AuthenticationError:
        del messages[history_length:]
        print("API key rejected. Check ANTHROPIC_API_KEY in .env.")
        return 502, {"error": "The assistant is not set up correctly. Please tell the site administrator."}
    except anthropic.RateLimitError:
        del messages[history_length:]
        return 503, {"error": "The assistant is busy. Please try again in a moment."}
    except anthropic.APIStatusError as error:
        del messages[history_length:]
        print("API error", error.status_code, error.message)
        return 502, {"error": "The assistant had a problem answering. Please try again."}
    except anthropic.APIConnectionError:
        del messages[history_length:]
        return 503, {"error": "The assistant could not be reached. Please try again."}
    finally:
        with STATE_LOCK:
            BUSY_SESSIONS.discard(session_id)

    tool_names = []
    for call in result["tool_calls"]:
        tool_names.append(call["name"])
    return 200, {"answer": result["text"], "tools": tool_names}


def forget_conversation(session_id):
    with STATE_LOCK:
        CONVERSATIONS.pop(session_id, None)
        # The next question starts a new Langfuse session too.
        CONVERSATION_IDS.pop(session_id, None)


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------

# http.server requires a handler class: it creates one object per request
# and calls do_GET / do_POST. Each method just routes to plain functions.
class RequestHandler(BaseHTTPRequestHandler):

    server_version = "ShopAssistant"
    sys_version = ""   # do not advertise the Python version

    # --- small helpers -----------------------------------------------------

    def send_body(self, status, body_text, content_type, extra_headers=None):
        body = body_text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name in SECURITY_HEADERS:
            self.send_header(name, SECURITY_HEADERS[name])
        if extra_headers:
            for name, value in extra_headers:
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, status, page, extra_headers=None):
        self.send_body(status, page, "text/html; charset=utf-8", extra_headers)

    def send_json(self, status, data):
        self.send_body(status, json.dumps(data), "application/json")

    def redirect(self, location, extra_headers=None):
        headers = [("Location", location)]
        if extra_headers:
            headers.extend(extra_headers)
        self.send_body(303, "", "text/plain", headers)

    def read_body(self):
        """Return the request body as text, or None if it is too large."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length < 0 or length > MAX_BODY_BYTES:
            return None
        return self.rfile.read(length).decode("utf-8", errors="replace")

    def current_session(self):
        cookie_header = self.headers.get("Cookie", "")
        jar = cookies.SimpleCookie()
        try:
            jar.load(cookie_header)
        except cookies.CookieError:
            return None
        if SESSION_COOKIE not in jar:
            return None
        return auth.get_session(jar[SESSION_COOKIE].value)

    def session_cookie(self, session_id, max_age):
        parts = [SESSION_COOKIE + "=" + session_id, "Path=/", "HttpOnly", "SameSite=Strict",
                 "Max-Age=" + str(max_age)]
        if cookie_is_secure():
            parts.append("Secure")
        return ("Set-Cookie", "; ".join(parts))

    def same_origin(self):
        """Reject form posts from other websites. Browsers send Origin on
        POST; if it is there it must match the host we are serving."""
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        return urlsplit(origin).netloc == self.headers.get("Host", "")

    def log_message(self, format, *args):
        if LOG_REQUESTS:
            super().log_message(format, *args)

    def send_unexpected_error(self):
        """A bug must not just drop the connection (the browser then shows
        a blank "connection closed" error). Log the details for us and
        send the browser a plain error page."""
        traceback.print_exc()
        try:
            self.send_html(500, "<h1>Something went wrong</h1><p>Please reload the page. "
                                "If it keeps happening, check the server window for details.</p>")
        except OSError:
            pass   # the browser already went away

    # --- GET ----------------------------------------------------------------

    def do_GET(self):
        try:
            self.route_get()
        except Exception:
            self.send_unexpected_error()

    def route_get(self):
        path = urlsplit(self.path).path

        if path in STATIC_FILES:
            file_name, content_type = STATIC_FILES[path]
            self.send_body(200, (WEB_DIR / file_name).read_text(encoding="utf-8"), content_type)
            return

        if path == "/":
            session = self.current_session()
            if session is None:
                self.send_html(200, start_page())
                return
            self.send_html(200, chat_page(session))
            return

        self.send_html(404, "<h1>Not found</h1>")

    # --- POST ---------------------------------------------------------------

    def do_POST(self):
        try:
            self.route_post()
        except Exception:
            self.send_unexpected_error()

    def route_post(self):
        path = urlsplit(self.path).path

        if not self.same_origin():
            # /start and /logout are buttons on a page, so answer with a
            # page; the /api/ routes are called from JavaScript and get JSON.
            if path.startswith("/api/"):
                self.send_json(403, {"error": "Cross-site request blocked."})
            else:
                self.send_html(403, start_page("That request was blocked because it did not come from this site. Please try again."))
            return

        body = self.read_body()
        if body is None:
            self.send_json(413, {"error": "Request too large."})
            return

        if path == "/start":
            self.post_start()
        elif path == "/logout":
            self.post_logout(body)
        elif path == "/api/chat":
            self.post_chat(body)
        elif path == "/api/reset":
            self.post_reset()
        else:
            self.send_json(404, {"error": "Not found."})

    def post_start(self):
        """The "Start chat" button: create a session and set its cookie."""
        # Already in a valid session (e.g. button clicked twice): keep it.
        if self.current_session() is not None:
            self.redirect("/")
            return

        if not allow_session_start(self.client_address[0]):
            self.send_html(429, start_page("Too many chats started from this computer. Please try again later."))
            return

        session = auth.create_session()
        cookie = self.session_cookie(session["session_id"], seconds_until(session["expires_at"]))
        self.redirect("/", [cookie])

    def post_logout(self, body):
        """The "End session" button: revoke the session for good."""
        session = self.current_session()
        form = parse_qs(body)
        sent_csrf = form.get("csrf_token", [""])[0]
        if session is None or not auth.csrf_matches(session, sent_csrf):
            self.send_html(403, start_page("Security check failed. Please reload the page and try again."))
            return
        auth.revoke_session(session["session_id"])
        forget_conversation(session["session_id"])
        self.send_html(200, start_page("Your session has ended."), [self.session_cookie("", 0)])

    def require_api_session(self):
        """Return the session for an API call, or send an error and return None."""
        session = self.current_session()
        if session is None:
            self.send_json(401, {"error": "Your session has ended. Please start a new chat."})
            return None
        if not auth.csrf_matches(session, self.headers.get("X-CSRF-Token")):
            self.send_json(403, {"error": "Security check failed. Please reload the page."})
            return None
        return session

    def post_chat(self, body):
        session = self.require_api_session()
        if session is None:
            return
        status, data = handle_chat(session, body)
        self.send_json(status, data)

    def post_reset(self):
        session = self.require_api_session()
        if session is None:
            return
        forget_conversation(session["session_id"])
        self.send_json(200, {"ok": True})


# ---------------------------------------------------------------------------
# Start-up
# ---------------------------------------------------------------------------

def startup_problems():
    problems = []
    if not os.environ.get("ANTHROPIC_API_KEY"):
        problems.append("No API key. Add ANTHROPIC_API_KEY=... to .env")
    if not tools.catalogue_ready():
        problems.append("No product data. Run: python seed_db.py")
    if not Path(tools.INDEX_PATH).exists():
        problems.append("No policy index. Run: python build_policy_index.py")
    return problems


def create_server(host, port):
    """Create the server, refusing to share a port with another program.

    http.server turns on SO_REUSEADDR, and on Windows that lets a second
    copy of the app bind the same port as a first one that is still
    running. The browser then reaches whichever copy Windows picks,
    possibly an old one running out-of-date code. Turning it off (and
    asking Windows for exclusive use) makes a second copy fail at start-up
    with a clear error instead. Raises OSError if the port is in use.
    """
    server = ThreadingHTTPServer((host, port), RequestHandler, bind_and_activate=False)
    server.allow_reuse_address = False
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):   # only exists on Windows
        server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        server.server_bind()
        server.server_activate()
    except OSError:
        server.server_close()
        raise
    return server


def main():
    global AGENT_CLIENT
    AGENT_CLIENT = agent.create_client()   # also loads .env

    problems = startup_problems()
    if len(problems) > 0:
        for problem in problems:
            print(problem)
        return

    host = os.environ.get("WEB_HOST", "127.0.0.1")
    port = int(os.environ.get("WEB_PORT", "8000"))
    try:
        server = create_server(host, port)
    except OSError:
        print("Port " + str(port) + " is already in use. Is web_app.py already running in another terminal?")
        print("Stop it with Ctrl+C there, or set WEB_PORT in .env to use a different port.")
        return
    print("Shop assistant running at http://" + host + ":" + str(port) + "  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
