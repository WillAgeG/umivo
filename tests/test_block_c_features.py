"""Regression tests for Block C features (#118, #397, #452, #329) and their interactions in Umivo."""
from __future__ import annotations

import io
import re
import subprocess

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.data_structures import Point, Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout import Layout
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.console import Console
from rich.text import Text

from test_server import Client
from test_tui_fixes import Sized
from umivo import inputs, server, session, tui, ui


# --- #118: Terminal drag selection after wide characters, combining marks & scroll indicator ------------------
@pytest.mark.parametrize(("start", "move", "end", "expected"), [
    ((5, 0), (6, 0), (7, 0), "ABC"),
    ((7, 0), (6, 0), (5, 0), "ABC"),
    ((1, 0), None, (3, 0), "中文"),
    ((5, 0), None, (20, 0), "ABC尾"),
    ((0, 2), None, (1, 2), "e\u0301x"),
    ((6, 0), None, (0, 2), "BC尾\n\ne\u0301"),
    ((0, 1), None, (1, 2), "\ne\u0301x"),
])
def test_log_mouse_uses_rendered_positions(start, move, end, expected):
    log = tui.ScreenLog()
    log.write("中文 ABC尾\n\ne\u0301x")
    copied = []
    log.on_copy = copied.append
    with create_pipe_input() as pipe:
        app = Application(layout=Layout(log.window()), input=pipe, output=Sized(30, 5), full_screen=True)
        with set_app(app):
            app.renderer.render(app, app.layout)

            def mouse(kind, position):
                x, y = position
                handler = app.renderer.mouse_handlers.mouse_handlers[y][x]
                handler(tui.MouseEvent(Point(x, y), kind, tui.MouseButton.LEFT, frozenset()))

            mouse(tui.MouseEventType.MOUSE_DOWN, start)
            if move:
                mouse(tui.MouseEventType.MOUSE_MOVE, move)
            mouse(tui.MouseEventType.MOUSE_UP, end)
            assert copied == [expected]
            marked = ["".join(t for st, t in row if " reverse" in st and st != tui.LINK_FRAGMENT) for row in log.view(5)]
            assert "".join(marked) == expected.replace("\n", "")


def test_click_double_click_search_and_drag_across_wide_text_and_osc8_link():
    log = tui.ScreenLog()
    c = Console(file=log, force_terminal=True, color_system="truecolor", width=60)
    c.print(ui.Md("中文 [docs](https://example.test/docs) word", hyperlinks=True))
    log.view(5)
    copied = []
    log.on_copy = copied.append
    plain = log.plain(0)
    assert "中文 docs (https://example.test/docs) word" in plain
    word_at = plain.index("word")
    log.press(0, word_at)
    log.release(0, word_at)
    assert copied == []
    log.press(0, word_at)
    log.release(0, word_at)
    assert copied == ["word"]
    assert log.search("WORD") == (1, 1)
    assert "".join(t for st, t in log.view(5)[0] if "class:search.current" in st and st != tui.LINK_FRAGMENT) == "word"


def test_drag_ending_on_scroll_indicator_stops_at_last_visible_text():
    log = tui.ScreenLog()
    log.write("zero\none\ntwo\nthree\nfour")
    log.scroll(1)
    log.view(3)    # one, two, then the indicator covering three
    log.press(0, 0)
    log.release(2, 8)
    assert log.selected() == "one\ntwo"


# --- #397: Wide Markdown tables list full link URLs intact below the table ------------------------------------
def test_wide_markdown_table_keeps_full_link_urls_intact_in_narrow_terminal():
    url_py = "https://docs.python.org/3/library/index.html"
    url_rich = "https://rich.readthedocs.io/en/stable/markdown.html"
    table = (
        "| Tool | Docs | Notes | Extra |\n"
        "| --- | --- | --- | --- |\n"
        f"| Python | [Python docs]({url_py}) | Standard library reference | Core |\n"
        f"| Rich | [Rich docs]({url_rich}) | Terminal formatting | Also [Python]({url_py}) |\n"
    )
    log = tui.ScreenLog()
    c = Console(file=log, force_terminal=True, width=60)
    c.print(ui.Md(table))
    lines = [log.plain(n).rstrip() for n, line in enumerate(log.lines) if line.strip()]
    joined = "\n".join(lines)
    assert "https://…" not in joined and "…" not in joined
    assert any(url_py in line and "│" not in line for line in lines)
    assert any(url_rich in line and "│" not in line for line in lines)
    assert sum(url_py in line for line in lines) == 1
    assert "Python docs" in joined and "Rich docs" in joined


