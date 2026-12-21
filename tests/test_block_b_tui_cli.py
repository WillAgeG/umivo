"""Regression tests for Block B TUI/CLI fixes (#224, #398, #506, #325, #269, #557, #556, #280, #449, #576)."""
from __future__ import annotations

import io
import shutil
import struct
import subprocess
import sys
import threading
import zlib

import pytest
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from fake_providers import FakeChat
from fakes import FakeResponses, call, say
from repl_driver import Driver, wait_until
from umivo import cli, export, inputs, session, tui, ui
from umivo.runtime import auth
from umivo.runtime.agent import image_part

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


# --- #224: Honour --fork in headless -p runs ------------------------------------------------------------------
def test_print_mode_resume_with_fork_runs_in_a_copy(tmp_path, monkeypatch, capsys):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    original = session.create(work, interactive=False, overrides={})
    ran = []

    def fake_headless(d, **kw):
        ran.append(d)
        return 0, "done"

    monkeypatch.setattr(ui, "run_headless", fake_headless)
    assert cli.main(["--resume", original.name, "--fork", "-p", "next step"]) == 0
    assert len(ran) == 1 and ran[0] != original
    assert f"Forked {original.name} into {ran[0].name}." in capsys.readouterr().err
    # Without --fork the resumed session itself is used
    ran.clear()
    assert cli.main(["--resume", original.name, "-p", "next step"]) == 0
    assert ran == [original]


# --- #325: Strip terminal escape sequences and control chars from pasted API keys -----------------------------
@pytest.mark.parametrize("piped", [
    "\x1b[200~\toc_sk_clean\x1b[201~\n",              # bracketed-paste markers
    "\x1b[1moc_sk_clean\x1b[0m\n",                    # ANSI colour codes
    "oc_sk_clean\r\n",                                 # CRLF from pipe
])
def test_a_pasted_key_is_saved_without_terminal_escapes(monkeypatch, piped):
    monkeypatch.setattr(sys, "stdin", io.StringIO(piped))
    assert cli.main(["login", "deepseek"]) == 0
    assert auth.Store().api_keys()["DEEPSEEK_API_KEY"] == "oc_sk_clean"


# --- #269: Honor configured/explicit reasoning effort in `umivo check` ----------------------------------------
@pytest.mark.parametrize("saved,flags,expected", [
    ("none", ["check"], "none"),
    ("medium", ["check"], "high"),
    ("high", ["--effort", "none", "check"], "none"),
    ("high", ["--effort", "high", "check", "--effort", "none"], "none"),
])
def test_check_uses_configured_or_explicit_effort(saved, flags, expected, monkeypatch, capsys):
    monkeypatch.setattr(cli.modelmetadata, "bundled_efforts",
                        lambda: {"127.0.0.1": {"mistral-medium-3.5": "none high"}})
    session.save_setting("provider", "openai-chat")
    session.save_setting("reasoning_effort", saved)
    monkeypatch.setenv("UMIVO_TEST_KEY", "test-key")
    srv = FakeChat([{"tool_calls": [("bash", {"command": "echo umivo-check"})]}, {"content": "ok"}])
    try:
        session.save_setting("api_base", srv.url)
        rc = cli.main(["--provider", "openai-chat", "--api-base", srv.url, "--api-key-env", "UMIVO_TEST_KEY",
                       "--model", "mistral-medium-3.5", *flags])
    finally:
        srv.close()
    assert rc == 0
    assert f"(reasoning effort {expected})" in capsys.readouterr().out
    assert [request["reasoning_effort"] for request in srv.requests] == [expected, expected]


def test_check_rejects_an_unsupported_effort(monkeypatch, capsys):
    monkeypatch.setenv("UMIVO_TEST_KEY", "test-key")
    monkeypatch.setattr(cli.modelmetadata, "bundled_efforts",
                        lambda: {"127.0.0.1": {"mistral-medium-3.5": "none high"}})
    srv = FakeChat([])
    try:
        assert cli.main(["check", "--provider", "openai-chat", "--api-base", srv.url, "--api-key-env",
                         "UMIVO_TEST_KEY", "--model", "mistral-medium-3.5", "--effort", "low"]) == 2
    finally:
        srv.close()
    assert "takes the reasoning effort none, high" in capsys.readouterr().err
    assert srv.requests == []


