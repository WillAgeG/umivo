"""What the person types: slash-command and @file completion, image paths in a message, and `!command`."""
from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path, PureWindowsPath
from typing import Any, Iterable

from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.history import FileHistory

from umivo import attachments, remotehost
from umivo.runtime import osutil, remote
from umivo.runtime.agent import truncate_middle
from umivo.session import git_file_names

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", "dist", "build",
             ".tox", ".next", "target"}
MAX_FILES = 20000
# Written by tools, never by a person: left out of @ suggestions even where nothing ignores them (no .gitignore).
GENERATED = re.compile(r"(^|/)(__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache|node_modules)/"
                       r"|\.py[co]$|\.DS_Store$")
# Unquoted, a path runs to the first space a shell would split it at. No-break spaces are not such a space: macOS
# names screenshots "Screenshot 2026-11-03 at 11.27.37\u202fAM.png", and a terminal escapes the plain spaces of a
# dragged-in file but not that one.
IMAGE_RE = re.compile(r"""'([^']+?\.(?:png|jpe?g|gif|webp))'|"([^"]+?\.(?:png|jpe?g|gif|webp))"|"""
                      r"""((?:[^\s'"\\]|[\u00a0\u202f]|\\.)+\.(?:png|jpe?g|gif|webp))"""
                      r"""(?=$|[\s,.;:)!?，。；：！？、（）「」『』])""", re.I)


def existing(raw: str, cwd: Path) -> Path | None:
    """The file *raw* names, relative to *cwd* unless absolute; a typed or copied screenshot name with a plain space
    before AM/PM also finds the file macOS wrote with a narrow no-break space there, and the other way round."""
    path = Path(raw).expanduser()
    path = path if path.is_absolute() else cwd / path
    if path.is_file():
        return path
    for a, b in ((" ", "\u202f"), ("\u202f", " ")):
        other = Path(re.sub(a + r"(?=[AP]M\.\w+$)", b, str(path)))
        if other != path and other.is_file():
            return other
    return None


