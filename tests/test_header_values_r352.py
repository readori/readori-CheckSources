"""R352: a header value with a character beyond Latin-1 goes out as the App's URLSession sends it, instead of failing the source."""

from __future__ import annotations

import http.server
import threading

import pytest

from validator import net_guard


@pytest.mark.parametrize("value, sent", [
    ("https://a.test/\u2664", "https://a.test/"), ("https://a.test#中文", "https://a.test#"), ("https://a.test/é中", "https://a.test/é"),
    ("https://a.test/\u2664b/c", "https://a.test/"), ("a中 b文c", "a"), ("中a", ""), ("https://a.test/", "https://a.test/"),
])
def test_a_header_value_ends_where_urlsession_ends_it(value: str, sent: str) -> None:  # every row measured on a Mac
    seen: list[str] = []

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.headers.get("Referer", ""))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with net_guard.network_policy_scope(True), net_guard.guarded_session_class()() as session:
            assert session.get(f"http://127.0.0.1:{server.server_port}/", headers={"Referer": value}, timeout=5).status_code == 200
    finally:
        server.shutdown()
        server.server_close()
    assert seen == [sent]