def test_chatgpt_check_uses_the_selected_models_effort(monkeypatch):
    srv = FakeResponses([[call("bash", 1, command="echo umivo-check")], [say("ok")]])
    try:
        monkeypatch.setitem(cli.runtime.DEFAULT_CONFIG, "api_base", srv.url)
        monkeypatch.setattr(cli.auth.Store, "active", lambda self: {"subject": "tester", "refresh_token": "fake"})
        monkeypatch.setattr(cli.auth.Store, "access_token", lambda self, *args: "fake")
        monkeypatch.setattr(cli.auth, "list_models", lambda *args: [{"slug": cli.CHECK_MODEL}])
        session.save_setting("model_options", {cli.CHECK_MODEL: {"reasoning_effort": "medium"}})
        assert cli.main(["--api-base", srv.url, "check"]) == 0
    finally:
        srv.close()
    assert [r["reasoning"]["effort"] for r in srv.requests[:2]] == ["medium", "medium"]


# --- #280: Ctrl+C during `umivo login` cancels cleanly (exit 130, no traceback) -------------------------------
def test_login_command_ctrl_c_cancels_quietly(monkeypatch, capsys):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(auth, "login", interrupted)
    assert cli.main(["login", "--no-browser"]) == 130
    err = capsys.readouterr().err
    assert "Sign-in cancelled." in err
    assert "Traceback" not in err


# --- #506: copy_to_clipboard silences wl-copy/xclip via DEVNULL (never PIPE) and falls back to OSC 52 ---------
def test_copy_to_clipboard_uses_devnull_and_falls_back_to_osc52(monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(tui.osutil, "IS_WINDOWS", False)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/xclip" if name == "xclip" else None)
    monkeypatch.setattr(subprocess, "run", fake_run)

    written = []

    class FakeOut:
        def write_raw(self, s):
            written.append(s)

        def flush(self):
            pass

    tui.copy_to_clipboard("hello", FakeOut())
    assert len(calls) == 1
    assert calls[0][0] == ["xclip", "-selection", "clipboard"]
    assert calls[0][1]["stdout"] is subprocess.DEVNULL
    assert calls[0][1]["stderr"] is subprocess.DEVNULL
    assert "capture_output" not in calls[0][1]
    assert written and written[0].startswith("\x1b]52;c;")


# --- #557: Keep queued image follow-ups paired with their attachments -----------------------------------------
@pytest.mark.parametrize("during_last_step", [True, False])
def test_queued_image_arrives_once_with_its_message(tmp_path, during_last_step):
    started, release = threading.Event(), threading.Event()
    small_png = b"\x89PNG\r\n\x1a\nqueued"

    def hold(body):
        started.set()
        release.wait(10)
        return [say("first reply")] if during_last_step else [call("bash", 1, command="echo test")]

    srv = FakeResponses([hold, [say("noted")]])
    session.save_setting("api_base", srv.url)
    d = session.create(tmp_path, interactive=True)
    drv = Driver(d, tmp_path)
    try:
        drv.send("first\r")
        assert started.wait(10)
        text = "compare " + drv.app.add_image(small_png, "clipboard")
        drv.send(text + "\r")
        wait_until(lambda: drv.app.queued == [text], timeout=3)
        drv.send("\x1b[A")  # Withdraw with Up and send the same clipboard image again.
        wait_until(lambda: not drv.app.queued and drv.app.prompt.buffer.text == text, timeout=3)
        assert not export.stored_images(d)
        drv.send("\r")
        wait_until(lambda: drv.app.queued == [text], timeout=3)
        release.set()
        drv.wait_idle()
        assert len(srv.requests) == 2 and not drv.app.queued
        users = [item for item in srv.requests[1]["input"] if item.get("role") == "user"]
        assert users[-1]["content"] == [{"type": "input_text", "text": text}, image_part(small_png)]
        assert [path.read_bytes() for path in export.stored_images(d)] == [small_png]
        assert "Images go with a new message" not in drv.out
    finally:
        release.set()
        srv.close()
        drv.quit()


# --- #556: Refresh the welcome banner after /model and /effort switches ---------------------------------------
def test_model_and_effort_refresh_the_existing_banner(tmp_path, monkeypatch):
    log = tui.ScreenLog()
    console = Console(file=log, force_terminal=False, width=100)
    screen = tui.LogConsole(console, log)
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, console=console, pt_output=DummyOutput())
    app.log, app.logc = log, screen
    monkeypatch.setattr(app, "models", lambda: ["gpt-6.1-sol", "gpt-6.3-astra"])
    app.banner()
    app.say("keep this line")
    assert "gpt-6.1-sol" in "\n".join(log.lines)
    app.command("/model gpt-6.3-astra")
    assert "gpt-6.3-astra · high" in "\n".join(log.lines)
    app.command("/effort low")
    for width in (100, 80):
        screen.reflow(width)
        shown = "\n".join(log.lines)
        assert "gpt-6.3-astra · low" in shown and "gpt-6.1-sol" not in shown
        assert shown.count("Umivo  v") == shown.count("keep this line") == 1


