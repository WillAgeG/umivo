"""The fake ssh shared by the SSH workbench tests: an executable script on PATH that parses options like ssh
does, then runs the remote command locally the way sshd runs it (a new session, HOME = a tmp remote home, stdio
relayed over pipes), logging every call. It never reads ~/.ssh and never opens a network connection."""
from __future__ import annotations

import json
import re
from pathlib import Path
from umivo import remotehost

FAKE = Path(__file__).parent / "fake_ssh.py"


class FakeSsh:
    def __init__(self, home: Path, log: Path) -> None:
        self.home = home
        self.log = log

    def entries(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def commands(self) -> list[str]:
        return [e["command"] for e in self.entries()]

    def child_pid(self, command: str) -> int:
        """The fake ssh's child pid of the most recent call whose remote command is *command*."""
        for e in reversed(self.entries()):
            if e["command"] == command:
                return int(e["pid"])
        raise AssertionError(f"no fake ssh call with command {command!r}")

    def uploads(self) -> list[dict]:
        """The transcript-mirror uploads (Umivo's own fixed script; the leading `echo <token>; ` is the
        start line the fixed scripts carry now)."""
        return [e for e in self.entries()
                if re.match(r"^sh -c 'echo [0-9a-f]+; umask 077", e["command"])]

    def stdin_bytes(self, entry: dict) -> int:
        """How many bytes the fake ssh relayed from its stdin to the remote command of *entry* (the .io log)."""
        io_path = Path(str(self.log) + ".io")
        if not io_path.exists():
            return 0
        for line in io_path.read_text(encoding="utf-8").splitlines():
            if line.strip() and json.loads(line)["pid"] == entry["pid"]:
                return json.loads(line)["stdin_bytes"]
        return 0

    def tail_writes(self) -> list[dict]:
        """The entries of write_tail's script (it starts with the cksum check, after the start line)."""
        return [e for e in self.entries()
                if re.match(r"^sh -c 'echo [0-9a-f]+; \[ -f", e["command"])]


def probe(fake_ssh: FakeSsh, path: str = "~/work") -> dict[str, str]:
    (fake_ssh.home / "work").mkdir(exist_ok=True)
    return remotehost.probe("devbox", path)
