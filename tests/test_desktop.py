"""Exercise the request inspector with real widgets and controlled completions."""

# Widget tests drive existing menu and dialog callbacks.
# pylint: disable=protected-access

from collections.abc import Iterator
from concurrent.futures import Future
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog
from unittest.mock import Mock

import pytest

from urllib_gui.main_window import MainWindow
from urllib_gui.model import AuthSpec, RequestSpec, ResponseRecord
from urllib_gui.ui import BookmarksDialog, CookieJarDialog, HistoryDialog, PreferencesDialog, ScratchpadDialog


@pytest.fixture(name="window")
def desktop_fixture(isolated_desktop: MainWindow, monkeypatch: pytest.MonkeyPatch) -> Iterator[MainWindow]:
    """Control the fetch completions delivered to an isolated desktop."""
    app = isolated_desktop

    def submit(*_args: object) -> Future[ResponseRecord]:
        future: Future[ResponseRecord] = Future()
        future.set_running_or_notify_cancel()
        return future

    monkeypatch.setattr(app.fetch_executor, "submit", submit)
    yield app


def finish(app: MainWindow, url: str = "https://demo.test/report") -> None:
    """Deliver a sample HTTP response and drain the Tk completion queue."""
    future = app.current_tab.future
    assert future is not None
    body = b'<html><title>Release notes</title><p>Package ready</p><a href="/next">Next release</a></html>'
    future.set_result(
        ResponseRecord(
            url, 200, "OK", [("X-Release", "test")], body, 0.25, "utf-8", "text/html", stored_bytes=len(body)
        )
    )
    app.after_cancel(app.poll_id)
    app.poll_fetches()


def test_request_draft_navigation_and_export(window: MainWindow) -> None:
    """Exercise send, navigation and export against the same editable request."""
    app = window
    drawer = app.request_drawer
    form = RequestSpec(
        "https://demo.test/report",
        "PATCH",
        headers=[("Accept", "text/html")],
        body=b" patch \n",
        proxy="",
        auth=AuthSpec("bearer", token="example"),
    )
    drawer.populate_from_spec(form)
    app._toggle_drawer()
    drawer._refresh_preview()
    assert "PATCH /report" in drawer.preview_text.get("1.0", "end")
    app._toggle_drawer()
    first = app.current_tab
    second = app.new_tab()
    assert drawer.url_var.get() == "" and drawer.auth_scheme_var.get() == "None"
    app.notebook.select(first.frame)
    app.on_tab_changed()
    app.copy_request_as_curl()
    assert "PATCH" in app.clipboard_get()
    app.copy_request_as_urllib()
    assert "urllib.request" in app.clipboard_get()
    app.send_request()
    assert first.state.request.proxy == "" and first.state.request.body == form.body
    assert first.state.request.auth == form.auth and first.state.loading
    finish(app)
    assert "200 OK" in app.status_var.get() and "Release notes" in str(app.notebook.tab(first.frame, "text"))
    assert first.headers.item(first.headers.get_children()[0], "values") == ("X-Release", "test")
    for mode, expected in (
        ("Headers", "X-Release"),
        ("Source", "<html>"),
        ("Request", "PATCH"),
        ("Rendered", "Package"),
    ):
        app.view_mode_var.set(mode)
        app.refresh_view()
        assert expected in first.viewer.text.get("1.0", "end")
    app.open_link("https://demo.test/next", False)
    assert first.state.request.method == "GET" and not first.state.request.auth
    app.go_back()
    assert first.state.request.method == "PATCH"
    app.go_forward()
    assert first.state.request.url.endswith("/next")
    app.reload_current_tab()
    assert len(first.state.local_history) == 2
    app.close_current_tab()
    assert app.current_tab is second


