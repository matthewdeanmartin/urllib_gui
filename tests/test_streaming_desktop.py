"""Loopback desktop tests for capped previews and a single-request full download."""

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from urllib_gui.bodies import BodyStore
from urllib_gui.main_window import MainWindow

pytestmark = pytest.mark.integration


def test_large_response_replacement_and_explicit_download(tmp_path: Path, isolated_desktop: MainWindow) -> None:
    """Send three real POSTs and verify limits, saved bytes and HTTP error handling."""
    payload = bytes(range(256)) * 600
    requests: list[tuple[str, bytes]] = []

    class Handler(BaseHTTPRequestHandler):
        """Serve a deterministic binary payload on loopback."""

        def do_POST(self) -> None:  # pylint: disable=invalid-name
            """Record the request and serve the requested result."""
            requests.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            body = b"not found" if self.path == "/missing" else payload
            self.send_response(404 if self.path == "/missing" else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # pylint: disable=redefined-builtin
            pass

    def wait(window: MainWindow) -> None:
        deadline = time.monotonic() + 10
        while window.current_tab.state.loading and time.monotonic() < deadline:
            window.update()
            time.sleep(0.005)
        assert not window.current_tab.state.loading

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        app = isolated_desktop
        app.urllib_client.bodies = BodyStore(1024, 70000, 90000)
        try:
            app.url_var.set(f"http://127.0.0.1:{server.server_port}/artifact")
            app.method_var.set("POST")
            app.request_drawer.body_editor.text.insert("1.0", "stable")
            app.send_request()
            wait(app)
            response = app.current_tab.state.response
            assert response and response.body == payload[:1024] and response.truncated
            assert "70,000 bytes retained" in app.status_var.get()
            spool = response.body_path
            assert spool and spool.read_bytes() == payload[:70000]
            destination = tmp_path / "artifact.bin"
            app.send_request(destination)
            assert not spool.exists()
            wait(app)
            assert destination.read_bytes() == payload and requests == [("/artifact", b"stable")] * 2
            app.url_var.set(f"http://127.0.0.1:{server.server_port}/missing")
            app.send_request(destination)
            wait(app)
            assert "404" in app.status_var.get() and destination.read_bytes() == payload
        finally:
            server.shutdown()
            thread.join()


def test_independent_loopback_tabs(isolated_desktop: MainWindow) -> None:
    """A slow background response cannot replace the selected fast response."""
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        """Pause the first request until the second tab displays its response."""

        def do_GET(self) -> None:  # pylint: disable=invalid-name
            """Return different content and headers for the two tabs."""
            if self.path == "/slow":
                release.wait(10)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("X-Path", self.path)
            self.end_headers()
            self.wfile.write(self.path.encode("utf-8"))

        def log_message(self, format: str, *args: object) -> None:  # pylint: disable=redefined-builtin
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        window = isolated_desktop
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            window.open_url(url + "/slow")
            slow = window.current_tab
            window.open_url(url + "/fast", new_tab=True)
            fast = window.current_tab
            deadline = time.monotonic() + 5
            while fast.state.loading and time.monotonic() < deadline:
                window.update()
                time.sleep(0.005)
            assert fast.state.response and fast.state.response.body == b"/fast" and slow.state.loading
            status = window.status_var.get()
            release.set()
            deadline = time.monotonic() + 5
            while slow.state.loading and time.monotonic() < deadline:
                window.update()
                time.sleep(0.005)
            assert slow.state.response and slow.state.response.body == b"/slow"
            assert window.status_var.get() == status and window.url_var.get() == url + "/fast"
            assert fast.viewer.text.get("1.0", "end-1c") == "/fast"
        finally:
            release.set()
            server.shutdown()
            thread.join()
