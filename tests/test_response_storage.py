"""Verify byte budgets and file ownership without opening a socket."""

import io
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from pathlib import Path
from unittest.mock import Mock

import pytest

from urllib_gui.bodies import BodyStore
from urllib_gui.client import UrllibClient, detect_encoding
from urllib_gui.model import AuthSpec, RequestSpec


def test_shared_quota_and_memory_fallback() -> None:
    """Concurrent spools must share one quota while small previews stay available."""
    store = BodyStore(preview=4, per_response=10, total=14)
    assert store.capture(io.BytesIO(b"1234"), None, lambda: False) == (b"1234", None, 4, False)
    assert store.directory is None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda data: store.capture(io.BytesIO(data), None, lambda: False), [b"a" * 18, b"b" * 18])
        )
    assert sorted(result[2] for result in results) == [4, 10]
    for preview, path, kept, truncated in results:
        assert truncated and path and path.read_bytes() == preview[:1] * kept
    assert store.capture(io.BytesIO(b"another"), None, lambda: False) == (b"anot", None, 4, True)
    for _, path, _, _ in results:
        store.release(path)
        assert path and not path.exists()
    store.close()


def test_explicit_download_stages_and_removes_incomplete_files(tmp_path: Path) -> None:
    """Keep the previous file intact after an interrupted or incomplete transfer."""
    store = BodyStore(preview=8, per_response=32, total=32)
    destination = tmp_path / "release.zip"
    destination.write_bytes(b"previous")
    data = b"abc" * 70000
    preview, stage, count, cut = store.capture(io.BytesIO(data), destination, lambda: False)
    assert preview == data[:8] and not cut and stage and stage.read_bytes() == data and count == len(data)
    assert destination.read_bytes() == b"previous" and store.directory is None
    stage.unlink()

    class ShortBody(io.BytesIO):
        """Stream that ends before its declared response length."""

        length = 100

    with pytest.raises(OSError, match="Incomplete"):
        store.capture(ShortBody(b"partial"), destination, lambda: False)
    with pytest.raises(InterruptedError):
        store.capture(io.BytesIO(data), destination, lambda: True)
    assert list(tmp_path.iterdir()) == [destination]


def test_fetch_reads_in_chunks_and_closes_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read bounded chunks and keep the response prefix separate from the full body."""
    client = UrllibClient()
    payload = b"x" * (256 * 1024)

    class Stream(io.BytesIO):
        """File-like response that rejects unbounded reads."""

        status = 200
        reason = "OK"

        def geturl(self) -> str:
            """Return the final test URL."""
            return "https://example.test/data"

        def info(self) -> Message:
            """Supply the binary response headers."""
            headers = Message()
            headers["Content-Type"] = "application/octet-stream"
            return headers

        def read(self, size: int | None = -1) -> bytes:
            assert size is not None and 0 < size <= 65536
            return super().read(size)

    stream = Stream(payload)
    opener = Mock()
    opener.open.return_value = stream
    monkeypatch.setattr(client, "build_opener", lambda spec: opener)
    result = client.fetch(RequestSpec(url=stream.geturl(), headers=[("Accept", "*/*")]))
    assert stream.closed and result.body == payload[: client.bodies.preview]
    assert result.body_path and result.body_path.read_bytes() == payload
    assert result.stored_bytes == len(payload) and not result.truncated
    client.bodies.close()
    assert not result.body_path.exists()


def test_network_settings_and_bom_detection() -> None:
    """Preserve configured auth, proxy, TLS and encoding behavior."""
    client = UrllibClient()
    for proxy in ("", "http://proxy.test:8080"):
        opener = client.build_opener(
            RequestSpec(
                url="https://example.test",
                proxy=proxy,
                cookies_enabled=False,
                follow_redirects=False,
                verify_tls=False,
                auth=AuthSpec("basic", "reader", "secret"),
            )
        )
        assert any(type(handler).__name__ == "NoRedirectHandler" for handler in vars(opener)["handlers"])
    assert detect_encoding(bytes.fromhex("efbbbf"), None) == "utf-8-sig"
    assert detect_encoding(bytes.fromhex("fffe"), None) == "utf-16"
    with pytest.raises(InterruptedError):
        client.fetch(RequestSpec("https://example.test"), cancelled=lambda: True)