def test_background_and_closed_tabs(window: MainWindow, tmp_path: Path) -> None:
    """Ignore stale completions and keep the loading indicator on the visible tab."""
    app = window
    app.open_url("https://one.test")
    first = app.current_tab
    app.open_url("https://two.test", new_tab=True)
    second = app.current_tab
    active_status = app.status_var.get()
    first_fetch = first.future
    assert first_fetch and second.future
    first_fetch.set_exception(OSError("offline"))
    app.after_cancel(app.poll_id)
    app.poll_fetches()
    assert app.status_var.get() == active_status and second.state.loading
    assert first.state.response and first.state.response.error
    app.notebook.select(first.frame)
    app.on_tab_changed()
    assert "offline" in app.status_var.get() and not app.progress.winfo_manager()
    app.notebook.select(second.frame)
    app.on_tab_changed()
    assert "two.test" in app.status_var.get()
    stale = second.future
    app.close_current_tab()
    stage = tmp_path / "pending"
    stage.write_bytes(b"partial")
    stale.set_result(
        ResponseRecord(
            "https://two.test",
            200,
            "OK",
            [],
            b"",
            0.1,
            None,
            None,
            body_path=stage,
            download_target=tmp_path / "destination",
        )
    )
    assert not stage.exists() and not (tmp_path / "destination").exists()
    assert "offline" in app.status_var.get()


def test_explicit_destination_and_replaced_response(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publish a staged download only when its original tab accepts it."""
    app = window
    destination = tmp_path / "download.bin"
    destination.write_bytes(b"old")
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kwargs: str(destination))
    app.url_var.set("https://demo.test/download")
    app.send_to_file()
    stage = tmp_path / "stage"
    stage.write_bytes(b"complete")
    future = app.current_tab.future
    assert future
    future.set_result(
        ResponseRecord(
            app.url_var.get(),
            200,
            "OK",
            [],
            b"comp",
            0.2,
            "utf-8",
            "text/plain",
            stored_bytes=8,
            body_path=stage,
            download_target=destination,
        )
    )
    app.after_cancel(app.poll_id)
    app.poll_fetches()
    assert destination.read_bytes() == b"complete" and not stage.exists()
    assert "saved to download.bin" in app.status_var.get()
    copied = tmp_path / "copy"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kwargs: str(copied))
    app.save_response_body()
    assert copied.read_bytes() == b"complete"
    app.reload_current_tab()
    assert destination.exists()
    finish(app)
    app.save_rendered_text()
    assert "Package ready" in copied.read_text(encoding="utf-8")


def dialog[Dialog](app: MainWindow, kind: type[Dialog]) -> Dialog:
    """Locate the open dialog belonging to this window."""
    return next(child for child in app.winfo_children() if isinstance(child, kind))


def test_preferences_search_and_saved_requests(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Find response text, change appearance and reopen a saved request."""
    app = window
    app.open_url("https://demo.test/report")
    finish(app)
    viewer = app.current_tab.viewer
    app.show_find_bar()
    viewer._find_var.set("release")
    viewer._run_find()
    assert viewer._find_match_count >= 1
    viewer.find_next()
    viewer.find_prev()
    viewer.hide_find_bar()
    app.zoom_in()
    app.zoom_out()
    app.zoom_reset()
    monkeypatch.setattr(simpledialog, "askstring", lambda *args, **kwargs: "utf-8")
    app.show_encoding_override()
    app.show_preferences()
    prefs = dialog(app, PreferencesDialog)
    prefs._theme_var.set("dark")
    prefs._font_size_var.set("14")
    prefs._apply()
    assert app.theme_var.get() == "dark"
    monkeypatch.setattr(simpledialog, "askstring", lambda *args, **kwargs: "Report")
    app.save_request_to_scratchpad()
    app.show_scratchpad()
    pad = dialog(app, ScratchpadDialog)
    pad._tree.selection_set("Report")
    pad._load_selected()
    assert app.current_tab.state.request.url.endswith("/report")
    path = tmp_path / "request.json"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kwargs: str(path))
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **kwargs: str(path))
    app.save_request_to_file()
    app.open_request_from_file()
    assert app.current_tab.state.request.url.endswith("/report")
    path.write_text("bad", encoding="utf-8")
    error = Mock()
    monkeypatch.setattr(messagebox, "showerror", error)
    app.open_request_from_file()
    error.assert_called_once()