# --- #452: Keep wrapped web links clickable in TUI (including tables + validation + repaint) ------------------
@pytest.mark.parametrize("kind", ["bare", "label", "table"])
def test_wrapped_web_links_keep_the_full_target_after_resize(kind, monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")
    url = "https://example.test/docs/" + "long-section/" * 5 + "reference?mode=all#details"
    label = url if kind == "bare" else "Documentation " * 5 + "reference"
    log = tui.ScreenLog()
    c = Console(file=log, force_terminal=True, color_system="truecolor", width=35)
    renderer = ui.Renderer(c)
    renderer.logc = tui.LogConsole(c, log)
    markdown = url if kind == "bare" else f"[{label}]({url})"
    if kind == "table":
        markdown = f"| Link | Note |\n|---|---|\n| {markdown} | unlinked |"
    else:
        markdown += " unlinked"
    renderer.reply(markdown)

    stream = io.StringIO()
    width = 35
    output = Vt100_Output(stream, lambda: Size(rows=20, columns=width), term="xterm-256color")
    with create_pipe_input() as inp:
        app = Application(layout=Layout(log.window()), full_screen=True, output=output, input=inp)
        tui.hold_screen(app)
        for width in (35, 48):
            stream.seek(0)
            stream.truncate()
            app.renderer.render(app, app.layout)
            data = stream.getvalue()
            runs = re.findall(re.escape(tui.LINK_OSC) + r";([^\x1b]+)\x1b\\(.*?)" + re.escape(tui.LINK_END), data)
            assert len(runs) >= 2
            assert all(target == url and "unlinked" not in text and "│" not in text for target, text in runs)
            linked = "".join(re.sub(r"\x1b\[[0-9;]*m", "", text) for _, text in runs)
            expected = url if kind == "bare" else f"{label} ({url})"
            if kind != "table":
                assert linked.replace(" ", "") == expected.replace(" ", "")
            else:
                assert "Documentation" in "".join(log.plain(n) for n in range(log._count()))
            assert all("\x1b" not in log.plain(n) for n in range(log._count()))


def test_only_validated_web_links_survive_in_the_screen_log():
    log = tui.ScreenLog()
    c = Console(file=log, force_terminal=True, color_system="truecolor", width=80)
    c.print(ui.Md("[local](file:///example) and [web](https://example.test/a)", hyperlinks=True))
    c.print("[link=ftp://example.test]ftp[/link]")
    assert log.plain(0).strip() == "local (file:///example) and web (https://example.test/a)" or \
           log.plain(0).strip() == "[local](file:///example) and web (https://example.test/a)"
    assert log.plain(1).strip() == "ftp"
    assert [text for st, text in log._parse(log.lines[1]) if st == tui.LINK_FRAGMENT] == [tui.LINK_END]
    assert tui.LINK_OSC + ";file:" not in log.lines[0]
    assert not tui.web_link("https://example.test/a\x9c")


def test_log_repaints_when_a_link_target_changes_without_changing_its_text():
    log = tui.ScreenLog()
    c = Console(file=log, force_terminal=True, color_system="truecolor", width=42)
    stream = io.StringIO()
    output = Vt100_Output(stream, lambda: Size(rows=10, columns=42), term="xterm-256color")
    with create_pipe_input() as inp:
        app = Application(layout=Layout(log.window()), full_screen=True, output=output, input=inp)
        tui.hold_screen(app)
        for host in ("old", "new"):
            log.splice(0, "")
            c.print(Text("same label", style=f"link https://{host}.example.test"))
            stream.seek(0)
            stream.truncate()
            app.renderer.render(app, app.layout)
            data = stream.getvalue()
            assert f"{tui.LINK_OSC};https://{host}.example.test\x1b\\" in data
            assert tui.LINK_END in data
        log.sel = ((0, 0), (0, 10))
        assert log.selected() == "same label"


# --- #329: Support Windows project paths in WSL web interface (with Cloud sandbox guard) ----------------------
@pytest.fixture
def wsl_folder(tmp_path, monkeypatch):
    path = tmp_path / "mounted drive" / "中文 项目"
    path.mkdir(parents=True)
    calls: list[str] = []
    run = subprocess.run

    def convert(args, **kwargs):
        if args[0] != "wslpath":
            return run(args, **kwargs)
        assert args[:3] == ["wslpath", "-a", "-u"] and len(args) == 4
        assert kwargs == {"capture_output": True, "text": True, "timeout": 2}
        calls.append(args[3])
        return subprocess.CompletedProcess(args, 0, str(path) + "\r\n", "")

    monkeypatch.setattr(inputs.sys, "platform", "linux")
    monkeypatch.setattr(inputs.subprocess, "run", convert)
    return path, calls


def test_windows_project_path_is_added_canonically_and_respects_trust(tmp_path, wsl_folder):
    path, calls = wsl_folder
    raw = r"D:\工作 空间\项目"
    canonical = str(path.resolve())
    client = Client(tmp_path / "root")
    try:
        assert client.request("/api/projects", {"path": raw}) == (200, {"path": canonical})
        assert calls == [raw]
        assert session.load_settings()["web_projects"]["added"] == [canonical]
        for spelling in [f'"{raw}"', "'d:/工作 空间/项目'", canonical]:
            assert client.request("/api/projects", {"path": spelling}) == (200, {"path": canonical})
        assert session.load_settings()["web_projects"]["added"] == [canonical]
        # Adding does not grant trust
        assert session.trust(path) is None
        status, error = client.request("/api/sessions", {"cwd": f'"{raw}"'})
        assert status == 409 and error["code"] == "needs_trust" and error["project"] == canonical
        assert client.request("/api/trust", {"cwd": raw, "trusted": True}) == (200, {"ok": True})
        assert session.trust(path) is True
    finally:
        client.close()


@pytest.mark.parametrize("raw", [
    r"C:\Projects\app",
    "c:/Projects/app",
    "Z:/",
    "C:\\",
    r"D:\工作 空间\中文 项目",
    r"C:\O'Brien\$(draft); & project",
    r"\\wsl$\Ubuntu\home\me\项目",
    r"\\wsl.localhost\Ubuntu\home\me\中文 项目",
    "//wsl.localhost/Ubuntu/home/me/中文 项目",
])
@pytest.mark.parametrize("quote", ["", "'", '"'])
def test_windows_folder_spellings_use_the_converter(tmp_path, wsl_folder, raw, quote):
    path, calls = wsl_folder
    assert server.Hub(tmp_path).folder(quote + raw + quote) == path.resolve()
    assert calls == [raw]


@pytest.mark.parametrize("platform", ["linux", "darwin"])
@pytest.mark.parametrize("raw", ["普通 项目", r"literal\folder", r"C:\Projects\app", "C:/Projects/app"])
def test_existing_literal_project_paths_win_over_conversion(tmp_path, monkeypatch, platform, raw):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / raw
    path.mkdir(parents=True, exist_ok=True)

    def unexpected(*args, **kwargs):
        pytest.fail("existing POSIX names must not be converted")

    monkeypatch.setattr(inputs.sys, "platform", platform)
    monkeypatch.setattr(inputs.subprocess, "run", unexpected)
    assert server.Hub(tmp_path).folder(raw) == path.resolve()


@pytest.mark.parametrize("raw", ["missing", "./missing", "C:relative", r"relative\folder", r"\rooted",
                                 '"C:\\Projects\\app', "'C:/Projects/app\"", '"/missing"'])
def test_non_absolute_windows_inputs_are_not_converted(tmp_path, monkeypatch, raw):
    monkeypatch.chdir(tmp_path)

    def unexpected(*args, **kwargs):
        pytest.fail("only absolute Windows inputs may run wslpath")

    monkeypatch.setattr(inputs.sys, "platform", "linux")
    monkeypatch.setattr(inputs.subprocess, "run", unexpected)
    with pytest.raises(server.ApiError, match="does not exist") as exc:
        server.Hub(tmp_path).folder(raw)
    assert exc.value.status == 400


def test_windows_path_nul_failures_and_cloud_sandbox_guard(tmp_path, monkeypatch):
    # 1. NUL byte returns clean 400 error
    monkeypatch.setattr(inputs.sys, "platform", "linux")
    client = Client(tmp_path / "root")
    try:
        status, error = client.request("/api/projects", {"path": "D:\\bad\0\\folder"})
        assert status == 400 and error["error"].endswith("does not exist.")

        # 2. Cloud mode MUST NEVER run wslpath and MUST enforce 403 sandbox
        sandbox_root = (tmp_path / "cloud_ws").resolve()
        sandbox_root.mkdir()

        def unexpected(*args, **kwargs):
            pytest.fail("Cloud mode must never call wslpath")

        monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
        monkeypatch.setenv("UMIVO_WEB_SANDBOX_ROOT", str(sandbox_root))
        monkeypatch.setattr(inputs.subprocess, "run", unexpected)
        assert inputs.windows_path(r"C:\Projects\app") is None
        with pytest.raises(server.ApiError, match="outside your cloud workspace") as exc:
            server.Hub(sandbox_root).folder(r"C:\Projects\app")
        assert exc.value.status == 403
    finally:
        client.close()


@pytest.mark.parametrize("failure", ["absent", "timeout", "exit", "empty", "relative", "multiline", "nul", "decode"])
def test_unavailable_windows_paths_do_not_crash(tmp_path, monkeypatch, failure):
    raw = r"D:\工作 空间\项目"

    def convert(args, **kwargs):
        if failure == "absent":
            raise FileNotFoundError("wslpath")
        if failure == "timeout":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        if failure == "decode":
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid output")
        output = {"exit": str(tmp_path), "empty": "", "relative": "relative/project",
                  "multiline": str(tmp_path) + "\nextra", "nul": str(tmp_path) + "\0"}[failure]
        return subprocess.CompletedProcess(args, 1 if failure == "exit" else 0, output + "\n", "")

    monkeypatch.setattr(inputs.sys, "platform", "linux")
    monkeypatch.setattr(inputs.subprocess, "run", convert)
    assert inputs.windows_path(raw) is None
