"""Native Windows support tests: OS primitives, PowerShell execution, ConPTY, quoting, paths and web helpers."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path, PureWindowsPath
from unittest import mock

import pytest

from fakes import FakeResponses, call, say
from umivo import cli, gitflow, remotehost, session, snapshots, terminals, tui, workbench
from umivo.runtime import agent as rt
from umivo.runtime import osutil, remote, shellenv


def test_file_lock_blocks_concurrent_acquisition_and_releases(tmp_path):
    lock = tmp_path / "sub" / "test.lock"
    assert not osutil.is_file_locked(lock)
    with osutil.file_lock(lock, exclusive=True, blocking=False):
        assert osutil.is_file_locked(lock)
        with pytest.raises(BlockingIOError):
            with osutil.file_lock(lock, exclusive=True, blocking=False):
                pass
    assert not osutil.is_file_locked(lock)


def test_replace_file_retries_transient_windows_sharing_violation(tmp_path, monkeypatch):
    src = tmp_path / "a.tmp"
    dst = tmp_path / "a.json"
    src.write_bytes(b"new\n")
    dst.write_bytes(b"old\n")
    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    attempts = {"n": 0}
    real_replace = os.replace

    def flaky_replace(a, b):
        attempts["n"] += 1
        if attempts["n"] < 3:
            err = PermissionError("sharing violation")
            err.winerror = 32
            raise err
        return real_replace(a, b)

    monkeypatch.setattr(osutil.os, "replace", flaky_replace)
    monkeypatch.setattr(osutil.time, "sleep", lambda _: None)
    osutil.replace_file(src, dst)
    assert attempts["n"] == 3
    assert dst.read_bytes() == b"new\n"


def test_atomic_write_cleans_up_temp_file_on_failure(tmp_path, monkeypatch):
    target = tmp_path / "out.json"
    monkeypatch.setattr(osutil, "replace_file", mock.Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        osutil.atomic_write_text(target, '{"ok": true}\n')
    assert list(tmp_path.iterdir()) == []


def test_shellenv_windows_core_env_is_case_insensitive_and_deduplicates_set(monkeypatch):
    monkeypatch.setattr(shellenv.os, "name", "nt")
    env = {
        "Path": r"C:\Windows\System32",
        "SystemRoot": r"C:\Windows",
        "ComSpec": r"C:\Windows\System32\cmd.exe",
        "UserProfile": r"C:\Users\alice",
        "OPENAI_API_KEY": "secret",
        "EXTRA": "drop-me",
    }
    filtered = shellenv.filter_env(env, {"inherit": "core", "set": {"PATH": r"C:\Tools"}})
    assert filtered["PATH"] == r"C:\Tools"
    assert "Path" not in filtered
    assert filtered["SystemRoot"] == r"C:\Windows"
    assert filtered["ComSpec"] == r"C:\Windows\System32\cmd.exe"
    assert filtered["UserProfile"] == r"C:\Users\alice"
    assert "OPENAI_API_KEY" not in filtered and "EXTRA" not in filtered


def test_tool_specs_and_environment_stay_posix_on_posix_and_powershell_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "git_root", lambda _: None)  # the host cannot spawn with simulated Windows flags
    monkeypatch.setattr(osutil, "IS_WINDOWS", False)
    posix_spec = rt.tool_specs("alice")[0]
    assert posix_spec["name"] == "bash"
    assert "bash -lc" in posix_spec["description"]
    assert "nohup CMD > LOG 2>&1 &" in posix_spec["description"]
    assert "(commands run in bash -lc)" in session.environment(tmp_path)

    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(osutil, "find_shell", lambda: r"C:\Program Files\PowerShell\7\pwsh.exe")
    win_spec = rt.tool_specs("alice")[0]
    assert win_spec["name"] == "bash"
    assert "PowerShell" in win_spec["description"] and "pwsh" in win_spec["description"]
    assert "(commands run in PowerShell)" in session.environment(tmp_path)


def test_windows_editor_and_mcp_parsing_preserve_backslashes(monkeypatch):
    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(osutil, "resolve_executable", lambda p: p)
    monkeypatch.setenv("EDITOR", r'"C:\Program Files\Neovim\bin\nvim.exe" -u NONE')
    argv = tui.editor_command(r"C:\tmp\msg.md", "hello")
    assert argv == [r"C:\Program Files\Neovim\bin\nvim.exe", "-u", "NONE", "+normal! G$", r"C:\tmp\msg.md"]

    cmd, env = workbench.parse_mcp(r'"C:\Tools\mcp.exe" --root C:\Repo', r'DATA="C:\My Data"')
    assert cmd == [r"C:\Tools\mcp.exe", "--root", r"C:\Repo"]
    assert env == {"DATA": r"C:\My Data"}


def test_refused_here_matches_windows_winerror_10061():
    exc = ConnectionError("Anthropic API connection failed ([WinError 10061] No connection could be made)")
    assert rt.refused_here(exc, "http://127.0.0.1:4000/v1")
    assert not rt.refused_here(exc, "https://api.anthropic.com")


def test_enable_windows_console_reconfigures_stdin_stdout_and_stderr(monkeypatch):
    calls: list[tuple[str, str, str]] = []

    class FakeStream:
        def __init__(self, name: str):
            self.name = name

        def reconfigure(self, *, encoding: str, errors: str) -> None:
            calls.append((self.name, encoding, errors))

    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(sys, "stdin", FakeStream("stdin"))
    monkeypatch.setattr(sys, "stdout", FakeStream("stdout"))
    monkeypatch.setattr(sys, "stderr", FakeStream("stderr"))
    if not hasattr(osutil, "_kernel32"):
        monkeypatch.setattr(osutil, "_kernel32", mock.Mock(GetStdHandle=mock.Mock(return_value=0)), raising=False)
        monkeypatch.setattr(osutil, "_STD_OUTPUT_HANDLE", 0xFFFFFFF5, raising=False)
        monkeypatch.setattr(osutil, "_STD_ERROR_HANDLE", 0xFFFFFFF4, raising=False)
    else:
        monkeypatch.setattr(osutil._kernel32, "GetStdHandle", mock.Mock(return_value=0))
    osutil.enable_windows_console()
    assert calls == [
        ("stdin", "utf-8", "replace"),
        ("stdout", "utf-8", "replace"),
        ("stderr", "utf-8", "replace"),
    ]


def test_prepare_shell_command_measures_escaped_utf16_length_and_writes_utf8_bom(monkeypatch):
    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(osutil, "find_shell", lambda: r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
    # 17,000 double quotes are < 20,000 raw chars, but list2cmdline escapes each quote so argv exceeds 32,767 UTF-16.
    cmd = 'Write-Output "héllo 世界" # ' + ('"' * 17000)
    argv, script_path = osutil.prepare_shell_command(cmd)
    try:
        assert script_path is not None and script_path.is_file()
        assert "-File" in argv and str(script_path) in argv
        raw = script_path.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf")
        assert "héllo 世界" in raw.decode("utf-8-sig")
    finally:
        if script_path is not None:
            script_path.unlink(missing_ok=True)

    # Trailing PowerShell backtick gets a blank line so $_fh_ok is not merged; lone surrogates do not crash.
    argv_bt, sp_bt = osutil.prepare_shell_command("Write-Output 'hi' `\udce2`")
    assert sp_bt is None
    assert "-ExecutionPolicy" in argv_bt and argv_bt[argv_bt.index("-ExecutionPolicy") + 1] == "Bypass"
    assert "\n\n$_fh_ok = $?" in argv_bt[-1]

    # Long command with lone surrogate writes valid UTF-8-BOM .ps1 without crashing.
    argv_sur, sp_sur = osutil.prepare_shell_command("Write-Output '\udce2' # " + ('"' * 17000))
    try:
        assert sp_sur is not None and sp_sur.is_file()
        assert sp_sur.read_bytes().startswith(b"\xef\xbb\xbf")
    finally:
        if sp_sur is not None:
            sp_sur.unlink(missing_ok=True)


@pytest.mark.parametrize("raw", [r"C:\Users\User\project", "c:/Users/User/project", "C:", "C:project",
                                 r"\\server\share\project", r"\\?\C:\project"])
def test_windows_paths_are_not_ssh_locations(raw, monkeypatch):
    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    assert not remotehost.is_remote(raw)
    assert not remotehost.is_remote(PureWindowsPath(raw))
    assert remotehost.is_remote("devbox:/srv/project")
    assert remotehost.is_remote("me@c:/srv/project")


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
def test_background_git_checks_use_no_console_on_windows(tmp_path, monkeypatch, windows):
    monkeypatch.setattr(osutil, "IS_WINDOWS", windows)
    no_window = 0x08000000
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", no_window, raising=False)

    def git_result(args, **kwargs):
        out = str(tmp_path) + "\n" if args[-2:] == ["rev-parse", "--show-toplevel"] else ""
        return subprocess.CompletedProcess(args, 0, out, "")

    run = mock.Mock(side_effect=git_result)
    monkeypatch.setattr(subprocess, "run", run)
    ssh = mock.Mock(side_effect=AssertionError("a local project must not start SSH"))
    monkeypatch.setattr(remotehost, "run", ssh)
    cwd = PureWindowsPath(r"C:\Users\User\project") if windows else tmp_path

    assert session.git_root(cwd) == tmp_path.resolve()  # overview poll
    assert gitflow.summary(cwd, pr=False)["repo"]  # focus refresh
    ssh.assert_not_called()
    assert run.call_count > 2
    for call in run.call_args_list:
        if windows:
            assert call.kwargs["creationflags"] & no_window
        else:
            assert "creationflags" not in call.kwargs


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
def test_background_ssh_starts_without_a_windows_console(monkeypatch, windows):
    monkeypatch.setattr(osutil, "IS_WINDOWS", windows)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(remotehost, "_login_paths", {"devbox": "/bin"})
    monkeypatch.setattr(remote, "control_dir", lambda: None)
    spawn = mock.Mock(side_effect=FileNotFoundError)
    monkeypatch.setattr(subprocess, "Popen", spawn)

    attempts = (
        lambda: remotehost.call("devbox", "pwd"),
        lambda: remotehost.run("devbox", "/srv/project", ["git", "status"]),
        lambda: remote.run_fixed("devbox", "pwd"),
        lambda: remote.read_file("devbox", ".umivo/test.txt", 1024),
        lambda: remote.Command("devbox", "/srv/project", "pwd", lambda data: None),
    )
    for attempt in attempts:
        with pytest.raises(remote.RemoteError, match="ssh is not installed"):
            attempt()
    assert spawn.call_count == len(attempts)
    for launch in spawn.call_args_list:
        if windows:
            assert launch.kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
        else:
            assert launch.kwargs["start_new_session"] is True
            assert "creationflags" not in launch.kwargs


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows console test")
def test_captured_background_process_has_no_windows_console():
    out = subprocess.run(
        [sys.executable, "-c", "import ctypes; print(ctypes.windll.kernel32.GetConsoleCP())"],
        capture_output=True, text=True, timeout=5, check=True, **osutil.no_console_kwargs(),
    )
    assert out.stdout.strip() == "0"


def test_kill_process_tree_falls_back_to_taskkill_when_job_not_assigned(monkeypatch):
    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(osutil, "_assigned_jobs", set())
    fake_k32 = mock.Mock()
    monkeypatch.setattr(osutil, "_kernel32", fake_k32, raising=False)
    fake_run = mock.Mock()
    monkeypatch.setattr(osutil.subprocess, "run", fake_run)
    monkeypatch.setattr(osutil.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    proc = mock.Mock(pid=4321)

    osutil.kill_process_tree(proc, job=9999)
    fake_k32.TerminateJobObject.assert_not_called()
    assert fake_run.call_args.args[0] == ["taskkill", "/F", "/T", "/PID", "4321"]
    proc.kill.assert_called_once()


def test_kill_process_tree_posix_pid_and_windows_job_lock(monkeypatch):
    # POSIX kill_process_tree supports pid without proc
    monkeypatch.setattr(osutil, "IS_WINDOWS", False)
    seen: list[tuple[int, int]] = []
    monkeypatch.setattr(osutil.os, "killpg", lambda p, s: seen.append((p, s)))
    osutil.kill_process_tree(None, pid=7777, graceful=True)
    assert seen == [(7777, osutil.signal.SIGTERM)]

    # Win32 TerminateJobObject and CloseHandle both execute while holding _assigned_jobs_lock
    monkeypatch.setattr(osutil, "IS_WINDOWS", True)
    monkeypatch.setattr(osutil, "_assigned_jobs", {5555})
    lock_states: list[tuple[str, bool]] = []

    class FakeK32:
        def TerminateJobObject(self, job, code):
            lock_states.append(("term", osutil._assigned_jobs_lock.locked()))
            return 1

        def CloseHandle(self, job):
            lock_states.append(("close", osutil._assigned_jobs_lock.locked()))
            return 1

    monkeypatch.setattr(osutil, "_kernel32", FakeK32(), raising=False)
    osutil.kill_process_tree(None, job=5555, pid=4321)
    osutil.close_process_job(5555)
    assert lock_states == [("term", True), ("close", True)]
    assert 5555 not in osutil._assigned_jobs


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows Win32 clipboard test")
def test_windows_win32_copy_sets_unicode_clipboard_with_owner_window():
    import ctypes
    from ctypes import wintypes

    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32.OpenClipboard.argtypes = [wintypes.HWND]
    u32.OpenClipboard.restype = wintypes.BOOL
    u32.GetClipboardData.argtypes = [wintypes.UINT]
    u32.GetClipboardData.restype = wintypes.HANDLE
    u32.CloseClipboard.argtypes = []
    u32.CloseClipboard.restype = wintypes.BOOL
    k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalLock.restype = wintypes.LPVOID
    k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalUnlock.restype = wintypes.BOOL

    def read_clipboard() -> str | None:
        if not u32.OpenClipboard(None):
            return None
        try:
            handle = u32.GetClipboardData(13)  # CF_UNICODETEXT
            if not handle:
                return None
            ptr = k32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                k32.GlobalUnlock(handle)
        finally:
            u32.CloseClipboard()

    previous = read_clipboard()
    marker = "umivo-win32-clip-héllo-世界"
    try:
        assert tui._win32_copy(marker) is True
        assert read_clipboard() == marker
    finally:
        if previous is not None:
            tui._win32_copy(previous)


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows PowerShell & Job Object tests")
def test_windows_powershell_utf8_exit_codes_crlf_and_long_script(tmp_path, isolated_home):
    srv = FakeResponses([
        [call("bash", 1, command='Write-Output "héllo 世界"')],
        [call("bash", 2, command=f'& {osutil.quote_shell_arg(sys.executable)} -c "import sys; sys.exit(42)"')],
        [call("bash", 3, command="Write-Output 'ok' # " + ("x" * 21000))],
        [say("all done")],
    ])
    try:
        d = session.create(tmp_path, interactive=False, overrides={"api_base": srv.url})
        (d / "task.md").write_text("check\n", encoding="utf-8")
        a = rt.Agent(d)
        a.log_to_stderr = False
        assert a.run() == 0
        outs = [it["output"] for it in a.items if it.get("type") == "function_call_output"]
        assert "héllo 世界" in outs[0] and "\r" not in outs[0] and "[exit 0," in outs[0]
        assert "[exit 42," in outs[1]
        assert "ok" in outs[2] and "[exit 0," in outs[2]
    finally:
        srv.close()


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows Job Object tree kill test")
def test_windows_timeout_kills_descendant_process_tree(tmp_path, isolated_home):
    pid_file = tmp_path / "child.pid"
    py = osutil.quote_shell_arg(sys.executable)
    child_code = (
        f"import os, subprocess, sys, time; "
        f"c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        f"open({str(pid_file)!r}, 'w').write(str(c.pid)); "
        f"time.sleep(30)"
    )
    srv = FakeResponses([
        [call("bash", 1, command=f"& {py} -c {osutil.quote_shell_arg(child_code)}", timeout_s=2)],
        [say("timed out cleanly")],
    ])
    try:
        d = session.create(tmp_path, interactive=False, overrides={"api_base": srv.url})
        (d / "task.md").write_text("timeout\n", encoding="utf-8")
        a = rt.Agent(d)
        a.log_to_stderr = False
        assert a.run() == 0
        outs = [it["output"] for it in a.items if it.get("type") == "function_call_output"]
        assert "[killed after 2s timeout]" in outs[0]
        assert pid_file.is_file()
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        # Verify the grandchild process was terminated by the Job Object, not orphaned.
        check = subprocess.run(["tasklist", "/FI", f"PID eq {child_pid}", "/NH"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert str(child_pid) not in check.stdout
    finally:
        srv.close()


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows ConPTY test")
def test_windows_conpty_integrated_terminal_io_resize_interrupt_and_close(tmp_path):
    term = terminals.Terminal(tmp_path, "owner-1")
    try:
        # Build markers dynamically so echoed input alone cannot satisfy the assertions.
        term.write("Write-Output ('WIN_CONPTY_' + 'HELLO')\r")
        end = time.time() + 12
        while time.time() < end and "WIN_CONPTY_HELLO" not in term.read()["output"]:
            time.sleep(0.05)
        assert "WIN_CONPTY_HELLO" in term.read()["output"]
        term.resize(36, 110)
        term.write("Start-Sleep -Seconds 30\r")
        time.sleep(0.4)
        term.write("\x03")
        time.sleep(0.2)
        term.write("Write-Output ('WIN_CONPTY_' + 'AFTER_CTRLC')\r")
        end = time.time() + 12
        while time.time() < end and "WIN_CONPTY_AFTER_CTRLC" not in term.read()["output"]:
            time.sleep(0.05)
        assert "WIN_CONPTY_AFTER_CTRLC" in term.read()["output"]
    finally:
        term.close()
    assert term.read()["exit"] is not None


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows ConPTY close drain test")
def test_windows_conpty_close_drains_unread_output_without_hanging(tmp_path):
    from umivo import winpty

    proc = winpty.ConPtyProcess(
        [osutil.find_shell(), "-NoLogo", "-NoProfile", "-Command", "1..200 | ForEach-Object { 'line-' + $_ }"],
        tmp_path,
        os.environ,
    )
    time.sleep(0.4)
    start = time.monotonic()
    # Close without ever calling proc.read(); close() must drain out_read so ClosePseudoConsole cannot deadlock.
    proc.close()
    assert time.monotonic() - start < 5.0


@pytest.mark.skipif(not osutil.IS_WINDOWS, reason="Native Windows doctor and drive root test")
def test_windows_doctor_and_drive_root_snapshot_guard(tmp_path, isolated_home, capsys, monkeypatch):
    # Drive root must disable snapshots on Windows just like '/' on POSIX.
    drive_root = Path(tmp_path.anchor)
    snaps = snapshots.Snapshots(tmp_path / "sess", drive_root)
    assert snaps.disabled is not None

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    (isolated_home / "auth.json").parent.mkdir(parents=True, exist_ok=True)
    (isolated_home / "auth.json").write_text("{}", encoding="utf-8")
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "Windows ACL not verified" in out and "clipboard=windows" in out


def test_web_path_helpers_handle_windows_and_posix_paths():
    root = Path(__file__).resolve().parents[1]
    script = f"""
