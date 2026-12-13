"""Local HTTP fixture server simulating Naukri auth, jobs, and applied history."""

from __future__ import annotations

import threading
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

FIXTURE_HTML_DIR = Path(__file__).resolve().parent / "html"


def _load_html(filename: str) -> str:
    return (FIXTURE_HTML_DIR / filename).read_text(encoding="utf-8")


class MockNaukriState:
    """Mutable state shared by the local mock Naukri HTTP server."""

    def __init__(self) -> None:
        self.require_challenge_for_users: set[str] = set()
        self.block_all_requests: bool = False
        self.return_429: bool = False
        self.challenge_solved_users: set[str] = set()
        self.valid_passwords: dict[str, str] = {}
        self.search_pages: dict[str, str] = {}
        self.job_pages: dict[str, str] = {}
        self.applied_jobs_html: str = "<html><body><p>No applications</p></body></html>"
        self.fail_job_ids: set[str] = set()
        self.login_requests: list[str] = []
        self.custom_login_html: str | None = None


class MockNaukriServer:
    """Context-managed local HTTP server serving Naukri HTML fixtures."""

    def __init__(self) -> None:
        self.state = MockNaukriState()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def start(self) -> MockNaukriServer:
        state = self.state

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _get_session_user(self) -> str | None:
                raw_cookie = self.headers.get("Cookie", "")
                jar = cookies.SimpleCookie()
                jar.load(raw_cookie)
                morsel = jar.get("naukri_sess")
                return morsel.value if morsel else None

            def _send_html(
                self,
                status: int,
                body: str,
                *,
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                data = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                if extra_headers:
                    for key, val in extra_headers.items():
                        self.send_header(key, val)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path

                if state.return_429:
                    self._send_html(429, _load_html("blocked.html"))
                    return
                if state.block_all_requests:
                    self._send_html(403, _load_html("blocked.html"))
                    return

                sess_user = self._get_session_user()

                if path == "/mnjuser/homepage":
                    if sess_user and (
                        sess_user not in state.require_challenge_for_users
                        or sess_user in state.challenge_solved_users
                    ):
                        html = _load_html("home_logged_in.html").replace(
                            "{{USER_LABEL}}", sess_user
                        )
                        self._send_html(200, html)
                    elif sess_user and sess_user in state.require_challenge_for_users:
                        self._send_html(200, _load_html("challenge.html"))
                    else:
                        self._send_html(
                            200,
                            "<html><body><h1>Naukri Guest Homepage</h1>"
                            "<a href='/nlogin/login'>Login</a></body></html>",
                        )
                    return

                if path == "/nlogin/login":
                    login_body = state.custom_login_html or _load_html("login.html")
                    self._send_html(200, login_body)
                    return

                if path == "/myapply/historypage":
                    if not sess_user:
                        self._send_html(200, _load_html("login.html"))
                    else:
                        self._send_html(200, state.applied_jobs_html)
                    return

                if path.startswith("/job-listings-"):
                    job_id = path.removeprefix("/job-listings-").strip("/")
                    if job_id in state.fail_job_ids:
                        self._send_html(500, "<html><body>Server error</body></html>")
                        return
                    html = state.job_pages.get(job_id)
                    if html is None:
                        self._send_html(404, "<html><body>Job not found</body></html>")
                    else:
                        self._send_html(200, html)
                    return

                # Search pages
                if "-jobs" in path:
                    query_params = parse_qs(parsed.query)
                    role_q = (query_params.get("k") or [""])[0].casefold()
                    for key, html in state.search_pages.items():
                        if key.casefold() in role_q or key == "*":
                            self._send_html(200, html)
                            return
                    first_html = next(
                        iter(state.search_pages.values()),
                        "<html><body></body></html>",
                    )
                    self._send_html(200, first_html)
                    return

                self._send_html(404, "<html><body>Not found</body></html>")

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length).decode("utf-8", errors="replace")
                form = parse_qs(raw_body)

                if parsed.path == "/nlogin/login":
                    username = (form.get("username") or [""])[0].strip()
                    password = (form.get("password") or [""])[0]
                    state.login_requests.append(username)

                    expected_pwd = state.valid_passwords.get(username)
                    if expected_pwd is not None and password != expected_pwd:
                        self._send_html(
                            200,
                            "<html><body><div data-testid='login-error'>Invalid credentials</div>"
                            "</body></html>",
                        )
                        return

                    if (
                        username in state.require_challenge_for_users
                        and username not in state.challenge_solved_users
                    ):
                        self._send_html(
                            200,
                            _load_html("challenge.html"),
                            extra_headers={
                                "Set-Cookie": (
                                    f"naukri_sess={username}; Path=/; Max-Age=86400; HttpOnly"
                                )
                            },
                        )
                        return

                    html = _load_html("home_logged_in.html").replace("{{USER_LABEL}}", username)
                    self._send_html(
                        200,
                        html,
                        extra_headers={
                            "Set-Cookie": (
                                f"naukri_sess={username}; Path=/; Max-Age=86400; HttpOnly"
                            )
                        },
                    )
                    return

                if parsed.path == "/challenge/complete":
                    sess_user = self._get_session_user()
                    if sess_user:
                        state.challenge_solved_users.add(sess_user)
                    html = _load_html("home_logged_in.html").replace(
                        "{{USER_LABEL}}", sess_user or "candidate"
                    )
                    self._send_html(200, html)
                    return

                self._send_html(404, "<html><body>Not found</body></html>")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    def __enter__(self) -> MockNaukriServer:
        return self.start()

    def __exit__(self, *_args: Any) -> None:
        self.stop()
