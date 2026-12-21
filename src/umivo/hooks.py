"""Human-side lifecycle hooks, configured only in ~/.umivo/config.json (never from a repository).

Hooks let the person wire notifications, audit logs, post-edit linters, or stop-verification gates without
changing the model's tools or prompt:

    {"hooks": {
        "pre_bash":   [{"command": "~/.umivo/hooks/check.sh", "timeout_s": 10}],
        "post_bash":  ["~/.umivo/hooks/log.sh"],
        "post_edit":  [{"command": "~/.umivo/hooks/lint-file.sh", "timeout_s": 15}],
        "stop_check": [{"command": "~/.umivo/hooks/verify-before-finish.sh", "timeout_s": 30}],
        "post_turn":  ["~/.umivo/hooks/notify.sh"]
    }}

Each hook receives a JSON event object on stdin.
- `pre_bash`: non-zero exit blocks the command and returns stderr (or stdout) as the refusal reason.
- `post_edit`: runs after successful `file_edit(edit/write)`; non-zero exit appends stderr/stdout to the tool result.
- `stop_check`: runs right before the agent finishes a turn; non-zero exit feeds stderr/stdout back into the loop so
  the model fixes the issue (capped at 2 retries per turn to prevent infinite loops).
- `on_session_start`, `post_bash`, `post_turn`: observational; never fail a turn.
Umivo waits for the hook command itself; processes it starts in the background keep running after it exits.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from umivo import session
from umivo.runtime import osutil, shellenv

EVENTS = ("on_session_start", "pre_bash", "post_bash", "post_edit", "stop_check", "post_turn")
DEFAULT_TIMEOUT_S = 15.0
MAX_TIMEOUT_S = 120.0


def configured(event: str) -> list[dict[str, Any]]:
    """Hook specs for *event* from user config.json: [{"command": str, "timeout_s": float}, ...]."""
    raw = session.load_settings().get("hooks")
    if not isinstance(raw, dict):
        return []
    entries = raw.get(event)
    if isinstance(entries, (str, dict)):
        entries = [entries]
    if not isinstance(entries, list):
        return []
    out: list[dict[str, Any]] = []
    for item in entries:
        if isinstance(item, str) and item.strip():
            out.append({"command": item.strip(), "timeout_s": DEFAULT_TIMEOUT_S})
        elif isinstance(item, dict) and isinstance(item.get("command"), str) and item["command"].strip():
            raw_t = item.get("timeout_s", DEFAULT_TIMEOUT_S)
            try:
                t = max(1.0, min(float(raw_t), MAX_TIMEOUT_S))
            except (TypeError, ValueError):
                t = DEFAULT_TIMEOUT_S
            out.append({"command": item["command"].strip(), "timeout_s": t})
    return out


def _hook_reason(stderr: Any, stdout: Any) -> str:
    """The refusal reason from a non-zero hook: stderr if it has anything, else stdout (at most 64 KiB each)."""
    for stream in (stderr, stdout):
        try:
            stream.seek(0)
            text = stream.read(64 * 1024).decode("utf-8", "replace").strip()
        except OSError:
            text = ""
        if text:
            return text[:1000]
    return ""


def run_event(event: str, payload: dict[str, Any], cwd: Path | None = None, *, blocking: bool = False) -> str | None:
    """Run all configured hooks for *event*. When *blocking* is True, the first non-zero exit returns its reason."""
    specs = configured(event)
    if not specs:
        return None
    body = (json.dumps({"event": event, **payload}, ensure_ascii=False) + "\n").encode("utf-8")
    for spec in specs:
        # Files, not pipes: a background process can keep captured pipes open after the hook exits.
        try:
            with tempfile.TemporaryFile() as stdin, \
                    tempfile.TemporaryFile() as stdout, \
                    tempfile.TemporaryFile() as stderr:
                stdin.write(body)
                stdin.seek(0)
                run_cwd = str(cwd) if cwd and cwd.is_dir() else None
                env = shellenv.clean_bundle_env(dict(os.environ))
                if osutil.IS_WINDOWS:
                    argv, tmp_script = osutil.prepare_shell_command(spec["command"])
                    job = osutil.create_process_job()
                    try:
                        proc = subprocess.Popen(
                            argv, stdin=stdin, stdout=stdout, stderr=stderr, cwd=run_cwd, env=env,
                            **osutil.popen_group_kwargs(),
                        )
                        osutil.assign_process_job(job, proc)
                        try:
                            rc = proc.wait(timeout=spec["timeout_s"])
                        except subprocess.TimeoutExpired:
                            osutil.kill_process_tree(proc, job)
                            proc.wait()
                            raise
                    finally:
                        osutil.close_process_job(job)
                        if tmp_script is not None:
                            tmp_script.unlink(missing_ok=True)
                else:
                    with subprocess.Popen(
                        spec["command"], shell=True, stdin=stdin, stdout=stdout, stderr=stderr,
                        start_new_session=True, cwd=run_cwd, env=env,
                    ) as done:
                        try:
                            rc = done.wait(timeout=spec["timeout_s"])
                        except subprocess.TimeoutExpired:
                            osutil.kill_process_tree(done)
                            done.wait()
                            raise
                reason = _hook_reason(stderr, stdout) if blocking and rc != 0 else ""
        except subprocess.TimeoutExpired:
            if blocking:
                return f"hook timed out after {spec['timeout_s']:g}s"
            continue
        except OSError as exc:
            if blocking:
                return f"hook could not run ({exc})"
            continue
        if blocking and rc != 0:
            return reason or f"hook exited with status {rc}"
    return None


def attach(agent: Any, session_dir: Path, cwd: Path) -> None:
    """Wire user hooks onto *agent* without making runtime/ depend on hooks.py."""
    sid = session_dir.name

    def pre_bash(command: str) -> str | None:
        return run_event("pre_bash", {"session": sid, "cwd": str(cwd), "command": command}, cwd=cwd, blocking=True)

    def post_bash(command: str, exit_code: int, duration_s: float) -> None:
        run_event("post_bash", {"session": sid, "cwd": str(cwd), "command": command, "exit_code": exit_code,
                                "duration_s": round(duration_s, 3)}, cwd=cwd, blocking=False)

    def post_edit(info: dict[str, Any]) -> str | None:
        return run_event(
            "post_edit",
            {
                "session": sid,
                "cwd": str(cwd),
                "action": info.get("action"),
                "path": info.get("path"),
                "rel_path": info.get("rel_path"),
                "added": info.get("added", 0),
                "removed": info.get("removed", 0),
                "no_op": bool(info.get("no_op", False)),
            },
            cwd=cwd,
            blocking=True,
        )

    def stop_check(payload: dict[str, Any]) -> str | None:
        return run_event(
            "stop_check",
            {"session": sid, "cwd": str(cwd), **payload},
            cwd=cwd,
            blocking=True,
        )

    post_edit._is_configured = lambda: bool(configured("post_edit"))  # type: ignore[attr-defined]
    stop_check._is_configured = lambda: bool(configured("stop_check"))  # type: ignore[attr-defined]

    agent.pre_bash_hook = pre_bash
    agent.post_bash_hook = post_bash
    agent.post_edit_hook = post_edit
    agent.stop_check_hook = stop_check
    run_event("on_session_start", {"session": sid, "cwd": str(cwd)}, cwd=cwd, blocking=False)
