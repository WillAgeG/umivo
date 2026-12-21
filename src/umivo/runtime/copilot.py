"""Standard-library transport to the optional, out-of-process official Copilot SDK."""
from __future__ import annotations

import atexit
import importlib.util
import json
import os
import queue
import subprocess
import sys
import threading
import time
from typing import Any, Callable

try:
    from . import auth
    from . import osutil as _osutil
except ImportError:
    import auth
    import osutil as _osutil

IDLE_SECONDS = 60
INSTALL = 'Install Copilot support with Python 3.11+: uv tool install --python 3.12 "umivo[copilot]".'


class CopilotError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def available() -> bool:
    if os.environ.get("UMIVO_COPILOT_PYTHON"):
        return True
    if sys.version_info < (3, 11):
        return False
    try:
        return importlib.util.find_spec("copilot") is not None
    except (ImportError, ValueError):
        return False


def cached_status() -> dict[str, Any]:
    try:
        data = json.loads((auth.home() / "copilot-status.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(status: dict[str, Any]) -> None:
    # Only display metadata lives here. Credentials remain in the official runtime's credential store.
    if not isinstance(status, dict):
        return
    data = {"authenticated": bool(status.get("authenticated")), "login": str(status.get("login") or "")}
    _osutil.atomic_write_text(auth.home() / "copilot-status.json", json.dumps(data), private=True)


def storage() -> Any:
    """Where the official runtime keeps a device-code sign-in. Umivo starts it with its system keychain turned
    off, so the sign-in is a file here and the person is asked before one is written."""
    return auth.home() / "copilot-sdk"


def storage_notice() -> str:
    return ("Umivo runs the official Copilot runtime with its system keychain turned off, so your GitHub sign-in "
            f"is kept in a file under {storage()} instead of the keychain.")


def ready() -> bool:
    return available() and (bool(cached_status().get("authenticated")) or any(
        os.environ.get(k) for k in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")))


class Bridge:
    def __init__(self) -> None:
        self.process: Any = None
        self.job: int | None = None
        self.events: Any = queue.Queue()
        self.lock = threading.Lock()
        self._state_lock = threading.Lock()
        self.identity: Any = None
        self.idle: Any = None
        self._reader: threading.Thread | None = None
        self._writer: threading.Thread | None = None

    def start(self) -> None:
        try:
            metadata = (auth.home() / "copilot-status.json").stat()
            identity = (metadata.st_ino, metadata.st_mtime_ns)
        except OSError:
            identity = None
        with self._state_lock:
            proc = self.process
            same = proc is not None and proc.poll() is None and self.identity == identity
        if same:
            return
        if proc is not None:
            self.close()
        self.identity = identity
        if not available():
            raise CopilotError(INSTALL)
        env = dict(os.environ)
        # A Copilot connection must not silently become BYOK or a private HTTP proxy through ambient settings.
        for key in list(env):
            upper = key.upper()
            if upper.startswith("COPILOT_PROVIDER") or upper in ("GITHUB_COPILOT_API_TOKEN", "COPILOT_API_URL"):
                env.pop(key)
        python = env.get("UMIVO_COPILOT_PYTHON") or sys.executable
        job = _osutil.create_process_job()
        try:
            proc = subprocess.Popen([python, "-u", "-m", "umivo.copilot_bridge"],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    text=True, encoding="utf-8", errors="replace",
                                    env=_osutil.prepare_shell_env(env), **_osutil.popen_group_kwargs())
        except OSError:
            _osutil.close_process_job(job)
            raise CopilotError("Could not start the Copilot SDK adapter. " + INSTALL) from None
        _osutil.assign_process_job(job, proc)
        events: Any = queue.Queue()

        def read() -> None:
            try:
                if proc.stdout is not None:
                    for line in proc.stdout:
                        try:
                            message = json.loads(line)
                        except ValueError:
                            events.put({"error": "The Copilot adapter sent an invalid response."})
                            return
                        events.put(message)
            except (OSError, ValueError):
                pass
            finally:
                events.put({"error": "The Copilot adapter stopped. Check its installation. " + INSTALL})

        reader = threading.Thread(target=read, name="umivo-copilot", daemon=True)
        with self._state_lock:
            self.process = proc
            self.job = job
            self.events = events
            self._reader = reader
            self._writer = None
        atexit.register(self.close)
        reader.start()

    def request(self, operation: str, data: dict[str, Any] | None = None, *, timeout: float = 300,
                notify: Callable[[dict[str, Any]], Any] | None = None,
                check: Callable[[], Any] | None = None) -> Any:
        with self.lock:
            with self._state_lock:
                idle, self.idle = self.idle, None
            if idle is not None:
                idle.cancel()
            self.start()
            try:
                with self._state_lock:
                    proc, events = self.process, self.events
                if proc is None or proc.stdin is None:
                    raise CopilotError("The Copilot adapter is not running.")
                payload = json.dumps({"operation": operation, **(data or {})}) + "\n"

                def write() -> None:
                    try:
                        proc.stdin.write(payload)
                        proc.stdin.flush()
                    except (OSError, ValueError):
                        events.put({"error": "Could not send the request to the Copilot adapter."})
                # Large editable transcripts must remain cancellable while the SDK is starting or busy.
                writer = threading.Thread(target=write, name="umivo-copilot-write", daemon=True)
                with self._state_lock:
                    if self.process is proc:
                        self._writer = writer
                writer.start()
                deadline = time.monotonic() + timeout
                while True:
                    if check:
                        check()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise CopilotError("Copilot timed out; retry or check your connection.", 408)
                    try:
                        message = events.get(timeout=min(remaining, 0.1))
                    except queue.Empty:
                        continue
                    if not isinstance(message, dict):
                        raise CopilotError("The Copilot adapter sent an invalid response.")
                    if "error" in message:
                        try:
                            status = int(message.get("status") or 400)
                        except (TypeError, ValueError):
                            status = 400
                        raise CopilotError(str(message["error"]), status)
                    if "result" in message:
                        timer = threading.Timer(IDLE_SECONDS, self._idle_close, args=(proc,))
                        timer.daemon = True
                        with self._state_lock:
                            if self.process is proc:
                                self.idle = timer
                                timer.start()
                        return message["result"]
                    if operation == "call":
                        deadline = time.monotonic() + timeout
                    if notify:
                        notify(message)
            except BaseException:
                self.close()
                raise

    def _idle_close(self, proc: Any = None) -> None:
        if self.lock.acquire(blocking=False):
            try:
                if proc is None or self.process is proc:
                    self.close()
            finally:
                self.lock.release()

    def close(self) -> None:
        with self._state_lock:
            idle, self.idle = self.idle, None
            proc, self.process = self.process, None
            job, self.job = self.job, None
            reader, self._reader = self._reader, None
            writer, self._writer = self._writer, None
        if idle is not None:
            idle.cancel()
        atexit.unregister(self.close)
        if proc is None:
            _osutil.close_process_job(job)
            return
        try:
            if proc.poll() is None:
                _osutil.kill_process_tree(proc, job)
            proc.wait(timeout=1.5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            _osutil.close_process_job(job)
        cur = threading.current_thread()
        for thread in (reader, writer):
            if thread is not None and thread is not cur and thread.is_alive():
                thread.join(timeout=0.5)
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                try:
                    pipe.close()
                except (OSError, ValueError):
                    pass


def invoke(operation: str, *, notify: Callable[[dict[str, Any]], Any] | None = None,
           timeout: float = 300, data: dict[str, Any] | None = None) -> Any:
    bridge = Bridge()
    try:
        result = bridge.request(operation, data, notify=notify, timeout=timeout)
        if operation in ("login", "status", "logout"):
            remember(result)
        return result
    finally:
        bridge.close()
