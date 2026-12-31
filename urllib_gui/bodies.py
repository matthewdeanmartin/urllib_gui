"""Bounded temporary storage for HTTP response bodies."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from threading import Lock
from typing import BinaryIO


class BodyStore:
    """Share a disk budget across concurrent fetches in one window."""

    def __init__(self, preview: int = 128 * 1024, per_response: int = 8 << 20, total: int = 32 << 20) -> None:
        self.preview = preview
        self.per_response = per_response
        self.total = total
        self.directory: tempfile.TemporaryDirectory[str] | None = None
        self.sizes: dict[Path, int] = {}
        self.lock = Lock()
        self.closed = False

    def append(self, path: Path | None, data: bytes) -> tuple[Path | None, int]:
        """Reserve and write only the part that fits both quotas."""
        with self.lock:
            if self.closed:
                raise InterruptedError("Window closed")
            size = self.sizes[path] if path else 0
            count = min(len(data), self.per_response - size, self.total - sum(self.sizes.values()))
            if count <= 0:
                return path, 0
            if path is None:
                if self.directory is None:
                    self.directory = tempfile.TemporaryDirectory(prefix="urllib-gui-")  # pylint: disable=consider-using-with
                with tempfile.NamedTemporaryFile(dir=self.directory.name, delete=False) as handle:
                    path = Path(handle.name)
                self.sizes[path] = 0
            try:
                with path.open("ab") as output:
                    output.write(data[:count])
            except OSError:
                path.unlink(missing_ok=True)
                self.sizes.pop(path, None)
                raise
            self.sizes[path] += count
            return path, count

    def release(self, path: Path | None) -> None:
        with self.lock:
            if path is not None and path in self.sizes:
                path.unlink(missing_ok=True)
                del self.sizes[path]

    def close(self) -> None:
        with self.lock:
            self.closed = True
            if self.directory:
                self.directory.cleanup()
            self.sizes.clear()

    def capture(
        self, stream: BinaryIO, destination: Path | None, cancelled: Callable[[], bool]
    ) -> tuple[bytes, Path | None, int, bool]:
        """Keep a small preview. An explicit download is staged until accepted by its tab."""
        preview = bytearray()
        path = None
        count = 0
        truncated = False
        expected = getattr(stream, "length", None)
        try:
            with ExitStack() as stack:
                output = None
                if destination is not None:
                    output = stack.enter_context(tempfile.NamedTemporaryFile(dir=destination.parent, delete=False))
                    path = Path(output.name)
                while True:
                    if cancelled():
                        raise InterruptedError("Request cancelled")
                    chunk = stream.read(64 * 1024)
                    if not chunk:
                        if isinstance(expected, int) and count < expected:
                            raise OSError(f"Incomplete response: received {count} of {expected} bytes")
                        break
                    if output is not None:
                        output.write(chunk)
                        count += len(chunk)
                    elif path is not None or len(preview) + len(chunk) > self.preview:
                        data = chunk if path is not None else bytes(preview) + chunk
                        if path is None:
                            count = 0
                        path, written = self.append(path, data)
                        count += written
                        truncated = written < len(data)
                    else:
                        count += len(chunk)
                    preview.extend(chunk[: self.preview - len(preview)])
                    if truncated:
                        break
        except BaseException:
            if destination is not None and path is not None:
                path.unlink(missing_ok=True)
            else:
                self.release(path)
            raise
        # Under a shared quota the memory preview may be longer than a partial disk copy.
        if path is not None and count < len(preview) and destination is None:
            self.release(path)
            path = None
        return bytes(preview), path, max(count, len(preview)), truncated