def windows_path(raw: str) -> Path | None:
    """Translate an absolute Windows input on Linux (WSL), or None if unavailable. Callers try literal paths first."""
    if os.environ.get("UMIVO_WEB_CLOUD") == "1":
        return None
    if len(raw) > 1 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1]
    if sys.platform != "linux" or not PureWindowsPath(raw).is_absolute():
        return None
    # WSL owns the drive/UNC mount layout; argv preserves spaces, Unicode and shell metacharacters literally.
    try:
        out = subprocess.run(["wslpath", "-a", "-u", raw], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    translated = out.stdout.rstrip("\r\n")
    if out.returncode == 0 and not any(c in translated for c in "\0\r\n") and Path(translated).is_absolute():
        return Path(translated)
    return None


def _image_file(raw: str, cwd: Path, *, shell_escaped: bool) -> Path | None:
    """Try the literal filename first: backslashes may be part of a POSIX name or a Windows path separator."""
    path = existing(raw, cwd)
    if path is not None:
        return path
    if PureWindowsPath(raw).is_absolute():
        if sys.platform == "win32" and shell_escaped and "\\ " in raw:
            unescaped = raw.replace("\\ ", " ")
            if unescaped != raw:
                return existing(unescaped, cwd)
        translated = windows_path(raw)
        return existing(str(translated), cwd) if translated is not None else None
    if shell_escaped:
        unescaped = raw.replace("\\ ", " ") if sys.platform == "win32" else re.sub(r"\\(.)", r"\1", raw)
        if unescaped != raw:
            return existing(unescaped, cwd)
    return None


class FileIndex:
    """The project's files for @ completion: `git ls-files` (tracked and untracked, not ignored) in a repository,
    otherwise a walk that skips hidden and dependency directories. Refreshed at most every 15 seconds. A remote
    root is listed over ssh in a background thread, so typing never waits on the connection: the last list is
    served meanwhile."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.files: list[str] = []
        self.dirs: list[str] = []
        self.loaded = 0.0
        self._remote_busy = False
        self._remote_lock = threading.Lock()

    def list(self) -> list[str]:
        if remotehost.is_remote(self.root):
            self._refresh_remote()
            return self.files
        if time.time() - self.loaded > 15:
            self.files, self.loaded = self._scan(), time.time()
            # the folders the files are in, as "src/" ("look at @src/" is asked as often as about one file)
            self.dirs = sorted({f.rsplit("/", i)[0] + "/" for f in self.files
                                for i in range(1, f.count("/") + 1)})
        return self.files

    def _refresh_remote(self) -> None:
        with self._remote_lock:
            if self._remote_busy or time.time() - self.loaded < 15:
                return
            self._remote_busy = True
        threading.Thread(target=self._scan_remote, name="umivo-files", daemon=True).start()

    def _scan_remote(self) -> None:
        try:
            loc = remote.parse(str(self.root))
            names = [f for f in remotehost.list_files(loc.host, loc.path) if not GENERATED.search(f)][:MAX_FILES]
            with self._remote_lock:
                self.files = names
                self.dirs = sorted({f.rsplit("/", i)[0] + "/" for f in self.files
                                    for i in range(1, f.count("/") + 1)})
                self.loaded = time.time()
        except (remote.RemoteError, ValueError):
            with self._remote_lock:
                self.loaded = time.time()        # a failure also waits the usual 15 s before the next attempt
        finally:
            with self._remote_lock:
                self._remote_busy = False

    def _scan(self) -> list[str]:
        names = git_file_names(self.root, timeout=5)
        if names is not None:
            return [f for f in names if not GENERATED.search(f)][:MAX_FILES]
        found: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            rel = os.path.relpath(dirpath, self.root).replace(os.sep, "/")
            found += [p for p in (f if rel == "." else f"{rel}/{f}" for f in filenames) if not GENERATED.search(p)]
            if len(found) >= MAX_FILES:
                break
        return found[:MAX_FILES]

    def matches(self, query: str, limit: int = 30) -> list[str]:
        q = query.lower()

        def rank(path: str) -> int | None:
            p, base = path.lower(), path.rsplit("/", 1)[-1].lower()
            if p.startswith(q):
                return 0
            if base.startswith(q):
                return 1
            if q in base:
                return 2
            if q in p:
                return 3
            it = iter(p)
            return 4 if all(ch in it for ch in q) else None     # the letters in order: a loose fuzzy match

        files = self.list()
        scored = [(r, len(p), p) for p in files + self.dirs for r in [rank(p.rstrip("/"))] if r is not None]
        return [p for _, _, p in sorted(scored)[:limit]]


class ProjectHistory(FileHistory):
    """What was sent, from every folder, in one file (FileHistory's format, each entry's comment line naming the
    folder it was sent from): ↑ and Ctrl-R go through this folder's messages first, newest first, then the rest."""

    def __init__(self, filename: str, cwd: Path) -> None:
        self.cwd = str(cwd)
        super().__init__(filename)

    def load_history_strings(self) -> Iterable[str]:
        here: list[str] = []
        elsewhere: list[str] = []
        lines: list[str] = []
        where = ""

        def add() -> None:
            if lines:
                (here if where == self.cwd else elsewhere).append("".join(lines)[:-1])

        if os.path.exists(self.filename):
            with open(self.filename, "rb") as f:
                for raw in f:
                    line = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
                    if line.startswith("+"):
                        lines.append(line[1:])
                        continue
                    add()
                    lines = []
                    if line.startswith("# "):
                        where = line[2:].split(" · ", 1)[1].strip() if " · " in line else ""
            add()
        return list(reversed(here)) + list(reversed(elsewhere))          # newest first: this folder's are newer

    def store_string(self, string: str) -> None:
        import datetime
        with open(self.filename, "ab") as f:
            f.write(f"\n# {datetime.datetime.now()} · {self.cwd}\n".encode("utf-8", errors="replace"))
            for line in string.split("\n"):
                f.write(f"+{line}\n".encode("utf-8", errors="replace"))


class InputCompleter(Completer):
    def __init__(self, commands: Iterable[str], files: FileIndex) -> None:
        self.commands = sorted(commands)
        self.files = files

    def get_completions(self, document: Any, complete_event: Any) -> Iterable[Completion]:
        text = document.text_before_cursor
        if text.startswith("/") and " " not in text:
            for cmd in self.commands:
                if cmd.startswith(text):
                    yield Completion(cmd, start_position=-len(text))
            return
        word = text.split()[-1] if text and not text[-1].isspace() else ""
        if word.startswith("@"):
            for path in self.files.matches(word[1:]):
                yield Completion("@" + path, start_position=-len(word), display=path)


def find_images(text: str, cwd: Path, max_bytes: int = attachments.OUTPUT_MAX) -> tuple[list[tuple[Path, bytes]], list[str]]:
    """Return the prepared bytes, so sending never reopens the unoptimized file."""
    images: list[tuple[Path, bytes]] = []
    problems: list[str] = []
    seen: set[Path] = set()
    for match in IMAGE_RE.finditer(text):
        raw = match.group(1) or match.group(2) or match.group(3)
        path = _image_file(raw, cwd, shell_escaped=match.group(3) is not None)
        if path is None or path in seen:
            continue
        seen.add(path)
        try:
            images.append((path, attachments.prepare_file(path, max_bytes)))
        except (ValueError, OSError) as exc:
            problems.append(f"{path} was not attached ({exc})")
    return images, problems


def _bmp_to_png(data: bytes) -> bytes | None:
    """WSLg can offer Windows screenshots only as image/bmp. Accept uncompressed BGR and BGRX rasters."""
    if len(data) < 54 or not data.startswith(b"BM"):
        return None
    offset, header, width, height, planes, bits, compression = struct.unpack_from("<IIiiHHI", data, 10)
    if header < 40 or offset < 14 + header or planes != 1 or bits not in (24, 32):
        return None
    if compression == 3 and bits == 32:  # BI_BITFIELDS: only the standard Windows RGB masks
        if offset < 66 or data[54:66] != struct.pack("<III", 0xff0000, 0xff00, 0xff):
            return None
    elif compression != 0:
        return None
    rows = abs(height)
    if width <= 0 or not rows or max(width, rows) > 32768 or width * rows > 64_000_000:
        return None
    step = bits // 8
    stride = (width * step + 3) & ~3
    if offset + stride * rows > len(data):
        return None

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    # Positive BMP heights store the bottom row first. PNG needs top-down RGB with a filter byte per row.
    compressor = zlib.compressobj()
    pixels = bytearray()
    line = bytearray(1 + width * 3)
    for y in range(rows):
        start = offset + (rows - 1 - y if height > 0 else y) * stride
        row = data[start:start + width * step]
        line[1::3], line[2::3], line[3::3] = row[2::step], row[1::step], row[0::step]
        pixels.extend(compressor.compress(line))
    pixels.extend(compressor.flush())
    ihdr = struct.pack(">IIBBBBB", width, rows, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", bytes(pixels)) + chunk(b"IEND", b"")


def clipboard_image() -> bytes | None:
    """The image on the clipboard as PNG bytes, or None. macOS reads it with osascript (PNG, or TIFF converted with
    sips); Windows with PowerShell System.Windows.Forms; Linux with wl-paste on Wayland or xclip on X11."""
    try:
        if sys.platform == "win32":
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "clip.png")
                ps = shutil.which("powershell.exe") or shutil.which("powershell") or osutil.find_shell()
                script = (
                    "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
                    "$img = [System.Windows.Forms.Clipboard]::GetImage(); "
                    f"if ($null -ne $img) {{ $img.Save({osutil.quote_shell_arg(path)}, "
                    "[System.Drawing.Imaging.ImageFormat]::Png); $img.Dispose() }}"
                )
                subprocess.run([ps, "-NoLogo", "-NoProfile", "-NonInteractive", "-Sta", "-Command", script],
                               capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
                if os.path.exists(path) and os.path.getsize(path):
                    return Path(path).read_bytes() or None
            return None
        if sys.platform == "darwin":
            with tempfile.TemporaryDirectory() as tmp:
                for cls, name in (("PNGf", "clip.png"), ("TIFF", "clip.tiff")):
                    path = os.path.join(tmp, name)
                    script = (f'set f to (open for access POSIX file "{path}" with write permission)\n'
                              f'try\nwrite (the clipboard as «class {cls}») to f\nend try\nclose access f')
                    subprocess.run(["osascript", "-e", script], capture_output=True, timeout=5)
                    if os.path.getsize(path) if os.path.exists(path) else 0:
                        if cls == "TIFF":
                            png = os.path.join(tmp, "clip.png")
                            subprocess.run(["sips", "-s", "format", "png", path, "--out", png], capture_output=True,
                                           timeout=10)
                            path = png
                        data = Path(path).read_bytes()
                        return data or None
            return None
        if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
            types = subprocess.run(["wl-paste", "--list-types"], capture_output=True, text=True, timeout=5).stdout
            if "image/png" in types.split():
                return subprocess.run(["wl-paste", "--type", "image/png"], capture_output=True, timeout=5).stdout or None
            if "image/bmp" in types.split():
                bmp = subprocess.run(["wl-paste", "--type", "image/bmp"], capture_output=True, timeout=5)
                if bmp.returncode == 0 and (png := _bmp_to_png(bmp.stdout)):
                    return png
        if shutil.which("xclip"):
            targets = subprocess.run(["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"], capture_output=True,
                                     text=True, timeout=5).stdout
            if "image/png" in targets.split():
                return subprocess.run(["xclip", "-selection", "clipboard", "-t", "image/png", "-o"], capture_output=True,
                                      timeout=5).stdout or None
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def image_path(text: str, cwd: Path) -> Path | None:
    """The image file that *text* names, when the whole text is one path (a file dragged into the terminal)."""
    raw = text.strip()
    quoted = len(raw) > 1 and raw[0] == raw[-1] and raw[0] in "'\""
    if quoted:
        raw = raw[1:-1]
    if "\n" in raw or not re.search(r"\.(png|jpe?g|gif|webp)$", raw, re.I):
        return None
    return _image_file(raw, cwd, shell_escaped=not quoted)


def run_shell(command: str, cwd: Path, max_chars: int = 40000,
              started: Any = None, output: list[bytes] | None = None,
              remote: dict[str, Any] | None = None) -> tuple[int, str]:
    """Run the person's own `!command` in their shell environment. Returns (exit code, output, middle-truncated).
    *started* is given the process, so that it can be stopped (the page's Esc); it runs in a group of its own, so
    stopping it stops what it started too. *output* gets the output as it comes, for the screen to show it live.
    With *remote* (a remote session's probe dict) the command runs on that machine, the same way the model's do."""
    if remote is not None:
        return _run_remote_shell(command, cwd, remote, max_chars, started, output)
    argv, tmp_script = osutil.prepare_shell_command(command)
    env = osutil.prepare_shell_env(dict(os.environ))
    job = osutil.create_process_job()
    proc: Any = None
    try:
        proc = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=env, **osutil.popen_group_kwargs())
        osutil.assign_process_job(job, proc)
        proc._umivo_job = job
        if started:
            started(proc)
        chunks = output if output is not None else []
        try:
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read1(65536)
                if not chunk:
                    break
                chunks.append(chunk)
            proc.wait()
        except BaseException:                         # Ctrl-C in the terminal: the command goes with it
            stop_shell(proc)
            raise
        text = osutil.normalize_output(b"".join(chunks).decode("utf-8", "replace"))
        return proc.returncode, truncate_middle(text, max_chars, None)
    finally:
        osutil.close_process_job(job)
        if proc is not None:
            proc._umivo_job = None
        if tmp_script is not None:
            tmp_script.unlink(missing_ok=True)


def _run_remote_shell(command: str, cwd: Path, info: dict[str, Any], max_chars: int,
                      started: Any, output: list[bytes] | None) -> tuple[int, str]:
    loc = remote.parse(str(cwd))
    chunks = output if output is not None else []
    proc = remote.Command(loc.host, loc.path, command, sink=chunks.append, shell=info.get("bash") or "sh")
    if started:
        started(proc)
    try:
        rc = proc.wait()
    except BaseException:                         # Esc stops it the way it stops a local command
        stop_shell(proc)
        raise
    return rc, truncate_middle(b"".join(chunks).decode("utf-8", "replace"), max_chars, None)


def shown_so_far(chunks: list[bytes], limit: int = 200_000) -> str:
    """The end of what a running command has written, as text, for its live tail: a line a progress bar redraws
    with carriage returns as it now stands."""
    text = b"".join(chunks[-200:])[-limit:].decode("utf-8", "replace").replace("\r\n", "\n")
    return "\n".join(line.rstrip("\r").rsplit("\r", 1)[-1] for line in text.split("\n"))


def stop_shell(proc: Any) -> None:
    if isinstance(proc, remote.Command):          # a remote !command: close stdin (the watchdog kills the group)
        proc.kill()
        return
    job = getattr(proc, "_umivo_job", None)
    try:
        osutil.kill_process_tree(proc, job, graceful=True)
        proc.wait(2)
    except (OSError, subprocess.TimeoutExpired):
        osutil.kill_process_tree(proc, job, graceful=False)
    proc.wait()
