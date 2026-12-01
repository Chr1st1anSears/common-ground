"""Common Ground: a tiny local web app that helps two people pick a movie.

Run:  python3 server.py           (UI works; Find button says "not set up")
      COMMON_GROUND_MOCK=1 python3 server.py   (canned picks, no Google Cloud)
See README.md for connecting Claude on Vertex AI.

Security notes:
  * Listens on 127.0.0.1 only. It is never reachable from other machines.
  * Host-header allow-list blocks DNS-rebinding attacks.
  * POSTs require a same-origin Origin header plus a per-launch CSRF token,
    so other websites you visit can't spend your quota.
  * Strict security headers (CSP, frame blocking, nosniff, and more).
  * Static files are served from a fixed in-memory map, never from a
    user-supplied path.
"""

import hmac
import http.server
import json
import logging
import os
import re
import secrets
import sys
import threading
from pathlib import Path

import claude_client
import quota as quota_lib
import validation

logger = logging.getLogger("common_ground")

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
DEFAULT_DATA_FILE = APP_DIR / "data" / "usage.json"
BIND_ADDRESS = "127.0.0.1"  # Never 0.0.0.0.
DEFAULT_PORT = 8080
MAX_BODY_BYTES = 2048
SOCKET_TIMEOUT_SECONDS = 15
_CSRF_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,}$")

MODE_LIVE = "live"
MODE_MOCK = "mock"
MODE_UNCONFIGURED = "unconfigured"

CONTENT_SECURITY_POLICY = "; ".join((
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self'",
    "connect-src 'self'",
    "img-src 'self'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
    "require-trusted-types-for 'script'",
))

SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": (
        "camera=(), microphone=(), geolocation=(), payment=(), usb=(), "
        "interest-cohort=()"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}

