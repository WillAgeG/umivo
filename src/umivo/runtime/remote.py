"""The SSH transport the agent loop uses, without installing anything on the host: Command (one bash
command per call), and the files of the transcript mirror (read_file, write_file, upload_file).

The connection is the system's `ssh` (OpenSSH); Umivo reads nothing under ~/.ssh. Umivo's own commands are
fixed scripts (`sh -c '…'`, see fixed()); everything else goes through a remote `sh -s` with the script on its
stdin, so the remote login shell only ever parses `sh -s`. Values enter a script only through shq(), never
interpolated raw.

The bash tool runs one command per call through Command: the wrapper script on the remote watches a copy of stdin
(fd 3) while the command runs, and kills the whole remote process group when stdin closes (cancel, timeout,
Umivo exiting). The call ends at a random end marker, so a background job still holding the output pipe does not
hang it. The fixed scripts start with a random `echo` line too: the login shell's startup output before it is
dropped, so Umivo's own answers are never polluted by it. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

try:                                   # imported as umivo.runtime.remote
    from . import auth as _auth
    from . import osutil as _osutil
except ImportError:                    # run as a script (container mode): its own directory holds the siblings
    import auth as _auth  # noqa: E402
    import osutil as _osutil  # noqa: E402

SHORT_BASE = Path("/tmp")              # control sockets land here when UMIVO_HOME is too long for one

_HOST_RE = re.compile(r"[A-Za-z0-9._-]+")
_HOME_REL_RE = re.compile(r"[0-9A-Za-z._/-]+")   # a path under the remote $HOME for fixed()
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CKSUM_RE = re.compile(r"[0-9]+:[0-9]+")

# macOS sun_path is 103 bytes (+NUL): home (<=40) + "/ssh/" (5) + %C (40) + OpenSSH temp suffix (17) = 102 <= 103.
_MAX_CONTROL_DIR = 40

HINT = ("Umivo connects with `ssh -o BatchMode=yes`: the host must accept a key from ssh-agent or a key without "
        "a passphrase, and its host key must already be known (run `ssh HOST` once in a terminal).")

class RemoteError(Exception):
    """A connection or probe problem; the message is for the person."""

@dataclass(frozen=True)
class Location:
    """HOST:PATH as typed or canonical: host is `user@host` or an alias, path an absolute remote path."""
    host: str
    path: str

    def __str__(self) -> str:
        return f"{self.host}:{self.path}"

def parse(text: Any) -> Location:
    """*text* as a remote location. Raises ValueError with a person-readable reason when it is not one."""
    s = str(text)
    if ":" not in s:
        raise ValueError(f"{s!r} is not a remote location: use HOST:PATH, e.g. devbox:~/proj")
    host, _, path = s.partition(":")
    if "@" in host:
        user, _, bare = host.rpartition("@")
        if not _HOST_RE.fullmatch(user) or user.startswith("-"):
            raise ValueError(f"{user!r} is not a valid user name in {s!r} (letters, digits, . _ - only, "
                             "not starting with -)")
        if not _HOST_RE.fullmatch(bare) or bare.startswith("-"):
            raise ValueError(f"{bare!r} is not a valid host name in {s!r} (letters, digits, . _ - only, "
                             "not starting with -)")
    elif not _HOST_RE.fullmatch(host) or host.startswith("-"):
        raise ValueError(f"{host!r} is not a valid host name in {s!r}: letters, digits, . _ - only, and a host "
                         "must not start with '-' (it would be read as an ssh option)")
    if path == "/":
        raise ValueError("choose a folder below / (a session cannot work in the remote root)")
    return Location(host, path)

def shq(value: Any) -> str:
    """*value* as one single-quoted shell word (' -> '\\'')."""
    return "'" + str(value).replace("'", "'\\''") + "'"

def fixed(script: str) -> str:
    """The remote command line for Umivo's own fixed scripts: sh -c '<script>'. The script must contain no
    ', \\, !, CR, NUL or newline, so that sh, bash, zsh, fish and csh all pass it to sh unchanged. Only use it
    with safe interpolations: values checked against a strict pattern, or paths written as $HOME/…."""
    if any(ch in script for ch in ("'", "\\", "!", "\n", "\r", "\0")):
        raise ValueError(f"unsafe characters in fixed remote script: {script!r}")
    return f"sh -c '{script}'"

def control_dir() -> Optional[Path]:
    """Where ControlMaster sockets live, or None (= no connection multiplexing) when it cannot be made safe."""
    try:
        home = Path(str(_auth.home()))
        uid = os.getuid()
    except (OSError, AttributeError):
        return None
    base = home / "ssh" if len(str(home)) <= _MAX_CONTROL_DIR else SHORT_BASE / f"umivo-ssh-{uid}"
    try:
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        st = os.lstat(str(base))
    except OSError:
        return None
    # A real directory owned by us (lstat returns False for symlinks on S_ISDIR); clear group/other bits if set.
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
        return None
    if st.st_mode & 0o077:
        try:
            os.chmod(str(base), 0o700)
        except OSError:
            return None
    return base

def ssh_argv(host: str, *, tty: bool = False) -> list[str]:
    """argv for one ssh connection. *host* goes after `--` so it is never read as an option."""
    ssh = shutil.which("ssh") or "ssh"
    argv = [ssh, "-tt" if tty else "-T", "-x", "-o", "BatchMode=yes", "-o", "ClearAllForwardings=yes",
            "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"]
    d = control_dir()
    if d is not None:
        argv += ["-o", "ControlMaster=auto", "-o", f"ControlPath={d}/%C", "-o", "ControlPersist=10m"]
    argv += ["--", host]
    return argv

def trimmed(err: bytes) -> str:
    return " ".join(err.decode("utf-8", "replace").split())[:1000]

def ssh_failed(err: bytes, host: str) -> RemoteError:
    msg = trimmed(err)
    return RemoteError((msg + "\n" if msg else "") + HINT)

def _rel_ok(rel: str) -> bool:
    """A relative path for Umivo's own files under the remote $HOME: safe characters, no leading / or .. component."""
    return (
        isinstance(rel, str)
        and bool(_HOME_REL_RE.fullmatch(rel))
        and not rel.startswith("/")
        and ".." not in rel.split("/")
    )

