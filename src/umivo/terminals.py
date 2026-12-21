"""User-operated PTYs. They do not send commands or output to the agent."""
from __future__ import annotations

import codecs
import contextlib
import os
import select
import signal
import struct
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

from umivo.runtime import osutil


class Terminal:
    def __init__(self, cwd: Path, owner: str) -> None:
        self.id, self.owner, self.cwd, self.name = uuid.uuid4().hex, owner, str(cwd), ""
        self.lock = threading.Lock()
        self._fd_cond = threading.Condition(threading.Lock())
        self._fd_closing = False
        self._fd_users = 0
        self.output, self.offset = "", 0
        self.started = time.time()
        self._conpty: Any = None
        self.fd: int = -1
        env = osutil.prepare_shell_env({**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor"})
        if os.name == "nt":
            from umivo import remotehost
            from umivo.runtime import remote
            from umivo.winpty import ConPtyProcess
            if remotehost.is_remote(cwd):
                loc = remote.parse(str(cwd))
                path = loc.path
                if any(ch in path for ch in ("'", "\\", "!")) or any(ord(ch) < 32 for ch in path):
                    raise ValueError("This folder's path cannot be opened in a terminal over SSH.")
                command = remote.ssh_argv(loc.host, tty=True) + [f"cd {remote.shq(path)} && exec $SHELL -l"]
                self._conpty = ConPtyProcess(command, cwd=Path.home(), env=env, rows=30, cols=100)
            else:
                shell = osutil.find_shell()
                self._conpty = ConPtyProcess([shell, "-NoLogo"], cwd=cwd, env=env, rows=30, cols=100)
            self.process: Any = self._conpty
            threading.Thread(target=self._read_winpty, daemon=True, name="umivo-terminal").start()
            return
        if os.name != "posix":
            raise ValueError("Integrated terminals are not supported on this platform.")
        import fcntl
        import termios
        from umivo import remotehost
        from umivo.runtime import remote
        self.fd, slave = os.openpty()
        try:
            os.set_blocking(self.fd, False)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
            if remotehost.is_remote(cwd):
                # a remote terminal needs only the host and path: ssh -tt from the local home; the remote login
                # shell parses the cd line, so its folder must survive quoting unchanged
                loc = remote.parse(str(cwd))
                path = loc.path
                if any(ch in path for ch in ("'", "\\", "!")) or any(ord(ch) < 32 for ch in path):
                    raise ValueError("This folder's path cannot be opened in a terminal over SSH.")
                command = remote.ssh_argv(loc.host, tty=True) + [f"cd {remote.shq(path)} && exec $SHELL -l"]
                start = Path.home()
            else:
                shell = os.environ.get("SHELL") or "/bin/bash"
                command = ([sys.executable, "__terminal__", shell] if getattr(sys, "frozen", False)
                           else [sys.executable, "-m", "umivo.terminal_child", shell])
                start = cwd
            self.process = subprocess.Popen(command, cwd=start, stdin=slave, stdout=slave, stderr=slave,
                                            start_new_session=True, env=env)
        except BaseException:
            self._close_fd()
            raise
        finally:
            os.close(slave)
        threading.Thread(target=self._read, daemon=True, name="umivo-terminal").start()

    @contextlib.contextmanager
    def _borrow_fd(self) -> Iterator[int]:
        with self._fd_cond:
            if self._fd_closing or self.fd < 0:
                yield -1
                return
            fd = self.fd
            self._fd_users += 1
        try:
            yield fd
        finally:
            with self._fd_cond:
                self._fd_users -= 1
                if self._fd_users == 0 and self._fd_closing:
                    self._fd_cond.notify_all()

    def _close_fd(self) -> None:
        with self._fd_cond:
            if self.fd < 0:
                return
            self._fd_closing = True
            deadline = time.monotonic() + 2.0
            while self._fd_users > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._fd_cond.wait(timeout=min(0.25, rem))
            fd = self.fd
            self.fd = -1
        try:
            os.close(fd)
        except OSError:
            pass

    def _append(self, text: str) -> None:
        with self.lock:
            self.output += text
            cut = max(0, len(self.output) - 1_000_000)
            self.output = self.output[cut:]
            self.offset += cut

    def _read_winpty(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            while True:
                data = self._conpty.read(16384)
                if not data:
                    break
                self._append(decoder.decode(data))
        except OSError:
            pass
        finally:
            tail = decoder.decode(b"", final=True)
            if tail:
                self._append(tail)
            try:
                self._conpty.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
            self._conpty.close()

    def _read(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        fd = self.fd
        poller = select.poll() if hasattr(select, "poll") else None
        if poller is not None and fd >= 0:
            poller.register(fd, select.POLLIN)
        try:
            while self.fd >= 0:
                events = 0
                if poller is not None:
                    ready = poller.poll(250)
                    if not ready:
                        continue
                    events = ready[0][1]
                    if events & select.POLLNVAL:
                        break
                else:
                    r, _, _ = select.select([fd], [], [], 0.25)
                    if not r:
                        continue
                if self.fd < 0:
                    break
                try:
                    data = os.read(fd, 16384)
                except BlockingIOError:
                    if events & (select.POLLHUP | select.POLLERR):
                        break
                    continue
                if not data:
                    break
                self._append(decoder.decode(data))
        except OSError:
            pass
        finally:
            tail = decoder.decode(b"", final=True)
            if tail:
                self._append(tail)
            try:
                self.process.wait()
            except OSError:
                pass
            self._close_fd()

    def read(self, after: int = 0) -> dict[str, Any]:
        with self.lock:
            return {"id": self.id, "cwd": self.cwd, "owner": self.owner, "started": self.started, "name": self.name,
                    "output": self.output[max(0, after - self.offset):], "reset": after < self.offset,
                    "cursor": self.offset + len(self.output), "exit": self.process.poll()}

    def write(self, text: str) -> None:
        if self.process.poll() is not None:
            raise ValueError("This terminal has exited. Start a new terminal.")
        data = text.encode()
        if len(data) > 65536:
            raise ValueError("Terminal input is limited to 64 KB.")
        if self._conpty is not None:
            try:
                while data:
                    written = self._conpty.write(data)
                    if written <= 0:
                        raise ValueError("This terminal has closed.")
                    data = data[written:]
            except OSError:
                raise ValueError("This terminal has closed.") from None
            return
        deadline = time.monotonic() + 2
        while data:
            if time.monotonic() >= deadline:
                raise ValueError("Terminal input is blocked; only part of the paste may have been accepted.")
            with self._borrow_fd() as fd:
                if fd < 0:
                    raise ValueError("This terminal has closed.")
                try:
                    written = os.write(fd, data)
                    if written <= 0:
                        raise ValueError("This terminal has closed.")
                    data = data[written:]
                except BlockingIOError:
                    wait_s = min(0.1, max(0.01, deadline - time.monotonic()))
                    if hasattr(select, "poll"):
                        wp = select.poll()
                        wp.register(fd, select.POLLOUT)
                        wp.poll(int(wait_s * 1000))
                    else:
                        select.select([], [fd], [], wait_s)
                except OSError:
                    raise ValueError("This terminal has closed.") from None

    def resize(self, rows: int, cols: int) -> None:
        if self._conpty is not None:
            try:
                self._conpty.resize(rows, cols)
            except OSError:
                pass
            return
        import fcntl
        import termios
        if self.process.poll() is not None:
            return
        with self._borrow_fd() as fd:
            if fd < 0:
                return
            try:
                fcntl.ioctl(fd, termios.TIOCSWINSZ,
                            struct.pack("HHHH", max(2, min(rows, 200)), max(10, min(cols, 500)), 0, 0))
            except OSError:
                return
        try:
            os.killpg(self.process.pid, signal.SIGWINCH)
        except OSError:
            pass

    def close(self) -> None:
        if self._conpty is not None:
            self._conpty.close()
            return
        try:
            if self.process.poll() is None:
                try:
                    os.killpg(self.process.pid, signal.SIGHUP)
                except OSError:
                    pass
                try:
                    self.process.wait(timeout=2)
                    return
                except subprocess.TimeoutExpired:
                    pass
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except OSError:
                    try:
                        self.process.kill()
                    except OSError:
                        pass
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            self._close_fd()