# --- #449: Match image paths followed by full-width punctuation -----------------------------------------------
@pytest.mark.parametrize("trailing", [
    ", what is this", "，这是什么", "。", "？", "！", "；下一张", "：说明", "、另一张",
    "（看看）", "）", "「标注」", "」", "『标注』", "』",
])
def test_images_followed_by_fullwidth_punctuation_are_found(tmp_path, trailing):
    path = tmp_path / "shot.png"
    path.write_bytes(PNG)
    images, problems = inputs.find_images(f"look at {path}{trailing}", tmp_path)
    assert [p for p, _ in images] == [path] and problems == []


# --- #576: Paste BMP-only screenshots from WSLg via wl-paste --------------------------------------------------
@pytest.fixture
def wayland_clipboard(monkeypatch):
    offers: dict[str, bytes] = {}

    def run(args, **kwargs):
        if args == ["wl-paste", "--list-types"]:
            return subprocess.CompletedProcess(args, 0, "\n".join(offers))
        assert args[:2] == ["wl-paste", "--type"]
        return subprocess.CompletedProcess(args, 0, offers[args[2]])

    monkeypatch.setattr(inputs.sys, "platform", "linux")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(inputs.shutil, "which", lambda name: name if name == "wl-paste" else None)
    monkeypatch.setattr(inputs.subprocess, "run", run)
    return offers


def test_wayland_clipboard_prefers_png(wayland_clipboard):
    wayland_clipboard.update({"image/bmp": b"unused", "image/png": PNG})
    assert inputs.clipboard_image() == PNG


@pytest.mark.parametrize("bits,height,masks", [(24, 2, b""), (32, -2, b""),
                                               (32, 2, struct.pack("<III", 0xff0000, 0xff00, 0xff))])
def test_wayland_bmp_screenshot(wayland_clipboard, bits, height, masks):
    red, blue = b"\x00\x00\xff\x00", b"\xff\x00\x00\x00"
    offset = 54 + len(masks)
    header = struct.pack("<2sI4xIIiiHHII16x", b"BM", offset + 8, offset, 40, 1, height, 1, bits, 3 if masks else 0, 8)
    wayland_clipboard["image/bmp"] = header + masks + (blue + red if height > 0 else red + blue)
    png = inputs.clipboard_image()
    assert png and png.startswith(PNG[:8])
    assert struct.unpack_from(">IIBB", png, 16) == (1, 2, 8, 2)
    assert zlib.decompress(png[png.index(b"IDAT") + 4:]) == b"\x00\xff\x00\x00\x00\x00\x00\xff"


def test_wayland_rejects_truncated_bmp(wayland_clipboard):
    wayland_clipboard["image/bmp"] = struct.pack("<2sI4xIIiiHH20x", b"BM", 54, 54, 40, 10000, 10000, 1, 32)
    assert inputs.clipboard_image() is None