def test_history_bookmarks_and_cookies(window: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    """Read and remove stored records through their desktop dialogs."""
    app = window
    app.open_url("https://demo.test/report")
    finish(app)
    monkeypatch.setattr(messagebox, "askyesno", lambda *args, **kwargs: True)
    app.bookmark_current_page()
    app.show_bookmarks_window()
    bookmarks = dialog(app, BookmarksDialog)
    rows = bookmarks._tree.get_children()
    assert len(rows) == 1
    bookmarks._tree.selection_set(rows[0])
    bookmarks._on_select()
    bookmarks._copy_url()
    assert app.clipboard_get() == "https://demo.test/report"
    bookmarks._delete_selected()
    assert not bookmarks._tree.get_children()
    bookmarks.destroy()
    app.show_history_window()
    history = dialog(app, HistoryDialog)
    rows = history._tree.get_children()
    assert len(rows) == 1
    history._tree.selection_set(rows[0])
    history._copy_url()
    assert app.clipboard_get().endswith("/report")
    history._delete_selected()
    assert not history._tree.get_children()
    history.destroy()
    app.show_cookie_jar()
    jar = dialog(app, CookieJarDialog)
    jar._clear_all()
    assert jar._count_var.get() == "0 cookies"
    jar.destroy()


def test_editor_options_survive_hide_and_reset(window: MainWindow) -> None:
    """Keep request options when collapsed and clear credentials between drafts."""
    drawer = window.request_drawer
    drawer.show()
    drawer.headers_editor.apply_preset("JSON API")
    drawer.headers_editor.remove_row(0)
    drawer.method_var.set("PUT")
    drawer.body_editor.body_type_var.set("form-urlencoded")
    drawer.body_editor.text.insert("1.0", "name=hot coffee")
    drawer.auth_scheme_var.set("Basic")
    drawer.auth_username_var.set("test")
    drawer.auth_password_var.set("example")
    drawer.proxy_mode_var.set("Manual")
    drawer.proxy_url_var.set("http://localhost:8181")
    drawer.hide()
    spec = drawer.build_request_spec()
    assert spec.auth == AuthSpec("basic", "test", "example")
    assert spec.body == b"name=hot+coffee"
    assert spec.proxy == "http://localhost:8181"
    drawer.populate_from_spec(RequestSpec("file:///demo", method="CUSTOM", body=bytes([255, 0, 65])))
    assert drawer.auth_password_var.get() == drawer.proxy_url_var.get() == ""
    assert drawer.build_request_spec().body == bytes([255, 0, 65])
    drawer._reset()
    assert drawer.build_request_spec().method == "GET" and drawer.headers_editor.get_headers() == []


def test_bookmark_exchange(window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Round-trip bookmark metadata through the JSON dialogs."""
    app = window
    app.open_url("https://demo.test/report")
    finish(app)
    app.bookmark_current_page()
    app.show_bookmarks_window()
    manager = dialog(app, BookmarksDialog)
    filename = tmp_path / "bookmarks.json"
    monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kw: str(filename))
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **kw: str(filename))
    monkeypatch.setattr(messagebox, "showinfo", Mock())
    manager._export()
    assert "Release notes" in filename.read_text(encoding="utf-8")
    filename.write_text('[{"url":"https://example.test","title":"Ratings","tags":["sample"]},{}]', encoding="utf-8")
    manager._import()
    manager._sort("title")
    assert len(manager._tree.get_children()) == 2
    manager._tree.selection_set("https://example.test")
    manager._open_selected(new_tab=True)
    assert app.current_tab.state.request.url == "https://example.test"


def test_keyboard_send_once(window: MainWindow, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ctrl+Enter in the address field must send a POST exactly once."""
    window.method_var.set("POST")
    window.url_var.set("https://demo.test/publish")
    send = Mock(wraps=window.send_request)
    monkeypatch.setattr(window, "send_request", send)
    window.url_entry.focus_force()
    window.update()
    window.url_entry.event_generate("<Control-Return>")
    window.update()
    send.assert_called_once_with()
    assert window.current_tab.state.request.method == "POST"