_ASSETS = {
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


class AppState:
    """Everything the request handler needs, built once at startup."""

    def __init__(self, mode, quota, vertex_config=None, token_provider=None,
                 claude_caller=None):
        if mode not in (MODE_LIVE, MODE_MOCK, MODE_UNCONFIGURED):
            raise ValueError("Unknown mode.")
        self.mode = mode
        self.quota = quota
        self.vertex_config = vertex_config
        self.token_provider = token_provider
        self.claude_caller = claude_caller or claude_client.call_claude
        self.csrf_token = secrets.token_urlsafe(32)
        assert _CSRF_TOKEN_RE.fullmatch(self.csrf_token)
        self.find_lock = threading.Lock()  # One Claude call at a time.
        self.allowed_hosts = frozenset()
        self.allowed_origins = frozenset()

        template = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.index_html = template.replace(
            "{{CSRF_TOKEN}}", self.csrf_token
        ).encode("utf-8")
        self.assets = {
            route: ((STATIC_DIR / name).read_bytes(), ctype)
            for route, (name, ctype) in _ASSETS.items()
        }

    def bind_port(self, port):
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.allowed_hosts = frozenset(hosts)
        self.allowed_origins = frozenset(f"http://{h}" for h in hosts)

    @property
    def quota_bucket(self):
        # Mock testing has its own counter so it never uses live quota.
        return "mock" if self.mode == MODE_MOCK else "live"


def make_handler(state):

    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "CommonGround"
        sys_version = ""  # Don't advertise the Python version.
        timeout = SOCKET_TIMEOUT_SECONDS  # Drops slow / stalled clients.

        def version_string(self):
            return self.server_version

        # ---- Response helpers ------------------------------------------

        def end_headers(self):
            for name, value in SECURITY_HEADERS.items():
                self.send_header(name, value)
            super().end_headers()

        def _send_bytes(self, status, body, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _send_json(self, status, payload):
            body = json.dumps(payload).encode("utf-8")
            self._send_bytes(status, body, "application/json; charset=utf-8")

        def _error(self, status, message, code="error"):
            self._send_json(status, {"error": message, "code": code})

        def log_message(self, fmt, *args):
            # Request line + status only; never bodies (moods stay private).
            logger.info("%s", (fmt % args)[:300].encode("ascii", "replace").decode())

        # ---- Guards ----------------------------------------------------

        def _host_ok(self):
            return self.headers.get("Host", "") in state.allowed_hosts

        def _same_origin_ok(self):
            if self.headers.get("Origin", "") not in state.allowed_origins:
                return False
            fetch_site = self.headers.get("Sec-Fetch-Site")
            return fetch_site in (None, "same-origin")

        def _csrf_ok(self):
            sent = self.headers.get("X-CSRF-Token", "")
            return hmac.compare_digest(
                sent.encode("utf-8", "replace"), state.csrf_token.encode("utf-8")
            )

        # ---- Methods ---------------------------------------------------

        def do_GET(self):
            if not self._host_ok():
                self._error(421, "Unrecognized host.", "bad_host")
                return
            if self.path == "/":
                self._send_bytes(200, state.index_html, "text/html; charset=utf-8")
            elif self.path in state.assets:
                body, ctype = state.assets[self.path]
                self._send_bytes(200, body, ctype)
            elif self.path == "/api/status":
                self._handle_status()
            else:
                self._error(404, "Not found.", "not_found")

        def do_POST(self):
            if not self._host_ok():
                self._error(421, "Unrecognized host.", "bad_host")
                return
            if self.path != "/api/recommend":
                self._error(404, "Not found.", "not_found")
                return
            self._handle_recommend()

        def _method_not_allowed(self):
            self.send_response(405)
            self.send_header("Allow", "GET, POST")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_CONNECT = (
            _method_not_allowed
        )
        do_HEAD = _method_not_allowed

        # ---- Endpoints -------------------------------------------------

        def _handle_status(self):
            try:
                remaining = state.quota.remaining(state.quota_bucket)
            except quota_lib.QuotaStorageError:
                logger.exception("Quota storage error on status check.")
                remaining = 0
            self._send_json(200, {
                "mode": state.mode,
                "limit": state.quota.limit,
                "remaining": remaining,
                "maxChars": validation.MAX_MOOD_CHARS,
            })

        def _read_json_body(self):
            """Returns parsed JSON, or None after sending an error response."""
            if self.headers.get("Transfer-Encoding"):
                self._error(411, "Content-Length is required.", "bad_request")
                return None
            ctype = self.headers.get("Content-Type", "")
            if ctype.split(";")[0].strip().lower() != "application/json":
                self._error(415, "Requests must be JSON.", "bad_request")
                return None
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self._error(411, "Content-Length is required.", "bad_request")
                return None
            if length < 0 or length > MAX_BODY_BYTES:
                self._error(413, "Request is too large.", "too_large")
                return None
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._error(400, "Request body isn't valid JSON.", "bad_request")
                return None

        def _handle_recommend(self):
            if not self._same_origin_ok() or not self._csrf_ok():
                self._error(
                    403,
                    "This request was blocked. Try refreshing the page.",
                    "forbidden",
                )
                return
            payload = self._read_json_body()
            if payload is None:
                return
            try:
                mood1, mood2 = validation.parse_moods(payload)
            except validation.ValidationError as e:
                self._error(400, str(e), "invalid_input")
                return

            if state.mode == MODE_UNCONFIGURED:
                # Checked before quota so UI testing never burns requests.
                self._error(
                    503,
                    "Claude isn't connected yet. See the README to link a "
                    "Google Cloud project, or restart with COMMON_GROUND_MOCK=1.",
                    "not_configured",
                )
                return

            if not state.find_lock.acquire(blocking=False):
                self._error(429, "Already finding your picks. Hang tight!", "busy")
                return
            try:
                self._run_recommendation(mood1, mood2)
            finally:
                state.find_lock.release()

        def _run_recommendation(self, mood1, mood2):
            try:
                allowed, remaining = state.quota.try_consume(state.quota_bucket)
            except quota_lib.QuotaStorageError:
                logger.exception("Quota storage error; denying request.")
                self._error(
                    503,
                    "Usage tracking is unavailable, so requests are paused. "
                    "Check the server logs.",
                    "quota_unavailable",
                )
                return
            if not allowed:
                self._error(
                    429,
                    f"You've used all {state.quota.limit} picks for today. "
                    "Come back tomorrow!",
                    "daily_limit",
                )
                return

            try:
                if state.mode == MODE_MOCK:
                    picks = claude_client.mock_recommendations()
                else:
                    picks = state.claude_caller(
                        state.vertex_config, state.token_provider, mood1, mood2
                    )
            except claude_client.ClaudeError as e:
                logger.warning("Claude request failed: %s", e)
                self._send_json(502, {
                    "error": e.user_message, "code": "claude_error",
                    "remaining": remaining,
                })
                return
            except Exception:  # pylint: disable=broad-except
                logger.exception("Unexpected error while getting picks.")
                self._send_json(500, {
                    "error": "Something went wrong. Please try again.",
                    "code": "internal", "remaining": remaining,
                })
                return

            self._send_json(200, {"recommendations": picks, "remaining": remaining})

    return Handler


def create_server(state, port):
    server = http.server.ThreadingHTTPServer(
        (BIND_ADDRESS, port), make_handler(state)
    )
    server.daemon_threads = True
    state.bind_port(server.server_address[1])
    return server


def _resolve_mode(env):
    if env.get("COMMON_GROUND_MOCK") == "1":
        return MODE_MOCK, None
    config = claude_client.VertexConfig.from_env(env)
    if config is None:
        return MODE_UNCONFIGURED, None
    return MODE_LIVE, config


def _resolve_port(env):
    raw = env.get("PORT", str(DEFAULT_PORT))
    if not raw.isdigit() or not 1024 <= int(raw) <= 65535:
        raise claude_client.ConfigError("PORT must be a number from 1024 to 65535.")
    return int(raw)


def main():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    try:
        mode, vertex_config = _resolve_mode(os.environ)
        port = _resolve_port(os.environ)
    except claude_client.ConfigError as e:
        logger.error("Configuration error: %s", e)
        return 2

    state = AppState(
        mode=mode,
        quota=quota_lib.DailyQuota(DEFAULT_DATA_FILE),
        vertex_config=vertex_config,
        token_provider=(
            claude_client.GcloudTokenProvider() if mode == MODE_LIVE else None
        ),
    )
    server = create_server(state, port)

    if mode == MODE_LIVE:
        logger.info("Mode: LIVE (project=%s, region=%s, model=%s)",
                    vertex_config.project, vertex_config.region, vertex_config.model)
    elif mode == MODE_MOCK:
        logger.info("Mode: MOCK (canned picks, no Google Cloud calls)")
    else:
        logger.info("Mode: UNCONFIGURED (UI only; Find button won't call Claude)")
    logger.info("Open http://127.0.0.1:%d in your browser. Ctrl+C to stop.", port)

    # TODO(security): There is no user login because the server only listens
    # on 127.0.0.1 for a single local user. If you ever deploy this, put it
    # behind authentication (for example, Identity-Aware Proxy) and HTTPS.
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