def _check_nonneg_int(val: Any) -> int:
    if not isinstance(val, int) or isinstance(val, bool) or val < 0:
        raise ValueError(f"not a byte count: {val}")
    return val

def run_fixed(host: str, command: str, *, stdin_data: bytes = b"", stdin_file: Any = None,
              timeout: float = 30, started: Callable[[subprocess.Popen], Any] | None = None) -> subprocess.CompletedProcess:
    """One ssh with fixed(*command*) on the command line; *stdin_data* (or the contents of *stdin_file*, streamed)
    becomes the remote script's stdin. The script starts with a random `echo <token>` line: the login shell's
    startup output before it is dropped, so the answer Umivo parses is the script's own. *started* is given
    the ssh process right after it starts, so a cancel can reach it while the upload runs. Raises RemoteError
    when ssh fails or the command does not finish in time."""
    token = secrets.token_hex(16)
    try:
        proc = subprocess.Popen(ssh_argv(host) + [fixed(f"echo {token}; {command}")],
                                stdin=stdin_file if stdin_file is not None else subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_osutil.popen_group_kwargs())
    except FileNotFoundError:
        raise RemoteError("ssh is not installed or not on PATH") from None
    try:
        if started is not None:
            started(proc)
        out, err = proc.communicate(None if stdin_file is not None else stdin_data, timeout=timeout)
    except BaseException as exc:
        _osutil.kill_process_tree(proc)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        for s in (proc.stdin if stdin_file is None else None, proc.stdout, proc.stderr):
            if s is not None:
                try:
                    s.close()
                except OSError:
                    pass
        if isinstance(exc, subprocess.TimeoutExpired):
            raise RemoteError(f"no answer from {host} within {timeout:g}s") from None
        raise
    if proc.returncode == 255:
        raise ssh_failed(err, host)
    mark = (token + "\n").encode()
    at = out.find(mark)
    if at >= 0:                                # no token (the script never ran): leave the output for the callers
        out = out[at + len(mark):]
    return subprocess.CompletedProcess([command], proc.returncode, stdout=out, stderr=err)