const fs = require('node:fs');
const vm = require('node:vm');
const appSrc = fs.readFileSync({str(root / 'src/umivo/web/app.js')!r}, 'utf8');
const mdSrc = fs.readFileSync({str(root / 'src/umivo/web/md.js')!r}, 'utf8');
const helpers = appSrc.slice(appSrc.indexOf('const isWinPath ='), appSrc.indexOf('const plural ='));
const baseNameBlock = appSrc.slice(appSrc.indexOf('const baseName ='), appSrc.indexOf('// "none" is thinking off'));
const langOfBlock = mdSrc.slice(mdSrc.indexOf('const EXT_LANG ='), mdSrc.indexOf('function diffHtml'));
const ctx = {{ view: {{ overview: {{ home: 'C:\\\\Users\\\\Alice' }} }} }};
const exportsLine = 'globalThis.exports = {{'
  + ' isWinPath, pathSep, joinPath, normPath, pathInside, short, baseName, langOf }};';
vm.runInNewContext(helpers + '\\n' + baseNameBlock + '\\n' + langOfBlock + '\\n' + exportsLine, ctx);
const e = ctx.exports;
const assert = require('node:assert/strict');
assert.equal(e.baseName('C:\\\\Users\\\\Alice\\\\repo'), 'repo');
assert.equal(e.baseName('/Users/alice/repo'), 'repo');
assert.equal(e.baseName('/repo/back\\\\slash.py'), 'back\\\\slash.py');
assert.equal(e.normPath('/repo/back\\\\slash.py'), '/repo/back\\\\slash.py');
assert.equal(e.joinPath('/repo', 'back\\\\slash.py'), '/repo/back\\\\slash.py');
assert.equal(e.pathSep('/repo/back\\\\slash.py'), '/');
assert.equal(e.pathSep('\\\\\\\\server\\\\share'), '\\\\');
assert.equal(e.short('c:\\\\users\\\\alice\\\\repo'), '~\\\\repo');
assert.equal(e.short('C:\\\\Users\\\\AliceTwo\\\\repo'), 'C:\\\\Users\\\\AliceTwo\\\\repo');
assert.equal(e.joinPath('C:\\\\repo', 'src/a.py'), 'C:\\\\repo\\\\src\\\\a.py');
assert.equal(e.joinPath('C:\\\\'), 'C:\\\\');
assert.equal(e.joinPath('/repo', 'src/a.py'), '/repo/src/a.py');
assert.equal(e.pathInside('c:\\\\users\\\\alice\\\\skills\\\\foo\\\\SKILL.md', 'C:\\\\Users\\\\Alice\\\\skills'), true);
assert.equal(e.pathInside('C:\\\\Users\\\\Alice\\\\skills2\\\\foo', 'C:\\\\Users\\\\Alice\\\\skills'), false);
assert.equal(e.pathInside('/repo/back\\\\slash.py', '/repo'), true);
assert.equal(e.langOf('C:\\\\repo\\\\src\\\\main.py'), 'py');
console.log('WEB_PATH_HELPERS_OK');
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert "WEB_PATH_HELPERS_OK" in res.stdout
