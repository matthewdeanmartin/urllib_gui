"""Desktop fixtures shared by widget and loopback tests."""

import gc
from collections.abc import Iterator
from pathlib import Path

import pytest

from urllib_gui.main_window import MainWindow


@pytest.fixture
def isolated_desktop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[MainWindow]:
    """Finalize the last Tcl interpreter on the GUI thread and isolate saved user data."""
    gc.collect()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    app = MainWindow()
    app.update()
    try:
        yield app
    finally:
        app.destroy()
