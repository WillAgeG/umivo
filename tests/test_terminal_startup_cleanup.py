"""An unsuccessful PTY setup must not consume a pair of file descriptors."""
from __future__ import annotations

import os

import pytest

from umivo import terminals


@pytest.mark.skipif(os.name == "nt", reason="POSIX openpty/fcntl descriptor cleanup test")
@pytest.mark.parametrize("step", ["blocking", "size"])
def test_failed_terminal_setup_closes_both_pty_descriptors(tmp_path, monkeypatch, step):
    import fcntl
    closed = []
    monkeypatch.setattr(terminals.os, "openpty", lambda: (101, 102))
    monkeypatch.setattr(terminals.os, "close", closed.append)

    def fail(*args):
        raise OSError("cannot configure PTY")

    monkeypatch.setattr(terminals.os, "set_blocking", fail if step == "blocking" else lambda *args: None)
    monkeypatch.setattr(fcntl, "ioctl", fail)
    with pytest.raises(OSError, match="cannot configure PTY"):
        terminals.Terminal(tmp_path, "session")
    assert sorted(closed) == [101, 102]


@pytest.mark.skipif(os.name == "nt", reason="POSIX FD lifecycle tests")
def test_fd_close_waits_for_borrow_and_handles_exited_process_cleanly(monkeypatch):
    import subprocess
    import threading
    import time

    events = []
    monkeypatch.setattr(terminals.os, "close", lambda fd: events.append(("close", fd)))

    term = terminals.Terminal.__new__(terminals.Terminal)
    term.id = "t1"
    term.owner = "s1"
    term.cwd = "/tmp"
    term.name = ""
    term.lock = threading.Lock()
    term._fd_cond = threading.Condition(threading.Lock())
    term._fd_closing = False
    term._fd_users = 0
    term.output = ""
    term.offset = 0
    term.started = 0.0
    term._conpty = None
    term.fd = 777

    class _FakeProc:
        pid = 999999

        def poll(self):
            return None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired("sh", timeout or 0)

        def kill(self):
            events.append(("kill", self.pid))

    term.process = _FakeProc()

    # _close_fd must wait until active _borrow_fd finishes before calling os.close
    entered = threading.Event()
    release = threading.Event()

    def _borrower():
        with term._borrow_fd() as fd:
            events.append(("borrowed", fd))
            entered.set()
            release.wait(timeout=2.0)
            events.append(("releasing", fd))

    t1 = threading.Thread(target=_borrower)
    t1.start()
    assert entered.wait(timeout=2.0)

    t2 = threading.Thread(target=term._close_fd)
    t2.start()
    time.sleep(0.05)
    assert ("close", 777) not in events
    release.set()
    t1.join(timeout=2.0)
    t2.join(timeout=2.0)

    assert term.fd == -1
    assert events == [("borrowed", 777), ("releasing", 777), ("close", 777)]

    # Post-close write fails cleanly with ValueError; resize is a safe no-op
    with pytest.raises(ValueError, match="closed"):
        term.write("ls\n")
    term.resize(24, 80)

    # close() handles ProcessLookupError + TimeoutExpired without raising
    monkeypatch.setattr(terminals.os, "killpg", lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError()))
    term.close()
    assert ("kill", 999999) in events


@pytest.mark.skipif(os.name == "nt", reason="POSIX live PTY test")
def test_live_posix_terminal_roundtrip(tmp_path):
    import time

    term = terminals.Terminal(tmp_path, "owner-1")
    try:
        term.resize(25, 90)
        term.write("echo UMIVO_PTY_OK\n")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if "UMIVO_PTY_OK" in term.read()["output"]:
                break
            time.sleep(0.05)
        assert "UMIVO_PTY_OK" in term.read()["output"]
    finally:
        term.close()


def test_winpty_env_block_handles_empty_and_nul():
    from umivo import winpty

    empty = bytes(winpty._env_block({}))
    assert empty.startswith(b"\x00\x00\x00\x00")
    cleaned = bytes(winpty._env_block({"A": "1", "BAD\x00KEY": "x", "B": "2\x003", "": "nope"}))
    decoded = cleaned.decode("utf-16-le")
    assert "A=1\x00" in decoded
    assert "BAD" not in decoded
    assert "B=" not in decoded
