"""urllib-based networking client."""

from __future__ import annotations

import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import Future
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any

from urllib_gui.bodies import BodyStore
from urllib_gui.model import RequestSpec, ResponseRecord


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler that leaves 30x responses untouched."""

    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        _ = (req, fp, code, msg, headers, newurl)


class UrllibClient:
    """Small wrapper around urllib opener configuration."""

    def __init__(self) -> None:
        """Initialize client state."""
        self.cookie_jar = CookieJar()
        self.bodies = BodyStore()

    def fetch(
        self, spec: RequestSpec, destination: Path | None = None, cancelled: Callable[[], bool] = lambda: False
    ) -> ResponseRecord:
        """Fetch a resource described by *spec*."""
        if cancelled():
            raise InterruptedError("Request cancelled")
        opener = self.build_opener(spec)
        request = urllib.request.Request(
            spec.normalized_url(),
            data=spec.body,
            method=spec.normalized_method(),
        )
        for name, value in spec.effective_headers():
            request.add_header(name, value)

        start = time.perf_counter()
        try:
            response = opener.open(request, timeout=spec.effective_timeout())
        except urllib.error.HTTPError as error:
            with error:
                return self.record_from_stream(error, start, None, cancelled)
        except urllib.error.URLError as error:
            elapsed = time.perf_counter() - start
            return ResponseRecord(
                final_url=spec.normalized_url(),
                status=None,
                reason=None,
                headers=[],
                body=b"",
                elapsed_seconds=elapsed,
                encoding=None,
                content_type=None,
                error=f"{type(error).__name__}: {error}",
            )

        with response:
            return self.record_from_stream(response, start, destination, cancelled)

    def dispose_result(self, future: Future[ResponseRecord]) -> None:
        if future.cancelled() or future.exception() is not None:
            return
        response = future.result()
        if response.download_target and response.body_path:
            response.body_path.unlink(missing_ok=True)
        else:
            self.bodies.release(response.body_path)

    def build_opener(self, spec: RequestSpec) -> urllib.request.OpenerDirector:
        handlers: list[urllib.request.BaseHandler] = []
        if spec.cookies_enabled:
            handlers.append(urllib.request.HTTPCookieProcessor(self.cookie_jar))
        if spec.proxy == "":
            # Empty string means "no proxy" — bypass all system proxies.
            handlers.append(urllib.request.ProxyHandler({}))
        elif spec.proxy is not None:
            handlers.append(urllib.request.ProxyHandler({"http": spec.proxy, "https": spec.proxy}))
        if not spec.follow_redirects:
            handlers.append(NoRedirectHandler())
        if spec.auth is not None:
            username, password = spec.auth.basic_credentials()
            if username and password:
                password_manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
                password_manager.add_password(None, spec.normalized_url(), username, password)
                handlers.append(urllib.request.HTTPBasicAuthHandler(password_manager))
        handlers.append(urllib.request.HTTPSHandler(context=self.ssl_context(spec)))
        return urllib.request.build_opener(*handlers)

    @staticmethod
    def ssl_context(spec: RequestSpec) -> ssl.SSLContext:
        """Build the TLS context for a request."""
        if spec.verify_tls:
            return ssl.create_default_context()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context

    def record_from_stream(
        self, stream: Any, start: float, destination: Path | None, cancelled: Callable[[], bool]
    ) -> ResponseRecord:
        """Build a response record from a urllib response stream."""
        message = stream.info()
        body, path, kept, truncated = self.bodies.capture(stream, destination, cancelled)
        encoding = detect_encoding(body, message.get_content_charset())
        status = getattr(stream, "status", None)
        reason = getattr(stream, "reason", None)
        return ResponseRecord(
            final_url=stream.geturl(),
            status=status,
            reason=str(reason) if reason is not None else None,
            headers=list(message.items()),
            body=body,
            elapsed_seconds=time.perf_counter() - start,
            body_path=path,
            stored_bytes=kept,
            truncated=truncated,
            download_target=destination,
            encoding=encoding,
            content_type=message.get_content_type(),
        )


def detect_encoding(body: bytes, declared_encoding: str | None) -> str:
    """Guess an encoding using a simple stdlib-friendly fallback sequence."""
    if declared_encoding:
        return declared_encoding
    if body.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if body.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    for candidate in ("utf-8", "latin-1"):
        try:
            body.decode(candidate)
            return candidate
        except UnicodeDecodeError:
            continue
    return "utf-8"