def read_file(host: str, rel: str, limit: int) -> Optional[bytes]:
    """A Umivo file under the remote $HOME (*rel* like .cache/umivo/sessions/<id>/transcript.json), at most
    *limit* bytes; None when it is not there. The script starts with a random `echo <token>` line: the login
    shell's startup output before it is dropped (at most 1 MiB of it), so the bytes returned are the file's own."""
    if not _rel_ok(rel):
        raise ValueError(f"not a safe remote path: {rel}")
    _check_nonneg_int(limit)
    token = secrets.token_hex(16)
    try:
        proc = subprocess.Popen(ssh_argv(host) + [fixed(f"echo {token}; cat \"$HOME\"/{rel} 2>/dev/null")],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                **_osutil.popen_group_kwargs())
    except FileNotFoundError:
        raise RemoteError("ssh is not installed or not on PATH") from None
    timer = threading.Timer(30.0, _osutil.kill_process_tree, args=(proc,))
    timer.daemon = True
    timer.start()
    mark = (token + "\n").encode()
    stdout = proc.stdout
    try:
        if stdout is None:
            return None
        noise = bytearray()
        while True:
            chunk = stdout.read(65536)
            if not chunk:                            # no token before EOF: the script never ran, like a missing file
                return None
            noise += chunk
            at = noise.find(mark)
            if at >= 0:
                break
            if len(noise) > 1_048_576:               # no token after 1 MiB of noise: give up
                _osutil.kill_process_tree(proc)
                return None
        data = bytearray(noise[at + len(mark):])
        while len(data) <= limit:
            chunk = stdout.read(min(65536, limit + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        if len(data) > limit:
            _osutil.kill_process_tree(proc, graceful=True)
            del data[limit:]
    finally:
        timer.cancel()
        if stdout is not None:
            try:
                stdout.close()
            except OSError:
                pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _osutil.kill_process_tree(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    if not data and proc.returncode != 0:
        return None
    return bytes(data)

def _write_script(rel: str, size: int) -> str:
    """The fixed script that replaces a Umivo file under the remote $HOME atomically (0600, directories 0700).
    Uses a PID-unique temp file and removes it on any failure so cut uploads never leave orphan .tmp files.
    Must start with `umask 077` (tests count full uploads via that prefix)."""
    d = rel.rsplit("/", 1)[0] if "/" in rel else ""
    return (f"umask 077 && mkdir -p \"$HOME\"/{d} && t=\"$HOME\"/{rel}.tmp.$$ && cat > \"$t\" && "
            f"[ $(wc -c < \"$t\") -eq {size} ] && mv -f \"$t\" \"$HOME\"/{rel} && "
            f"cksum < \"$HOME\"/{rel} | tr \" \" : || {{ rm -f \"$t\"; exit 1; }}")

def _parse_write_result(done: subprocess.CompletedProcess, host: str, rel: str,
                        *, allow_empty: bool = False) -> Optional[str]:
    if done.returncode != 0:
        raise RemoteError(trimmed(done.stderr) or f"writing {rel} on {host} failed")
    answer = done.stdout.decode("utf-8", "replace").strip()
    if allow_empty and not answer:
        return None
    if not _CKSUM_RE.fullmatch(answer):
        raise RemoteError(f"unexpected answer from {host} while writing {rel}")
    return answer

def write_file(host: str, rel: str, data: bytes,
               started: Callable[[subprocess.Popen], Any] | None = None) -> str:
    """Write a Umivo file under the remote $HOME atomically (tmp + mv, mode 0600, directories 0700) and return
    its cksum string (the form Command's end marker reports). Raises RemoteError when the write fails."""
    if not _rel_ok(rel):
        raise ValueError(f"not a safe remote path: {rel}")
    done = run_fixed(host, _write_script(rel, len(data)), stdin_data=data,
                     timeout=120 + len(data) // 1_000_000, started=started)
    return _parse_write_result(done, host, rel) or ""

def write_tail(host: str, rel: str, keep: int, data: bytes, expect: str,
               started: Callable[[subprocess.Popen], Any] | None = None) -> Optional[str]:
    """Replace a Umivo file under the remote $HOME with its own first *keep* bytes followed by *data*,
    atomically like write_file, but only while its cksum is still *expect*. Returns the new cksum, or None
    when the remote file is missing or changed since."""
    if not _rel_ok(rel):
        raise ValueError(f"not a safe remote path: {rel}")
    if not _CKSUM_RE.fullmatch(expect):
        raise ValueError(f"not a cksum: {expect}")
    _check_nonneg_int(keep)
    # Must start with `[ -f` (tests count tail writes separately from full uploads).
    script = (f"[ -f \"$HOME\"/{rel} ] && [ \"$(cksum < \"$HOME\"/{rel} | tr \" \" :)\" = {expect} ] || exit 0; "
              f"umask 077 && t=\"$HOME\"/{rel}.tmp.$$ && head -c {keep} \"$HOME\"/{rel} > \"$t\" && "
              f"cat >> \"$t\" && [ $(wc -c < \"$t\") -eq {keep + len(data)} ] && "
              f"mv -f \"$t\" \"$HOME\"/{rel} && cksum < \"$HOME\"/{rel} | tr \" \" : || {{ rm -f \"$t\"; exit 1; }}")
    done = run_fixed(host, script, stdin_data=data, timeout=120 + len(data) // 1_000_000, started=started)
    return _parse_write_result(done, host, rel, allow_empty=True)

def upload_file(host: str, rel: str, path: Path, size: int) -> None:
    """Stream *path* (Umivo's own file, *size* bytes) to the remote $HOME the way write_file replaces files."""
    if not _rel_ok(rel):
        raise ValueError(f"not a safe remote path: {rel}")
    _check_nonneg_int(size)
    with open(path, "rb") as f:
        done = run_fixed(host, _write_script(rel, size), stdin_file=f, timeout=120 + size // 1_000_000)
    _parse_write_result(done, host, rel)

_SCRIPT = (
    "f() {\n"
    "  exec 2>&1 3<&0\n"
    # the start token, the first line of output: whatever the login shell printed before sh started is noise
    "  printf '%s\\n' \"$6\"\n"
    "  if ! cd \"$1\" 2>/dev/null; then mkdir -p \"$1\" && cd \"$1\" || { printf '\\n%s 1 -\\n' \"$3\"; return; }; fi\n"
    # sshd runs a session without a PTY under setsid(): the group of this shell is the group of the command
    "  g=$(ps -o pgid= -p $$ 2>/dev/null | tr -d ' ')\n"
    "  [ -n \"$g\" ] || g=$(cut -d' ' -f5 /proc/$$/stat 2>/dev/null)\n"
    # never 0 or 1: `kill -- -1` would kill every process of the user
    "  case \"$g\" in ''|*[!0-9]*|0|1) g= ;; esac\n"
    # the whole group only when its leader is this shell or its parent (the login shell)
    "  if [ -n \"$g\" ] && [ \"$g\" != \"$$\" ] && [ \"$g\" != \"$PPID\" ]; then g=; fi\n"
    "  \"$4\" -lc \"$2\" </dev/null 3<&- &\n"
    "  p=$!\n"
    # the watchdog reads a copy of stdin (fd 3): a shell without job control gives background commands /dev/null.
    # EOF (cancel, timeout, disconnect) kills the group; on normal completion the watchdog is killed first, so
    # `nohup … &` jobs survive, as they do locally. The deadline watchdog does the same after $7 seconds, so the
    # command ends at its timeout on the remote even when a silent connection leaves its stdin open (an sshd
    # that has not noticed); its fds go to /dev/null, so neither it nor an orphaned sleep holds stdout open.
    "  ( cat <&3 >/dev/null\n"
    # kill -s KILL, the POSIX form: dash's kill rejects `kill -KILL -- -<g>`, and /bin/sh is dash on
    # Debian and Ubuntu, where the watchdog would then fail to kill anything
    "    if [ -n \"$g\" ]; then kill -s KILL -- \"-$g\"; else pkill -KILL -P \"$p\"; kill -KILL \"$p\"; fi\n"
    "  ) 2>/dev/null &\n"
    "  w=$!\n"
    # d= first: the login shell's startup files may export anything, so every variable f() reads is assigned
    # before use (g, p, w, rc, s are); an unset d would read whatever the environment holds
    "  d=\n"
    "  if [ -n \"$7\" ]; then\n"
    "    ( sleep \"$7\" & sp=$!; trap 'kill \"$sp\" 2>/dev/null; exit 0' TERM INT; wait \"$sp\" && if [ -n \"$g\" ]; then kill -s KILL -- \"-$g\"; else pkill -KILL -P \"$p\" 2>/dev/null; kill -KILL \"$p\"; fi ) </dev/null >/dev/null 2>&1 3<&- &\n"
    "    d=$!\n"
    "  fi\n"
    "  wait \"$p\"; rc=$?\n"
    # once its sleep is killed, && skips the kill and the subshell ends: no sleep stays behind
    "  if [ -n \"$d\" ]; then pkill -P \"$d\" 2>/dev/null; kill \"$d\" 2>/dev/null; fi\n"
    "  kill \"$w\" 2>/dev/null\n"
    "  s=; [ -n \"$5\" ] && s=$(cksum 2>/dev/null < \"$5\" | tr ' ' :)\n"
    "  printf '\\n%s %s %s\\n' \"$3\" \"$rc\" \"${s:--}\"\n"
    "}\n"
)

class Command:
    """One bash command on the remote. The wrapper's first line of output is a random start token: the login
    shell's startup noise before it is dropped, and the call ends at its random end marker (never at stdout EOF,
    which a background job can keep open); the marker's leading \\n is stripped exactly, so output that did not
    end with a newline keeps none. wait() returns the marker's exit code, or ssh's own return code when stdout
    ended without a marker (started says whether the command ever began); kill() closes stdin (the remote
    watchdog kills the process group) and stops the local ssh. *deadline*: after that many seconds the remote
    side kills the command's process group by itself, the same way the stdin watchdog does (None: no deadline)."""

    def __init__(self, host: str, workdir: str, command: str, sink: Callable[[bytes], Any], shell: str = "sh",
                 env: Optional[dict[str, str]] = None, mirror: Optional[str] = None,
                 deadline: Optional[int] = None) -> None:
        if deadline is not None and (not isinstance(deadline, int) or isinstance(deadline, bool)
                                     or deadline < 1):
            raise ValueError(f"not a remote deadline in seconds: {deadline}")
        self.host = host
        self.workdir = str(workdir)
        self.command = command
        self.sink = sink
        self.shell = shell or "sh"
        self.env = dict(env or {})
        self.mirror = mirror
        self.deadline = deadline
        self.token = secrets.token_hex(16)
        self._marker_bytes = ("\n" + self.token + " ").encode()
        # its own token, not the marker's: noise followed by the start line can never read as an end marker
        self._start_line = (secrets.token_hex(16) + "\n").encode()
        self._marker = threading.Event()
        self._flush = threading.Event()          # wait() asked the reader to flush what it holds
        self._writer_done = threading.Event()
        self._pipes_closed = False
        self._stdin_closed = False
        self._pipe_lock = threading.Lock()       # guards _killed, _pipes_closed, _stdin_closed, and wake writes
        self._rc: Optional[int] = None
        self._sum: Optional[str] = None
        self._started = False                 # the start token arrived
        self._start_looking = True          # still looking for it: stops at 1 MiB, started stays False
        self._ended = False
        self._killed = False
        # Validate env names and build script bytes synchronously before spawning ssh.
        self._script_bytes = self._script().encode("utf-8", "backslashreplace")
        self._wake_r = self._wake_w = -1
        if not _osutil.IS_WINDOWS:
            self._wake_r, self._wake_w = os.pipe()
        try:
            self._proc = subprocess.Popen(ssh_argv(host) + ["sh -s"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, **_osutil.popen_group_kwargs())
        except FileNotFoundError:
            self._close_wake()
            raise RemoteError("ssh is not installed or not on PATH") from None
        except BaseException:
            self._close_wake()
            raise
        threading.Thread(target=self._write_script, name="umivo-ssh-writer", daemon=True).start()
        self._reader = threading.Thread(target=self._read, name="umivo-ssh-reader", daemon=True)
        self._reader.start()

    def _close_wake(self) -> None:
        # Keep the integer fd attributes intact after closing (tests inspect c._wake_w); _pipes_closed guards reuse.
        for fd in (self._wake_r, self._wake_w):
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _close_stdin_locked(self) -> None:
        """Close ssh's stdin exactly once, only after the writer thread is no longer touching the BufferedWriter."""
        if self._stdin_closed or not self._writer_done.is_set() or self._proc.stdin is None:
            return
        self._stdin_closed = True
        try:
            self._proc.stdin.close()
        except (OSError, ValueError, RuntimeError):
            pass

    def _write_script(self) -> None:
        """The whole script into ssh's stdin, from a thread so large commands never block constructor/cancel."""
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.write(self._script_bytes)
                self._proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError, RuntimeError):
            pass
        finally:
            self._writer_done.set()
            with self._pipe_lock:
                if self._killed or self._pipes_closed:
                    self._close_stdin_locked()

    def _script(self) -> str:
        env_lines = ""
        for k, v in self.env.items():
            if not isinstance(k, str) or not _ENV_NAME_RE.fullmatch(k):
                raise ValueError(f"invalid remote environment variable name: {k!r}")
            env_lines += f"{k}={shq(v)}; export {k}\n"
        # the function call is one line, so sh reads the whole (possibly very long) command before the watchdog
        # could consume the rest of the script from stdin
        return (_SCRIPT + env_lines +
                f"f {shq(self.workdir)} {shq(self.command)} {shq(self.token)} {shq(self.shell)} "
                f"{shq(self.mirror or '')} {shq(self._start_line[:-1].decode())} "
                f"{shq(self.deadline or '')}\n")

    @property
    def returncode(self) -> Optional[int]:
        """The local ssh process's exit code (None while it runs): control.py reads it the way it reads Popen's."""
        return self._proc.returncode

    @property
    def remote_sum(self) -> Optional[str]:
        """The mirror transcript's remote cksum from the end marker, or None (no mirror, no marker)."""
        return self._sum

    @property
    def started(self) -> bool:
        """Whether the start token arrived (the remote command really began; ssh's own refusal never starts it)."""
        return self._started

    @property
    def ended(self) -> bool:
        """Whether the end marker was seen (the remote command really finished)."""
        return self._ended

    def _emit(self, data: bytes) -> None:
        if not data:
            return
        try:
            self.sink(data)
        except Exception:  # noqa: BLE001  (a broken output file must not kill the reader thread)
            pass

    def _close_pipes(self) -> None:
        """Every fd this call opened (the wake pipe and ssh's stdin/stdout pipes), closed exactly once."""
        with self._pipe_lock:
            if self._pipes_closed:
                return
            self._pipes_closed = True
            self._close_wake()
            self._close_stdin_locked()
            if self._proc.stdout is not None:
                try:
                    self._proc.stdout.close()
                except (OSError, ValueError):
                    pass

    def _wake(self) -> None:
        """Wake the reader thread: pipe byte on POSIX; on Windows select() rejects pipes, so close stdout on flush."""
        with self._pipe_lock:
            if self._pipes_closed:
                return
            if self._wake_w >= 0:
                try:
                    os.write(self._wake_w, b"x")
                except OSError:
                    pass
            elif self._proc.stdout is not None:
                try:
                    self._proc.stdout.close()
                except (OSError, ValueError):
                    pass

    def _holdback(self, tail: bytes) -> int:
        """How many trailing bytes of *tail* could still become the start of the end marker: only the longest
        suffix that is a prefix of it (in practice a trailing \n). Everything else goes to the sink at once."""
        m = self._marker_bytes
        for k in range(min(len(m) - 1, len(tail)), 0, -1):
            if m.startswith(tail[-k:]):
                return k
        return 0

    def _read(self) -> None:
        import select
        marker = self._marker_bytes
        tail = bytearray()
        if self._proc.stdout is None:
            self._marker.set()
            self._close_pipes()
            return
        fd = self._proc.stdout.fileno()
        while True:
            if self._flush.is_set():
                break
            if self._wake_r >= 0:
                try:
                    ready, _, _ = select.select([fd, self._wake_r], [], [], 1.0)
                except (OSError, ValueError):
                    ready = [fd]
                if self._flush.is_set() or self._wake_r in ready:
                    break
                if fd not in ready:
                    continue
            try:
                # os.read: BufferedReader.read(n) on a pipe waits for n bytes or EOF on macOS
                chunk = os.read(fd, 65536)
            except (OSError, ValueError):
                chunk = b""
            if not chunk:
                break
            tail += chunk
            if self._start_looking:
                i = tail.find(self._start_line)
                if i >= 0:
                    del tail[:i + len(self._start_line)]
                    self._started = True
                    self._start_looking = False
                elif len(tail) > 1_048_576:
                    self._emit(bytes(tail))
                    tail.clear()
                    self._start_looking = False
                else:
                    continue
            if not tail:
                continue
            i = tail.find(marker)
            if i >= 0:
                end = tail.find(b"\n", i + len(marker))
                if end >= 0:
                    self._finish(bytes(tail[:i]), bytes(tail[i + len(marker):end]))
                    self._close_pipes()
                    return
                self._emit(bytes(tail[:i]))
                del tail[:i]
                continue
            hold = self._holdback(bytes(tail[-(len(marker) - 1):]))
            emit_len = len(tail) - hold
            if emit_len > 0:
                self._emit(bytes(tail[:emit_len]))
                del tail[:emit_len]
        self._emit(bytes(tail))                  # stdout ended (or wait() flushed): the rest is the output
        self._marker.set()
        self._close_pipes()

    def _finish(self, before: bytes, line: bytes) -> None:
        self._emit(before)                       # the marker's own leading \n is stripped, never emitted
        try:
            parts = line.decode("ascii").split()
            self._rc = int(parts[0])
            self._sum = parts[1] if len(parts) > 1 and parts[1] != "-" else None
        except (ValueError, IndexError):
            pass
        self._ended = True
        self._marker.set()

    def _settle(self) -> None:
        """After the marker: close stdin and give ssh a moment to exit on its own."""
        with self._pipe_lock:
            if self._killed:
                return
            self._killed = True
            self._close_stdin_locked()
        try:
            # The end marker already carries the exit status. A background child
            # can hold the channel open long after all command output arrived.
            self._proc.wait(timeout=0.2 if self._ended else 1)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            self._proc.terminate()
            self._proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            _osutil.kill_process_tree(self._proc)
            try:
                self._proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def wait(self, timeout: Optional[float] = None) -> int:
        """The command's exit code, once the end marker arrives or ssh exits without one. Raises
        subprocess.TimeoutExpired, like Popen.wait."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self._marker.is_set() and self._proc.poll() is None:
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                raise subprocess.TimeoutExpired(self._proc.args, timeout)
            self._marker.wait(min(left, 0.1) if left is not None else 0.1)
        self._settle()
        if self._ended:
            self._reader.join(timeout=2.0)       # the reader closes the pipes as it exits
            return self._rc if self._rc is not None else 1
        self._flush_reader()                     # ssh ended without a marker: nothing may stay buffered
        return self._proc.returncode if self._proc.returncode is not None else 1

    def _flush_reader(self) -> None:
        """Ensure every received byte reaches the sink before wait() returns."""
        self._reader.join(timeout=1.0)
        if self._reader.is_alive():
            self._flush.set()
            self._wake()
            self._reader.join(timeout=2.0)

    def kill(self) -> None:
        """Stop the command: signal local ssh first, SIGKILL after 2s, then wake reader to flush and close pipes."""
        with self._pipe_lock:
            if self._killed:
                return
            self._killed = True
        try:
            self._proc.terminate()
        except OSError:
            pass
        try:
            self._proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            _osutil.kill_process_tree(self._proc)
            try:
                self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        with self._pipe_lock:
            self._close_stdin_locked()
        self._flush.set()
        if not self._ended:
            self._wake()
