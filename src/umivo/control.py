"""A session driven by a program instead of the terminal interface: the web and desktop interface (server.py).

A Controller owns one session's Agent. It runs each turn in a thread, as the terminal interface does (a snapshot of
the files first, the environment and instructions in front of the first message, messages typed meanwhile delivered at
the model's next step), and reports what happens as plain dicts to whoever listens. What has happened before is read
back from the journal with history(), in the same shapes.
"""
from __future__ import annotations

import base64
import codecs
import json
import os
import re
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable

from umivo import attachments, export, hooks, inputs, sandbox, session, ui
from umivo.runtime import keepalive as _keepalive, media, osutil, permissions
from umivo.runtime.agent import Agent, Cancelled, SessionBusy, cache_economics_summary, image_part
from umivo.snapshots import SnapshotError, Snapshots
from umivo.suggestions import Suggestions

OUTPUT_MAX = 20000            # characters of a command's output sent to an interface; the whole is in the session
TAIL_EVERY_S = 0.2            # how often a running command's output file is read for the interface
WATCH_EVERY_S = 0.5           # how often the journal is looked at for what another Umivo process does


def doing(event: dict[str, Any], was: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a turn is at after *event*: thinking, writing, running a command (its first line) or another tool,
    retrying, compacting; None once it ended. Events that say nothing new keep *was*.

    *label* is the description of the turn's latest step, kept while the model thinks between steps, as the
    conversation's own live line keeps it: what Activity shows, so it says what the conversation says."""
    kind = event.get("type")
    label = {"label": was["label"]} if was and was.get("label") else {}
    if kind in ("model_call", "reasoning", "tool_end", "retry_end"):
        return was if kind == "reasoning" and was and was["kind"] == "thinking" else {"kind": "thinking", **label}
    if kind == "text":
        return was if was and was["kind"] == "writing" else {"kind": "writing", **label}
    if kind == "tool_start":
        args = event.get("args") if isinstance(event.get("args"), dict) else {}
        description = args.get("description")
        description = " ".join(description.split())[:120] if isinstance(description, str) else ""
        line = description or next((ln.strip() for ln in str(args.get("command") or "").splitlines() if ln.strip()), "")
        if description:
            label = {"label": description}
        return ({"kind": "command", "text": line[:160], **label} if event.get("name") == "bash"
                else {"kind": "tool", "text": (description or "Generating image")[:160]
                      if event.get("name") == "generate_image"
                      else (description or "Searching web")[:160]
                      if event.get("name") == "web_search"
                      else (description or f"File {args.get('action') or 'edit'}: {args.get('path') or ''}")[:160]
                      if event.get("name") == "file_edit"
                      else (description or f"Browser: {args.get('action') or 'action'}")[:160]
                      if event.get("name") == "browser"
                      else str(event.get("name") or ""), **label})
    if kind == "retry":
        return {"kind": "retrying", **label}
    if kind == "compaction_start":
        return {"kind": "compacting", **label}
    if kind == "approval_request":
        return {"kind": "approval", "text": str(event.get("command") or "")[:160], **label}
    if kind == "approval_resolved":
        return {"kind": "thinking", **label}
    if kind in ("turn_end", "idle", "interrupt"):
        return None
    return was

class ControlError(Exception):
    """Something the person has to know about before a turn can start; the message is for them, *detail* (what a
    tool said) for a bug report."""

    def __init__(self, message: str = "", detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


def clip(text: str, limit: int = OUTPUT_MAX) -> str:
    if len(text) <= limit:
        return text
    return text[: limit // 2] + f"\n… {len(text) - limit:,} characters …\n" + text[-limit // 2:]


def edit_event(data: dict[str, Any], you: bool) -> dict[str, Any]:
    if data.get("viewed"):
        return {"type": "context_edit", "viewed": True, "note": ui.viewed_note(data["viewed"])}
    before, after = data.get("tokens_before"), data.get("tokens_after_est")
    return {"type": "context_edit", "you": you, "note": ui.edit_note(data),
            "tokens_before": before, "tokens_after": after}


def history(d: Path) -> list[dict[str, Any]]:
    """The session so far as the events an interface shows, from its journal. "at" is when each happened, where the
    journal says: how long a turn took is read from it."""
    out: list[dict[str, Any]] = []
    asked = 0
    # the images sent with each message, stored in order: matched to the messages by when they were sent (a rewound
    # message keeps its images in the folder, so counting the messages shown would go wrong after a rewind)
    stored = iter(export.stored_images(d))
    pictures: dict[Any, list[str]] = {}
    for ev in export.journal(d):
        if ev.get("kind") == "user" and int(ev.get("images") or 0):
            pictures[ev.get("ts")] = [p.name for p in (next(stored, None) for _ in range(int(ev["images"]))) if p]
    for e in export.timeline(d):
        k = e["kind"]
        if k == "user":
            entry = {"type": "user", "text": e["text"], "queued": bool(e.get("queued")), "images": e.get("images", 0),
                     "at": e.get("ts"), "pictures": pictures.get(e.get("ts"), [])}
            if not e.get("queued"):
                entry["n"] = asked               # which of the person's messages this is: what a rewind names
                asked += 1
            out.append(entry)
        elif k == "shared":
            out.append({"type": "shared", "text": clip(e["text"])})
        elif k == "assistant":
            out.append({"type": "assistant", "text": e["text"], "at": e.get("ts")})
        elif k == "reasoning":
            out.append({"type": "thought", "text": e["text"], "at": e.get("ts")})
        elif k == "finish":
            out.append({"type": "finish", "summary": e["summary"], "at": e.get("ts")})
        elif k == "edit":
            keys = ("tokens_before", "tokens_after_est", "before", "after", "viewed", "images_before", "images_after")
            out.append(edit_event({key: e.get(key) for key in keys}, bool(e.get("you"))))
        elif k in ("compaction", "compaction_failed"):
            out.append({"type": "compaction", "note": ui.compaction_note(e)})
        elif k == "interrupt":
            if out and out[-1]["type"] == "assistant":
                out[-1]["cut"] = True                    # what the model was writing when it was stopped
            out.append({"type": "interrupt", "at": e.get("ts")})
        elif k == "refusal":
            out.append({"type": "turn_end", "status": "stopped_refusal", "summary": ""})
        elif k == "turn_end":
            out.append({"type": "turn_end", "status": e["status"], "summary": e["summary"], "at": e.get("ts")})
        elif k == "changes":
            out.append({"type": "changes", "files": e["files"], "commit": e.get("commit"), "to": e.get("to")})
        elif k in ("bash", "apply_patch", "view_image", "generate_image", "browser", "web_search", "file_edit"):
            r = e.get("result") or {}
            args = e["args"] if "_truncated" not in e["args"] else {"command": e["args"]["_truncated"]}
            entry = {"type": "tool", "name": k, "args": args, "done": bool(r), "ok": True, "status": "",
                     "at": r.get("ts")}
            if k == "bash" and r:
                took = f"{float(r.get('duration_s') or 0):.1f}s"
                ok = r.get("exit_code") == 0 and not r.get("killed")
                entry.update(output=clip(export.bash_output(e).rstrip("\n")), ok=ok,
                             status=(f"killed after {took}" if r.get("killed") else took if ok
                                     else f"exit {r.get('exit_code')} · {took}"))
            elif k == "generate_image" and r:
                ok = r.get("ok", True) is not False
                took = f"{float(r.get('duration_s') or 0):.1f}s" if r.get("duration_s") is not None else ""
                dims = f"{r['width']}×{r['height']}" if r.get("width") and r.get("height") else ""
                rel_path = str(r.get("rel_path") or r.get("path") or "")
                status = " · ".join(p for p in (dims, took) if p) if ok else "error"
                output = (f"Saved image: {rel_path}" + (f" ({r.get('model')})" if r.get("model") else "")
                          if ok else str(r.get("error") or "Image generation failed"))
                entry.update(output=clip(output), ok=ok, status=status)
            elif k == "browser" and r:
                ok = r.get("ok", True) is not False
                took = f"{float(r.get('duration_s') or 0):.1f}s" if r.get("duration_s") is not None else ""
                act = str(r.get("action") or args.get("action") or "")
                url = str(r.get("url") or args.get("url") or "")
                rel_path = str(r.get("rel_path") or "")
                status = " · ".join(p for p in (act, took) if p) if ok else "error"
                if ok:
                    parts_out = [p for p in (f"URL: {url}" if url else "", f"Screenshot: {rel_path}" if rel_path else "") if p]
                    output = "\n".join(parts_out) or f"browser {act}: ok"
                else:
                    output = str(r.get("error") or "Browser action failed")
                entry.update(output=clip(output), ok=ok, status=status)
            elif k == "web_search" and r:
                ok = r.get("ok", True) is not False
                took = f"{float(r.get('duration_s') or 0):.1f}s" if r.get("duration_s") is not None else ""
                cnt = r.get("result_count")
                cnt_s = f"{cnt} res" if isinstance(cnt, int) else ""
                cached_s = "cached" if r.get("cached") else ""
                status = " · ".join(p for p in (cnt_s, cached_s, took) if p) if ok else "error"
                q_str = str(r.get("query") or args.get("query") or "")
                output = (f"Search: {q_str}" + (f" ({cnt} results)" if isinstance(cnt, int) else "")
                          if ok else str(r.get("error") or "Web search failed"))
                entry.update(output=clip(output), ok=ok, status=status)
            elif k == "file_edit" and r:
                ok = r.get("ok", True) is not False
                act = str(r.get("action") or args.get("action") or "edit")
                rel_path = str(r.get("rel_path") or args.get("path") or "")
                if ok:
                    if act == "edit" and r.get("added") is not None:
                        status = f"+{r.get('added', 0)} / -{r.get('removed', 0)}"
                    elif r.get("shown_lines") is not None:
                        status = f"{r['shown_lines']} lines"
                    elif r.get("total_lines") is not None:
                        status = f"{r['total_lines']} lines"
                    else:
                        status = act
                    output = f"{act}: {rel_path}" + (f" ({status})" if status and status != act else "")
                else:
                    status = "error"
                    output = str(r.get("error") or "File action failed")
                entry.update(output=clip(output), ok=ok, status=status)
            elif not r:
                entry.update(ok=False, status="stopped" if e.get("stopped") else "no result")
                if k == "bash":
                    partial = export.bash_output(e)
                    if partial:
                        entry["output"] = clip(partial)
            out.append(entry)
    return out


def item_summary(item: Any) -> dict[str, Any]:
    """One item of the transcript for the context view: what it is, how big, and how it starts. The three APIs keep
    different shapes; this reads all of them."""
    size = len(json.dumps(item, ensure_ascii=False))
    kind, texts = "note", []
    if isinstance(item, dict):
        role, typ = item.get("role"), item.get("type")
        content = item.get("content")
        blocks = content if isinstance(content, list) else []
        types = {b.get("type") for b in blocks if isinstance(b, dict)}
        if typ == "reasoning" or types & {"thinking", "redacted_thinking"} and not types & {"text", "tool_use"}:
            kind = "reasoning"
        elif typ == "function_call" or role == "assistant" and (item.get("tool_calls") or "tool_use" in types):
            kind = "call"
        elif typ == "function_call_output" or role == "tool" or "tool_result" in types:
            kind = "result"
        elif role == "user":
            kind = "user"
        elif role == "assistant":
            kind = "assistant"
        if isinstance(content, str):
            texts.append(content)
        for b in blocks:
            if isinstance(b, dict):
                texts.append(str(b.get("text") or b.get("content") or (b.get("input") or {}).get("command") or ""))
        if typ == "video_read_call_output" and isinstance(item.get("output"), dict):
            output = item["output"]
            texts.append(f"Video · {len(output.get('frames', []))} frames" + (" + audio" if output.get("audio") else ""))
        else:
            texts.append(str(item.get("output") or ""))
        texts += [str(part.get("text") or "") for part in item.get("summary") or [] if isinstance(part, dict)]
        if typ == "function_call":
            try:
                texts.append(str(json.loads(item.get("arguments") or "{}").get("command") or item.get("arguments")))
            except ValueError:
                texts.append(str(item.get("arguments")))
        for call in item.get("tool_calls") or []:
            texts.append(str((call.get("function") or {}).get("arguments") or ""))
    images = json.dumps(item).count('"input_image"') + json.dumps(item).count('"image"') if size < 5_000_000 else 0
    preview = " ".join(" ".join(t for t in texts if t).split())[:160]
    if kind == "user" and preview.startswith("[harness]"):
        kind = "note"
    return {"kind": kind, "chars": size, "preview": preview, "images": images}


said_item = ui.said_item


class Controller:
    def __init__(self, session_dir: Path, cwd: Path) -> None:
        self.dir, self.cwd = session_dir, cwd
        self.agent = Agent(session_dir)
        self.agent.log_to_stderr = False
        self.agent.observer = self.observe
        self.agent.steerable = True                # someone types here: a message can steer a running response
        hooks.attach(self.agent, session_dir, cwd)
        self.agent.start()
        session.reconcile_umivo_model(session_dir, self.agent)
        self.pending_approval: dict[str, Any] | None = None
        self._approval_event = threading.Event()
        self._approval_decision: dict[str, Any] | None = None
        self.session_grants: set[str] = set()
        self.agent.approval_hook = self._check_approval
        self.sandbox_session: sandbox.SandboxSession | None = None
        self._reattach_sandbox()
        self.fresh = not self.agent.has_initial_context()
        self.snaps = Snapshots(session_dir, Path(self.agent.cfg.get("workdir") or cwd))
        self.listeners: list[Callable[[dict[str, Any]], Any]] = []
        self.lock = threading.RLock()
        self.busy = False
        self.stopping = False
        self._interrupted_event: dict[str, Any] | None = None
        self._early_exit_hook: Callable[[], None] | None = None
        self.worker: threading.Thread | None = None
        self.queued: list[str] = []
        self.waiting: list[dict[str, Any]] = []
        self.deferred: list[tuple[str, list[tuple[str, bytes]]]] = []
        self.shell_proc: list[Any] | None = None       # the `!command` running, for Esc to stop
        self.shell_cancel: threading.Event | None = None
        self.pending: dict[str, Any] = {}       # settings chosen mid-turn take effect once it is over
        self._sandbox_reattach_pending = False
        self.tail: threading.Event | None = None          # set to stop reading the running command's output
        self._last_snap: threading.Event | None = None    # latest background snapshot, awaited by undo/rewind/branch
        self._turn_tools = 0                              # tools started in this turn (0 -> files unchanged)
        self.retry: dict[str, Any] | None = None
        self.doing: dict[str, Any] | None = None          # what a working turn is at now, for Activity to show
        self.transport_notice: dict[str, Any] | None = None
        self.seq = 0
        self.buffer: deque[dict[str, Any]] = deque(maxlen=500)   # recent events for SSE Last-Event-ID replay
        self.idle_title = session.IdleTitle()
        self.asked_at = 0.0                               # when the person last sent a message that started a turn
        self._said, self._said_at = "", -1                # the reply being streamed, and the items before it
        # Another Umivo process (the terminal, a second server) may run a turn of this session: it holds the
        # session's lock, and what it does goes into the journal. A watcher follows it for the page.
        self.elsewhere = self.locked_elsewhere()
        self.elsewhere_since: float | None = None
        self.journal_size = self._journal_size()          # how much of the journal this process has accounted for
        self.closed = False
        self._watch_stop = threading.Event()
        self.mcp_names: list[str] | None = None
        self.mcp_refresh: str | None = None
        self.suggestions = Suggestions(self.dir / ".state" / "suggestion.json", self.publish_suggestion)
        self.keepalive = _keepalive.IdleKeepAlive(
            self.agent,
            on_change=lambda st: self.emit({"type": "keepalive", "keepalive": st}),
            journal_wrapper=self._record_keepalive_journal,
        )
        try:
            marker = json.loads((self.dir / ".state" / "workbench.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            marker = {}
        self.suggestion_turn = (marker.get("turn_id") if isinstance(marker, dict)
                                and marker.get("outcome") in ("replied", "done") else None)
        threading.Thread(target=self.watch, name="umivo-watch", daemon=True).start()

    def reconcile_model(self, models: list[str] | None = None, default_model: str | None = None) -> bool:
        """Replace a removed/stale Umivo model on this session with the admin default when idle."""
        with self.lock:
            if self.closed or self.busy:
                return False
            return session.reconcile_umivo_model(self.dir, self.agent, models=models, default_model=default_model)

    def _effective_permission_mode(self) -> tuple[str, str]:
        """Return `(mode, source)` where source is `'session'`, `'settings'`, or `'default'`."""
        raw_sess = self.agent.cfg.get("permission_mode")
        if isinstance(raw_sess, str) and raw_sess.strip().lower() in permissions.PERMISSION_MODES:
            # Determine if it came strictly from global settings or session override
            global_raw = session.load_settings().get("permission_mode")
            src = "settings" if global_raw == raw_sess else "session"
            return raw_sess.strip().lower(), src
        global_raw = session.load_settings().get("permission_mode")
        if isinstance(global_raw, str) and global_raw.strip().lower() in permissions.PERMISSION_MODES:
            return global_raw.strip().lower(), "settings"
        return permissions.DEFAULT_PERMISSION_MODE, "default"

    def _reattach_sandbox(self) -> None:
        if self.sandbox_session is not None:
            try:
                self.sandbox_session.close()
            except Exception:  # noqa: BLE001
                pass
            self.sandbox_session = None
        perm_mode, _ = self._effective_permission_mode()
        self.sandbox_session = sandbox.attach(
            self.agent,
            self.dir,
            self.cwd,
            permission_mode=perm_mode,
            plan_mode=self.agent.cfg.get("plan_mode") is True,
        )

    def sync_mcp_sandbox(self) -> None:
        """If sandbox is active and MCP server availability changed (e.g. first server added mid-session),
        reattach the sandbox so its host-side McpBridge matches current config.json."""
        if self.closed or self.sandbox_session is None:
            return
        from umivo import mcp
        has_mcp = bool(mcp.servers(session.load_settings()))
        if has_mcp != (self.sandbox_session.mcp_bridge is not None):
            self._reattach_sandbox()

    def notify_mcp_changed(self, names: list[str] | None = None) -> None:
        """Notify an open session that MCP server configuration or OAuth login changed."""
        if self.closed or self.agent.remote is not None:
            return
        from umivo import mcp
        current = list(mcp.servers(session.load_settings())) if names is None else list(names)
        with self.lock:
            if not self.fresh:
                body = mcp.note(current, session.own_command() + " mcp") if current else "No MCP servers."
                self.mcp_refresh = (
                    "<context>\nMCP connections have been updated for this session. "
                    "The current server list replaces the earlier list.\n"
                    f"{body}\n</context>"
                )
            busy = bool(self.busy)
            if self.sandbox_session is not None and busy:
                self._sandbox_reattach_pending = True
        if self.sandbox_session is not None and not busy:
            self.sync_mcp_sandbox()

    def _sandbox_info(self) -> dict[str, Any]:
        if self.sandbox_session is not None:
            return {
                "enabled": True,
                "mode": self.sandbox_session.policy.mode,
                "backend": self.sandbox_session.backend.name,
                "network": self.sandbox_session.policy.network,
            }
        if os.environ.get("UMIVO_WEB_CLOUD") == "1":
            return {
                "enabled": True,
                "mode": "read-only" if self.agent.cfg.get("plan_mode") is True else "workspace",
                "backend": os.environ.get("UMIVO_WORKER_ISOLATION") or "docker",
                "network": "full",
            }
        return {"enabled": False, "mode": "off", "backend": "none", "network": "full"}

    def _check_approval(self, req: dict[str, Any]) -> dict[str, Any]:
        cmd = str(req.get("command") or "")
        cwd = str(req.get("cwd") or self.cwd)
        perm_mode, _ = self._effective_permission_mode()
        plan_on = self.agent.cfg.get("plan_mode") is True
        with self.lock:
            grants = set(self.session_grants)
        if req.get("tool") == "file_edit":
            decision = permissions.evaluate_file_edit(
                str(req.get("action") or "read"),
                str(req.get("path") or ""),
                cwd=cwd,
                permission_mode=perm_mode,
                plan_mode=plan_on,
                session_grants=grants,
            )
        else:
            decision = permissions.evaluate_command(
                cmd,
                cwd=cwd,
                permission_mode=perm_mode,
                plan_mode=plan_on,
                session_grants=grants,
            )
        if decision.action == "allow":
            return {"approved": True}
        if decision.action == "block_plan":
            return {"approved": False, "reason": decision.message}

        # Interactive confirmation required: emit SSE event and wait until user approves, denies, or cancels.
        req_id = uuid.uuid4().hex[:12]
        payload = {
            "id": req_id,
            "command": cmd[:4000],
            "cwd": cwd,
            "mode": perm_mode,
            "categories": list(decision.assessment.categories),
            "reasons": list(decision.assessment.reasons),
            "grant_key": decision.assessment.grant_key,
            "created_at": time.time(),
        }
        with self.lock:
            self.pending_approval = payload
            self._approval_decision = None
            self._approval_event.clear()
        self.emit({"type": "approval_request", **payload})

        while not self.closed and not self.stopping:
            if self._approval_event.wait(timeout=0.25):
                break
        with self.lock:
            resolved = self._approval_decision
            self.pending_approval = None
            self._approval_decision = None

        if self.closed or self.stopping or not resolved:
            self.emit({"type": "approval_resolved", "id": req_id, "decision": "cancelled"})
            return {"approved": False, "reason": "команда отменена пользователем"}

        choice = str(resolved.get("decision") or "deny")
        if choice == "allow_session":
            with self.lock:
                self.session_grants.add(decision.assessment.grant_key)
            return {"approved": True}
        if choice == "allow_once":
            return {"approved": True}
        note = str(resolved.get("note") or "").strip()
        reason = f"отклонено пользователем: {note}" if note else "команда отклонена пользователем"
        return {"approved": False, "reason": reason}

    def resolve_approval(self, req_id: str, decision: str, note: str = "") -> dict[str, Any]:
        if decision not in ("allow_once", "allow_session", "deny"):
            raise ControlError("Решение должно быть allow_once, allow_session или deny.")
        with self.lock:
            cur = self.pending_approval
            if not cur or (req_id and cur.get("id") != req_id):
                raise ControlError("Нет активного запроса на подтверждение команды.")
            self._approval_decision = {"id": cur["id"], "decision": decision, "note": note[:500]}
            self._approval_event.set()
            resolved_id = cur["id"]
        self.emit({"type": "approval_resolved", "id": resolved_id, "decision": decision})
        return {"ok": True, "id": resolved_id, "decision": decision}

    def approve_plan(self, message: str = "") -> dict[str, Any]:
        """Leave Plan Mode, restore workspace sandbox, and start implementing the approved plan."""
        text = message.strip() or "План утверждён. Переходи к реализации по шагам."
        # An approval is a single transition, even when two windows try at once.
        with self.lock:
            if self.closed:
                raise ControlError("This session has been closed.")
            if self.busy:
                raise ControlError("Дождитесь завершения текущего ответа перед утверждением плана.")
            if self.agent.cfg.get("plan_mode") is not True:
                raise ControlError("Режим плана уже выключен.")
            self.configure("plan_mode", False)
            try:
                return self.send(text)
            except ControlError:
                # A rejected send (credentials, another window, etc.) must not leave writes enabled.
                self.configure("plan_mode", True)
                raise

    def close(self) -> None:
        self.closed = True
        self.idle_title.cancel()
        self._watch_stop.set()
        self._approval_event.set()
        self.suggestions.cancel()
        self.keepalive.stop(None, notify=False)
        self.agent.close()
        if self.sandbox_session is not None:
            self.sandbox_session.close()
            self.sandbox_session = None

    # ---- what listeners get --------------------------------------------------------------------------------------- #
    def emit(self, event: dict[str, Any]) -> None:
        if event.get("type") == "turn_end":
            self.suggestion_turn = uuid.uuid4().hex if event.get("status") in ("replied", "done") else None
            try:
                session._atomic_write_json(self.dir / ".state" / "workbench.json",
                                           {"outcome": event.get("status"), "time": time.time(),
                                            "turn_id": self.suggestion_turn,
                                            "summary": str(event.get("summary") or "")[:300]})
            except OSError:
                pass  # An optional inbox marker must not make an otherwise completed turn fail.
        with self.lock:
            kind = event.get("type")
            if kind == "retry":
                self.retry = dict(event)
            elif kind in ("model_call", "text", "reasoning", "tool_start", "retry_end", "turn_end",
                          "transport_fallback"):
                self.retry = None
            self.doing = doing(event, self.doing)
            if kind == "transport_fallback":
                self.transport_notice = dict(event)
            elif kind in ("model_call", "turn_end"):
                self.transport_notice = None
            self.seq += 1
            event = {**event, "seq": self.seq}
            self.buffer.append(event)
            listeners = list(self.listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception:  # noqa: BLE001  (an interface that went away must not stop the turn)
                pass

    def replay_after(self, last_seq: int) -> list[dict[str, Any]] | None:
        """Events emitted after *last_seq* when still in the ring buffer, or None if the gap is too old."""
        with self.lock:
            if last_seq < 0 or last_seq > self.seq:
                return None
            if last_seq == self.seq:
                return []
            if not self.buffer or self.buffer[0]["seq"] > last_seq + 1:
                return None
            return [ev for ev in self.buffer if ev["seq"] > last_seq]

    def state(self) -> dict[str, Any]:
        """What an interface shows around the conversation: the model, the context, the cost."""
        cfg, m = self.agent.cfg, self.agent.meta
        info = session.info(self.dir)
        with self.lock:
            queued = [export.without_skills(text) for text in self.queued]
            waiting = [dict(e, text=export.without_skills(e["text"])) for e in self.waiting]
            pending_approval = dict(self.pending_approval) if self.pending_approval else None
        perm_mode, perm_source = self._effective_permission_mode()
        return {"id": self.dir.name, "title": info.get("title") or "", "cwd": str(self.cwd), "busy": self.busy,
                "title_pending": self.idle_title.pending,
                **session.copy_path_fields(self.dir),
                "project": session.project_path(info), "stopping": self.stopping,
                "retry": self.retry, "transport_notice": self.transport_notice,
                "elsewhere": bool(self.elsewhere and not self.busy),
                "pinned": bool(info.get("pinned")), "archived": bool(info.get("archived")),
                "image_max_bytes": attachments.budget(cfg),
                "model": cfg.get("model"), "reasoning_effort": cfg.get("reasoning_effort"),
                "efforts": session.model_efforts(cfg, self.pending.get("model") or cfg.get("model")),
                "compaction": cfg.get("compaction"), "progress_updates": cfg.get("progress_updates") is True,
                "next_question": cfg.get("next_question") is True, "suggestion_turn": self.suggestion_turn,
                "permission_mode": perm_mode, "permission_source": perm_source,
                "plan_mode": cfg.get("plan_mode") is True,
                "pending_approval": pending_approval,
                "sandbox_active": self._sandbox_info(),
                "provider": cfg.get("provider") or "openai-responses", "models_scope": ui.models_scope(cfg),
                # which saved connection it runs on: the picker keeps recent and favorite models per connection
                "connection": cfg.get("connection_id") or "current",
                "connection_name": ui.connection_name(cfg),
                "account": self.account(), "service": ui.service_text(cfg, str(m.get("auth") or "")),
                "context_tokens": m.get("last_context_tokens") or 0, "context_window": cfg.get("context_window"),
                "context_share": ui.context_share(self.agent), "cost": ui.cost_text(self.agent, long=False),
                "keepalive": self.keepalive.status(),
                "cache_economics": cache_economics_summary(m),
                "model_calls": m.get("model_calls", 0),
                "since": self.asked_at if self.busy else self.elsewhere_since if self.elsewhere else None,
                "steer": bool(hasattr(self.agent.provider, "steerable") and self.agent.provider.steerable(self.agent)),
                "commands": m.get("bash_calls", 0), "items": len(self.agent.items),
                "undo_off": self.snaps.disabled, "queued": queued,
                "queued_messages": waiting, "pending": dict(self.pending)}

    def invalidate_suggestion(self, *, persist: bool = True) -> None:
        self.suggestions.cancel()
        self.suggestion_turn = None
        if not persist:
            return
        path = self.dir / ".state" / "workbench.json"
        try:
            marker = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(marker, dict):
                return
            marker.pop("turn_id", None)
            session._atomic_write_json(path, marker)
        except (OSError, ValueError):
            pass

    def suggest(self, turn: str, *, cancel: bool = False) -> dict[str, Any]:
        with self.lock:
            if not turn or turn != self.suggestion_turn:
                return {"turn": turn, "status": "stale", "text": ""}
            if cancel:
                self.suggestions.cancel(turn)
                return {"turn": turn, "status": "cancelled", "text": ""}
            if self.closed or self.busy or self.elsewhere or self.agent.cfg.get("next_question") is not True:
                return {"turn": turn, "status": "disabled", "text": ""}
            return self.suggestions.request(turn, self.agent.cfg, history(self.dir))

    def publish_suggestion(self, result: dict[str, Any]) -> None:
        with self.lock:
            if (not self.closed and not self.busy and result["turn"] == self.suggestion_turn
                    and self.agent.cfg.get("next_question") is True):
                self.emit({"type": "suggestion", **result})

    def account(self) -> str:
        """How this session signs its requests, in the page's words: the terminal's commands are not where a person
        in the browser signs in, and a service of its own address that needs no key is not "not signed in"."""
        text = ui.plan_text(self.agent)
        if session.credentials_problem(self.agent.cfg) is None and (text.startswith("Not signed in")
                                                                     or text.endswith(("no API key", ui.NAME_A_KEY))):
            return f"Using {self.agent.cfg.get('api_base') or 'the configured service'}"
        return (text.replace("/login, or set", "sign in under Settings, or set")
                .replace("no key: umivo login anthropic", "no key: add one under Settings"))

    # ---- another process at work on this session ------------------------------------------------------------------ #
    def _journal_size(self) -> int:
        try:
            return (self.dir / "log" / "journal.jsonl").stat().st_size
        except OSError:
            return 0

    def locked_elsewhere(self) -> bool:
        """Whether another Umivo process runs a turn of this session now: it holds the session's lock. Looked at
        with a shared lock let go at once, and only when there is reason to (see watch), since the other process
        could not take the lock in the moment this one holds it."""
        if self.busy:
            return False
        return osutil.is_file_locked(osutil.session_lock_path(self.dir))

    def mine(self) -> None:
        """What this process wrote to the journal is not another's work."""
        self.journal_size = self._journal_size()

    def _record_keepalive_journal(self, fn: Callable[[], None]) -> None:
        """Write a keep-alive journal record and advance journal_size atomically under self.lock so watch() never
        misidentifies our own keep-alive ping as an external Umivo process."""
        with self.lock:
            fn()
            self.mine()

    def watch(self) -> None:
        """Follow another process's turn: when the journal grows while nothing runs here, the page gets the session
        again as it now is ("external"), with whether that turn still runs; once it ends, this agent takes up its
        transcript, so the next message here goes on from it."""
        while not self.closed and not self._watch_stop.wait(WATCH_EVERY_S):
            if self.busy:
                continue
            size = self._journal_size()
            if size == self.journal_size and not self.elsewhere:
                continue
            was = self.elsewhere
            now = self.locked_elsewhere()
            if size == self.journal_size and now == was:
                continue
            with self.lock:
                if self.busy or self.closed:
                    continue
                size = self._journal_size()
                if size == self.journal_size and now == self.elsewhere:
                    continue
                try:
                    shown = history(self.dir)
                except (OSError, ValueError):      # a line half written as it was read: looked at again next time
                    continue
                self.invalidate_suggestion(persist=False)
                self.journal_size = size
                self.elsewhere = now
                if not now:
                    self.agent.sync()
                    self.fresh = not self.agent.has_initial_context()
                asks = [e for e in shown if e["type"] == "user" and not e.get("queued")]
                self.elsewhere_since = ((asks[-1].get("at") if asks else None) or time.time()) if now else None
                self.emit({"type": "external", "state": self.state(), "history": shown, "done": was and not now})

    def observe(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "model_call":
            self._said, self._said_at = "", len(self.agent.items)
            self.emit({"type": "model_call", "turn": data.get("turn")})
        elif kind == "stream":
            if self.retry:
                self.emit({"type": "retry_end"})
            event, d = data["event"], data["data"]
            if event == "response.output_text.delta":
                self._said += d.get("delta", "")
                self.emit({"type": "text", "delta": d.get("delta", "")})
            elif event in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                self.emit({"type": "reasoning", "delta": d.get("delta", "")})
            elif event in ("response.output_item.done", "response.completed",
                           "response.reasoning_summary_part.done", "response.reasoning_text.done"):
                self.emit({"type": "block_end"})
        elif kind == "tool_start":
            self._turn_tools += 1
            self.emit({"type": "tool_start", "name": data["name"], "args": data["args"]})
            if data["name"] == "bash":
                self.follow_output()
        elif kind == "tool_end":
            if self.tail:
                self.tail.set()
            output, ok, status = str(data["result"]), True, ""
            if data["name"] == "bash":
                output, ok, status = ui.bash_parts(output)
            elif data["name"] == "generate_image":
                ok = not output.startswith("generate_image:")
                if ok:
                    m = re.search(r"\((\d+x\d+),\s*[^,]+,\s*[^,]+,\s*model:\s*[^,]+,\s*([\d.]+s)\)", output)
                    status = f"{m.group(1).replace('x', '×')} · {m.group(2)}" if m else "ok"
                else:
                    status = "error"
            elif data["name"] == "browser":
                ok = not output.startswith("browser:")
                act = str((data.get("args") or {}).get("action") or "")
                status = (act or "ok") if ok else "error"
            elif data["name"] == "web_search":
                ok = not output.startswith("web_search:")
                if ok:
                    first_line = output.partition("\n")[0]
                    m = re.search(r"\((\d+)\s+results,\s*([\d.]+s)(,\s*cached)?\)$", first_line)
                    status = f"{m.group(1)} res · {'cached · ' if m.group(3) else ''}{m.group(2)}" if m else "ok"
                else:
                    status = "error"
            elif data["name"] == "file_edit":
                ok = not output.startswith("file_edit:")
                act = str((data.get("args") or {}).get("action") or "")
                if ok:
                    first_line = output.partition("\n")[0]
                    m_ed = re.search(r"\(\+(\d+)/-(\d+) lines", first_line)
                    m_rd = re.search(r"\(lines \d+-\d+ of (\d+)\)", first_line)
                    m_wr = re.search(r"\((\d+) lines,", first_line)
                    if m_ed:
                        status = f"+{m_ed.group(1)} / -{m_ed.group(2)}"
                    elif m_wr:
                        status = f"{m_wr.group(1)} lines"
                    elif m_rd:
                        status = f"{m_rd.group(1)} lines"
                    else:
                        status = act or "ok"
                else:
                    status = "error"
            self.emit({"type": "tool_end", "name": data["name"], "output": clip(output), "ok": ok, "status": status})
        elif kind == "compaction_start":
            self.emit({"type": kind})
        elif kind in ("compaction", "compaction_failed"):
            self.emit({"type": "compaction", "note": ui.compaction_note(data), "state": self.state()})
        elif kind == "transcript_edit":
            self.emit({**edit_event(data, data.get("when") == "between turns"), "state": self.state()})
        elif kind == "delivered":
            text = str(data.get("text", ""))
            with self.lock:
                entry = self.forget_waiting(text, "steer")
                pictures = [export.store_image(self.dir, base64.b64decode(p["image_url"].split(",", 1)[1])).name
                            for p in data.get("images", [])]
            self.emit({"type": "user", "text": export.without_skills(text), "queued": True,
                       "queue_id": entry.get("id") if entry else None, "images": len(pictures), "pictures": pictures})
        elif kind == "retry":
            self._said = ""                               # the call streams the whole reply again
            self.emit({"type": "retry", **data})
        elif kind == "transport_fallback":
            self._said = ""
            self.emit({"type": kind, **data})

    def follow_output(self) -> None:
        """While a command runs, pass on what it prints. The runtime writes a command's output to a file of its own
        as it comes; that file is read here, so the runtime does not have to know anybody is watching."""
        out_dir = self.agent.out_dir
        try:
            before = set(os.listdir(out_dir))
        except OSError:
            return
        stop = self.tail = threading.Event()

        def read() -> None:
            path, sent, skipped = None, 0, False
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            while sent < OUTPUT_MAX:
                done = stop.wait(TAIL_EVERY_S)
                if path is None:
                    try:
                        new = sorted(set(os.listdir(out_dir)) - before)
                    except OSError:
                        new = []
                    path = out_dir / new[-1] if new else None
                if path is not None:
                    try:
                        with open(path, "rb") as f:
                            f.seek(decoder_pos[0])
                            raw = f.read(OUTPUT_MAX * 4)
                    except OSError:
                        raw = b""
                    decoder_pos[0] += len(raw)
                    text = decoder.decode(raw)
                    if not skipped and "\n" in text:       # the file's first line is the command itself
                        text, skipped = text.split("\n", 1)[1], True
                    elif not skipped:
                        text = ""
                    if text and not done:
                        sent += len(text)
                        self.emit({"type": "tool_output", "delta": text})
                if done:
                    return

        decoder_pos = [0]
        threading.Thread(target=read, name="umivo-tail", daemon=True).start()

    # ---- turns ---------------------------------------------------------------------------------------------------- #
    def send(self, text: str, images: list[tuple[str, bytes]] | None = None, mode: str = "steer",
             recordings: list[dict] | None = None) -> str:
        """Start a turn, steer the running one, or defer a separate turn until it finishes.
        Returns "started" or "queued". Raises ControlError when there is nothing to sign a request with."""
        if mode not in ("steer", "queue"):
            raise ControlError("Message mode must be steer or queue.")
        text = text.strip()
        if not text and not images and not recordings:
            raise ControlError("The message is empty.")
        text = text or ("(see the recording)" if recordings else "(see the image)")
        with self.lock:
            if self.closed:
                raise ControlError("This session has been closed.")
            if self.busy:
                if recordings:
                    raise ControlError("Wait for this turn to finish before sending a recording.")
                parts = [image_part(data) for _, data in images or []]
                attachments = [{"name": name, "picture": export.store_image(self.dir / ".state" / "queue", data).name}
                               for name, data in images or []]
                self.queued.append(text)
                self.waiting.append({"id": uuid.uuid4().hex, "text": text, "mode": mode, "images": attachments})
                if mode == "queue":
                    self.deferred.append((text, list(images or [])))
                else:
                    self.agent.queue_message(text, [p for p in parts if p])
                self.emit({"type": "queue_changed", "state": self.state()})
                return "queued"
            if self.locked_elsewhere():
                self.elsewhere = True
                raise ControlError("The model is working on this session in another Umivo window or terminal. "
                                   "Your message stays in the input: send it once that turn is done.")
            problem = session.credentials_problem(self.agent.cfg)
            if problem:
                raise ControlError(problem)
            session.reconcile_umivo_model(self.dir, self.agent)
            if recordings and not media.supported(self.agent.cfg):
                raise ControlError("Choose GPT-6.3 Astra on the Responses API to send recordings.")
            self.invalidate_suggestion()
            self.keepalive.stop(None, notify=False, clear_reason=True)
            self.agent.reset_cancel()
            self.stopping = False
            self.idle_title.cancel()
            self.busy = True
            self.asked_at = time.time()
        self.emit({"type": "user", "text": export.without_skills(text), "images": len(images or []),
                   "n": len(self.asked())})
        self.worker = threading.Thread(target=self.work, args=(text, images or [], recordings), name="umivo-turn", daemon=True)
        self.worker.start()
        return "started"

    def forget_waiting(self, text: str, mode: str, latest: bool = False) -> dict[str, Any] | None:
        """Delivery and withdrawal must not consume an identical message queued in the other mode."""
        indices = range(len(self.waiting) - 1, -1, -1) if latest else range(len(self.waiting))
        entry = next((self.waiting.pop(i) for i in indices
                      if self.waiting[i]["text"] == text and self.waiting[i]["mode"] == mode), None)
        if entry is not None and text in self.queued:
            self.queued.remove(text)
        return entry

    def unqueue(self, text: str, queue_id: str = "") -> None:
        """An ID identifies a particular follow-up even when several have identical text."""
        with self.lock:
            entry = next((e for e in self.waiting if e["id"] == queue_id), None) if queue_id else None
            if queue_id and entry is None:
                raise ControlError("The model has read it already.")
            if not queue_id and text not in self.queued:
                text = next((t for t in reversed(self.queued) if export.without_skills(t) == text), text)
            if entry is not None:
                text = entry["text"]
            if entry is None or entry["mode"] == "queue":
                deferred = [e for e in self.waiting if e["mode"] == "queue"]
                index = next((i for i in range(len(self.deferred) - 1, -1, -1)
                              if (deferred[i]["id"] == queue_id if queue_id else self.deferred[i][0] == text)), None)
                if index is not None:
                    del self.deferred[index]
                    removed = deferred[index] if index < len(deferred) else None
                    if removed:
                        self.waiting.remove(removed)
                    self.queued.remove(text)
                    self.emit({"type": "unqueued", "text": export.without_skills(text),
                               "queue_id": removed["id"] if removed else None,
                               "state": self.state()})
                    return
                if entry is not None and entry["mode"] == "queue":
                    raise ControlError("The model has read it already.")
            if entry is not None:
                matches = [e for e in self.waiting if e["mode"] == "steer" and e["text"] == text]
                if not matches:
                    raise ControlError("The model has read it already.")
                if matches[-1] is not entry:
                    raise ControlError("Take back the newest matching message first.")
            if text not in self.queued or not self.agent.unqueue(text):
                raise ControlError("The model has read it already.")
            removed = self.forget_waiting(text, "steer", latest=True)
            self.emit({"type": "unqueued", "text": export.without_skills(text),
                       "queue_id": removed["id"] if removed else None,
                       "state": self.state()})

    def name(self) -> None:
        """The session's name, from its first exchange, when the person has not given it one."""
        if self.closed:
            return
        title = session.auto_title(self.dir)
        if title and not self.closed:
            self.emit({"type": "title", "title": title})

    def asked(self) -> list[dict[str, Any]]:
        """The messages the person sent as turns (not the ones delivered mid-turn), oldest first."""
        return [e for e in export.timeline(self.dir) if e["kind"] == "user" and not e.get("queued")]

    def work(self, text: str, images: list[tuple[str, bytes]], recordings: list[dict] | None = None) -> None:
        replied = False
        try:
            message: str | None = text
            while message:
                if not (self.turn(message, images, recordings) if recordings else self.turn(message, images)):
                    break
                replied = True
                recordings = None
                with self.lock:
                    leftovers = self.agent.take_pending(limit=1)
                    message, parts = leftovers[0] if leftovers else (None, [])
                    mode = "steer"
                    images = [("image", base64.b64decode(p["image_url"].split(",", 1)[1])) for p in parts]
                    if message is None and self.deferred:
                        message, images = self.deferred.pop(0)
                        mode = "queue"
                        parts = [image_part(data) for _, data in images]
                        parts = [p for p in parts if p]
                    if message:
                        entry = self.forget_waiting(message, mode)
                        self.emit({"type": "user", "text": export.without_skills(message), "images": len(images),
                                   "queue_id": entry.get("id") if entry else None,
                                   "pics": [p["image_url"] for p in parts], "n": len(self.asked())})
                    else:
                        break
        finally:
            if self.tail:
                self.tail.set()
            with self.lock:
                self.mine()
                self.busy = False
                self.stopping = False
                leftover_pending = self.agent.take_pending()
                if leftover_pending or self.deferred:
                    # A failed turn must not leave steer/follow-up messages trapped in agent.pending or discard them.
                    returned_texts = [export.without_skills(t) for t, _ in leftover_pending] + [
                        export.without_skills(t) for t, _ in self.deferred
                    ]
                    returned_imgs = [
                        {"name": "image", "data": p["image_url"].split(",", 1)[1], "url": p["image_url"]}
                        for _, parts in leftover_pending for p in parts if isinstance(p, dict) and p.get("image_url")
                    ] + [
                        {"name": name, "data": base64.b64encode(data).decode("ascii"),
                         "url": (image_part(data) or {}).get("image_url")}
                        for _, images in self.deferred for name, data in images
                    ]
                    self.emit({"type": "returned", "texts": returned_texts, "images": returned_imgs})
                self.queued.clear()
                self.waiting.clear()
                self.deferred.clear()
                problem = self.apply_pending()
                if replied and not self.closed:
                    self.idle_title.schedule(self.name)
                state = self.state()
                # A visible "Stopped" receipt must mean rewind is safe, not that cleanup is still busy.
                stopped, self._interrupted_event = self._interrupted_event, None
                hook, self._early_exit_hook = self._early_exit_hook, None
                if stopped is not None:
                    self.emit({**stopped, "state": state})
                self.emit({"type": "idle", "state": state, **({"problem": problem} if problem else {})})
            # Run after idle, so a message sent during a slow hook starts its own turn instead of slipping into a later
            # request.
            if hook is not None:
                hook()

    def apply_pending(self) -> str | None:
        """The connection, model, or effort chosen while the turn ran, set now that it is over."""
        pending, self.pending = self.pending, {}
        reattach, self._sandbox_reattach_pending = self._sandbox_reattach_pending, False
        order = {"connection": 0, "model": 1, "reasoning_effort": 2}
        err_msg: str | None = None
        for key, value in sorted(pending.items(), key=lambda kv: order.get(kv[0], 3)):
            if key == "reasoning_effort":
                value = session.fit_effort(value, session.model_efforts(self.agent.cfg))
            try:
                self.configure(key, value)
            except ControlError as exc:
                err_msg = str(exc)
                break
        if reattach and not self.closed:
            self._reattach_sandbox()
        return err_msg

    def turn(self, text: str, images: list[tuple[str, bytes]], recordings: list[dict] | None = None) -> bool:
        self.keepalive.stop(None, notify=False, clear_reason=True)
        self.sync_mcp_sandbox()
        self.agent.sync()                    # turns run meanwhile by another Umivo on this session come first
        self.fresh = not self.agent.has_initial_context()
        asked, at, sent = export.without_skills(text), len(self.agent.items), time.time()
        snap: dict[str, Any] = {}
        self._turn_tools = 0

        def record(commit: str | None) -> None:
            snap["commit"] = commit
            with self.lock:
                self.save_messages(self.messages()
                                   + [{"items": at, "commit": commit, "text": asked[:4000], "time": sent}])
        # the snapshot of the files is taken while the model is first called: commands wait for it, the model does not
        ready = self.snaps.checkpoint_async(asked.splitlines()[0][:80], record)
        self._last_snap = ready
        self.agent.tools_gate = ready
        parts = []
        for _, data in images:
            export.store_image(self.dir, data)
            parts.append(image_part(data))
        parts.extend(recordings or [])
        was_fresh = self.fresh
        if self.fresh:
            trusted = self.agent.cfg.get("project_instructions", True) is not False
            # A chat can sit open while the repository changes. Resolve its root at send time.
            ctx_prefix = session.context_block(self.cwd, project=trusted, remote=self.agent.cfg.get("remote"),
                                               mcp_names=self.mcp_names, chat_dir=self.dir)
            self.agent._pending_context_prefix_len = len(ctx_prefix)
            text = ctx_prefix + text
            self.fresh = False
        elif self.mcp_refresh is not None:
            text = self.mcp_refresh + "\n\n" + text
        self.mcp_refresh = None
        t0 = time.time()
        kept: dict[str, Any] | None = None

        def post_turn(status: str, elapsed: float) -> None:
            hooks.run_event("post_turn", {"session": self.dir.name, "cwd": str(self.cwd), "status": status,
                                          "elapsed_s": round(elapsed, 1)}, cwd=self.cwd, blocking=False)

        def stopped() -> None:
            # Run by submit() while it still holds the session lock: saved after that, this could replace the turn
            # another window had started meanwhile.
            # The part of a reply on screen when it was stopped stays in the conversation, for the model too: what
            # the person read and answers is what the model goes on from. A call that had ended put its own there.
            nonlocal kept
            cut = self._said.strip() if len(self.agent.items) == self._said_at else ""
            kept = said_item(self.agent.provider.name, cut) if cut else None
            if kept:
                self.agent.journal("assistant", text=cut)
            self.agent.interrupted()
            if kept:
                self.agent.items.append(kept)
                self.agent.save_transcript()
                self.agent.save_meta()

        try:
            status, summary = self.agent.submit(text, [p for p in parts if p], clear_cancel=False, on_cancel=stopped)
        except (Cancelled, KeyboardInterrupt):
            elapsed = time.time() - t0
            if was_fresh and not self.agent.items:
                self.fresh = True
                self.agent._pending_context_prefix_len = None
            self._said = ""
            pending = self.agent.take_pending()
            with self.lock:
                deferred, self.deferred = self.deferred, []
            pending += [(text, [p for _, data in images if (p := image_part(data))]) for text, images in deferred]
            dropped = [export.without_skills(text) for text, _ in pending]
            returned_images = [{"name": "image", "data": p["image_url"].split(",", 1)[1], "url": p["image_url"]}
                               for _, parts in pending for p in parts]
            # Never block stop on an unfinished initial snapshot, and skip diffing when no tool ran in this turn.
            if ready.is_set() and self._turn_tools > 0:
                self.report_changes(snap.get("commit"))
            # the person's own messages as typed go back to the input (not_sent also holds shared `!` output)
            self._interrupted_event = {"type": "turn_end", "status": "interrupted", "summary": "",
                                       "not_sent": dropped,
                                       "give_back": [export.without_skills(t) for t in self.queued],
                                       "returned_images": returned_images, "kept": bool(kept)}
            self._early_exit_hook = lambda: post_turn("interrupted", elapsed)
            return False
        except SessionBusy:
            elapsed = time.time() - t0
            ready.wait()
            # Clean up the ghost checkpoint/message record and restore `fresh` so rewind indices stay aligned.
            self.fresh = was_fresh
            if snap.get("commit"):
                try:
                    self.snaps.drop(str(snap["commit"]))
                except Exception:  # noqa: BLE001
                    pass
            with self.lock:
                msgs = self.messages()
                if msgs and msgs[-1].get("time") == sent and msgs[-1].get("items") == at:
                    self.save_messages(msgs[:-1])
            # taken by another process just now: the message was not sent, and goes back to the input
            self.elsewhere = True
            self.emit({"type": "turn_end", "status": "error", "not_sent": [asked], "give_back": [asked],
                       "summary": "The model is working on this session in another Umivo window or terminal; "
                                  "your message was not sent."})
            self._early_exit_hook = lambda: post_turn("error", elapsed)
            return False
        except Exception as exc:  # noqa: BLE001
            elapsed = time.time() - t0
            if was_fresh and not self.agent.items:
                self.fresh = True
                self.agent._pending_context_prefix_len = None
            ready.wait()
            self.report_changes(snap.get("commit"))
            self.emit({"type": "turn_end", "status": "error", "summary": repr(exc)})
            self._early_exit_hook = lambda: post_turn("error", elapsed)
            return False
        finally:
            self.agent.tools_gate = None
        ready.wait()
        self.report_changes(snap.get("commit"))
        elapsed = time.time() - t0
        elapsed_s = round(elapsed, 1)
        self.emit({"type": "turn_end", "status": status, "summary": summary if status != "replied" else "",
                   "elapsed_s": elapsed_s, "plan_mode": self.agent.cfg.get("plan_mode") is True})
        post_turn(status, elapsed)
        return status in ("replied", "done")

    def report_changes(self, commit: str | None) -> None:
        """After a turn: which files it changed, kept in the journal so the conversation shows it again later."""
        if not commit or self.snaps.disabled:
            return
        try:
            found = self.snaps.diff(commit, max_chars=0)
            self.snaps.finish(commit, found["to"])
        except SnapshotError:
            return
        if found["files"]:
            self.agent.journal("changes", files=found["files"][:200], commit=commit, to=found["to"])
            self.emit({"type": "changes", "files": found["files"][:200], "commit": commit, "to": found["to"]})

    def messages(self) -> list[dict[str, Any]]:
        try:
            return json.loads((self.dir / "messages.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return []

    def save_messages(self, records: list[dict[str, Any]]) -> None:
        """messages.json, as the terminal interface keeps it: what a rewind and an undo go back to."""
        session._atomic_write_json(self.dir / "messages.json", records)

    def interrupt(self) -> None:
        with self.lock:
            shell = None if self.shell_proc is None else list(self.shell_proc)
            if self.shell_cancel is not None:
                self.shell_cancel.set()
        if shell is not None:
            if shell:
                inputs.stop_shell(shell[0])
            return
        with self.lock:
            if not self.busy:
                return
            first = not self.stopping
            self.stopping = True
        if first:
            self.emit({"type": "stopping"})
        self._approval_event.set()
        self.agent.cancel()

    def _wait_snapshot(self) -> None:
        snap = self._last_snap
        if snap is not None:
            snap.wait()

    def idle(self) -> None:
        if self.busy:
            raise ControlError("This waits until the model is done.")

    # ---- the person's own commands -------------------------------------------------------------------------------- #
    def shell(self, command: str, share: bool = True) -> dict[str, Any]:
        """`!command`: run in the person's shell, in the working directory; the model gets the output with the next
        message unless *share* is off. The words the model reads are the terminal interface's."""
        command = command.strip()
        if not command:
            raise ControlError("There is no command.")
        box: list[Any] = []
        cancel = threading.Event()
        with self.lock:
            if self.shell_proc is not None:
                raise ControlError("A shell command is already running. Stop it before starting another.")
            self.invalidate_suggestion()
            self.shell_proc, self.shell_cancel = box, cancel

        def started(proc: Any) -> None:
            with self.lock:
                box.append(proc)
            if cancel.is_set():
                inputs.stop_shell(proc)

        try:
            self.emit({"type": "shell_start", "command": command})
            info = self.agent.cfg.get("remote")
            raw_limit = self.agent.cfg.get("tool_output_max_chars")
            limit = 40000 if raw_limit is None else int(raw_limit)
            rc, output = inputs.run_shell(command, self.cwd, limit,
                                          started=started, **({"remote": info} if info else {}))
        finally:
            with self.lock:
                self.shell_proc = self.shell_cancel = None
        if cancel.is_set() or (box and box[0].returncode is not None and box[0].returncode < 0):
            output += "\n[stopped]"
        if share:
            shared = f"I ran this command myself:\n$ {command}\n{output.rstrip()}\n[exit {rc}]"
            with self.lock:
                if self.busy:
                    self.agent.queue_message(shared)
                else:
                    try:
                        self.agent.add_user_context(shared)
                    except SessionBusy:
                        # another window runs a turn of this session: its transcript is not this one's to write now
                        share, self.elsewhere = False, True
                    else:
                        self.mine()
        event = {"type": "shell", "command": command, "rc": rc, "output": clip(output.rstrip("\n")), "shared": share}
        self.emit(event)
        return event

    def changes(self, commit: str | None = None, to: str | None = None) -> dict[str, Any]:
        """A diff of the working directory: between two checkpoints of a turn, or (with neither) since the person's
        last message, which is what undo() would put back."""
        self._wait_snapshot()
        if self.snaps.disabled:
            return {"off": self.snaps.disabled, "files": [], "patch": "", "label": ""}
        label = ""
        if commit is None:
            entries = self.snaps.entries()
            if not entries:
                return {"files": [], "patch": "", "label": ""}
            commit, label = entries[-1]["commit"], entries[-1]["label"]
        try:
            return {**self.snaps.diff(commit, to), "label": label}
        except SnapshotError as exc:
            raise ControlError("The saved checkpoint for these changes could not be read, so they cannot be shown "
                               "here. The Git panel still shows the folder's uncommitted changes.",
                               detail=str(exc)) from None

    def _require_idle_and_unlocked(self) -> None:
        with self.lock:
            if self.closed:
                raise ControlError("This session has been closed.")
            if self.busy:
                raise ControlError("This waits until the model is done.")
            if self.locked_elsewhere():
                self.elsewhere = True
                raise ControlError("The model is working on this session in another Umivo window or terminal.")

    def undo(self) -> dict[str, Any]:
        """Put the files back as they were before the person's last message; the model is told with the next one."""
        self._require_idle_and_unlocked()
        self.agent.sync()
        self.fresh = not self.agent.has_initial_context()
        self.invalidate_suggestion()
        self._wait_snapshot()
        if self.snaps.disabled:
            raise ControlError(self.snaps.disabled)
        entries = self.snaps.entries()
        if not entries:
            raise ControlError("Nothing to undo in this session.")
        try:
            last, done = self.snaps.undo(require_end=True) or (entries[-1], [])
        except SnapshotError as exc:
            raise ControlError(f"The files could not be restored: {exc}") from None
        if done:
            files = ", ".join(p for _, p in done[:20]) + (f" and {len(done) - 20} more" if len(done) > 20 else "")
            self.agent.notes.append(f"[harness] the user undid the file changes made since their message "
                                    f"“{last['label']}”; these files are back to their earlier state: {files}.")
        return {"label": last["label"], "files": [{"status": s, "path": p} for s, p in done]}

    def revert_files(self, paths: list[str]) -> dict[str, Any]:
        """Put some of the files back as they were before the person's last message (a part of undo()); the model
        is told with the next message, in the words undo uses."""
        self._require_idle_and_unlocked()
        self.agent.sync()
        self.fresh = not self.agent.has_initial_context()
        self.invalidate_suggestion()
        self._wait_snapshot()
        if self.snaps.disabled:
            raise ControlError(self.snaps.disabled)
        entries = self.snaps.entries()
        if not entries:
            raise ControlError("There is no checkpoint to put these files back to.")
        last = entries[-1]
        try:
            done = self.snaps.restore_paths(last["commit"], paths)
        except SnapshotError as exc:
            raise ControlError(f"The files could not be restored: {exc}") from None
        if done:
            files = ", ".join(p for _, p in done[:20]) + (f" and {len(done) - 20} more" if len(done) > 20 else "")
            self.agent.notes.append(f"[harness] the user undid the file changes made since their message "
                                    f"“{last['label']}”; these files are back to their earlier state: {files}.")
        return {"label": last["label"], "files": [{"status": s, "path": p} for s, p in done]}

    def cut_point(self, record: dict[str, Any] | None, text: str, nth: int) -> int | None:
        """Where the transcript goes back to: before the message's item. None when a context edit took it out."""
        items, snippet = self.agent.items, text.strip()[:200]
        found = [i for i, item in enumerate(items) if snippet and snippet in ui.user_item_text(item)]
        if record is not None:
            at = int(record.get("items") or 0)
            if any(at <= i <= at + 2 for i in found):
                return at
        return found[min(nth, len(found) - 1)] if found else None

    def rewind_preview(self, n: int) -> dict[str, Any]:
        self.idle()
        shown, records = self.asked(), self.messages()
        if not 0 <= n < len(shown):
            raise ControlError("There is no such message to go back to.")
        at = n - (len(shown) - len(records))
        record = records[at] if 0 <= at < len(records) else None
        if self._last_snap is not None and not self._last_snap.is_set():
            return {"files": [],
                    "off": "The file checkpoint is still being saved. Only the conversation will be undone."}
        if (self.snaps.disabled or not record or not record.get("commit")
                or not self.snaps.has_checkpoint(record["commit"])):
            return {"files": [], "off": self.snaps.disabled or "No saved file checkpoint for this message."}
        try:
            return {"files": self.snaps.preview_restore_to(record["commit"])}
        except SnapshotError as exc:
            return {"files": [], "off": str(exc)}

    def set_keepalive(self, *, enabled: bool | None = None, presence: bool = False,
                      quota_low: bool | None = None, reason: str | None = None) -> dict[str, Any]:
        """Update opt-in Level 2 idle cache keep-alive state for this session."""
        with self.lock:
            busy = self.busy or self.elsewhere or self.closed
        return self.keepalive.update(
            enabled=enabled, presence=presence, quota_low=quota_low, reason=reason, busy=busy,
        )

    def rewind(self, n: int, what: str, force: bool = False) -> dict[str, Any]:
        """Back to before the person's message number *n*: the "conversation", the "code", or "both". Returns the
        message's text, for the input, and the files whose changes by someone else *force* overwrote (put_back()
        restores them). The notes to the model are the terminal interface's."""
        self._require_idle_and_unlocked()
        self.agent.sync()
        self.fresh = not self.agent.has_initial_context()
        self.invalidate_suggestion()
        self.keepalive.stop("rewound")
        self._wait_snapshot()
        shown = self.asked()
        if not 0 <= n < len(shown) or what not in ("conversation", "code", "both"):
            raise ControlError("There is no such message to go back to.")
        records = self.messages()
        offset = len(shown) - len(records)                 # records line up with the newest messages
        record = records[n - offset] if 0 <= n - offset < len(records) else None
        firsts = [(e["text"].strip().splitlines() or [""])[0] for e in shown]
        text = shown[n]["text"]
        cut = self.cut_point(record, text, sum(1 for f in firsts[:n] if f == firsts[n]))
        changes: list[tuple[str, str]] = []
        if (record and record.get("commit") and not self.snaps.disabled
                and self.snaps.has_checkpoint(record["commit"])):
            try:
                changes = self.snaps.changes_since(record["commit"])
            except SnapshotError:
                changes = []
        code, talk = what in ("code", "both"), what in ("conversation", "both")
        if talk and cut is None:
            raise ControlError("A context edit took this message out of the transcript; only the files can go back.")
        if code and not talk and not changes:
            raise ControlError("The files have not changed since this message.")
        more = f" and {len(changes) - 20} more" if len(changes) > 20 else ""
        listing = ", ".join(p for _, p in changes[:20]) + more
        overwritten: list[str] = []
        if code and record and changes:
            try:
                changes = self.snaps.restore_to(record["commit"], require_end=True, force=force)
                overwritten = self.snaps.overwritten[1] if self.snaps.overwritten else []
                more = f" and {len(changes) - 20} more" if len(changes) > 20 else ""
                listing = ", ".join(p for _, p in changes[:20]) + more
            except SnapshotError as exc:
                raise ControlError(f"The files could not be restored: {exc}") from None
        if talk and cut is not None:
            with self.lock:
                self.agent.rewind_to(cut)
                self.agent.save_transcript()
                self.agent.journal("rewind", users=n)
                self.agent.save_meta()
                self.mine()
            self.save_messages(records[:max(n - offset, 0)])
            self.fresh = not self.agent.has_initial_context()
            if not code and changes:
                self.agent.notes.append("[harness] the user rewound the conversation to before one of their messages; "
                                        f"the files kept the changes made after it: {listing}.")
        elif code and changes:
            self.agent.notes.append(f"[harness] the user put the files back as they were before their message "
                                    f"“{firsts[n][:80]}”: {listing}.")
        return {"text": text if talk else "", "files": len(changes) if code else 0, "conversation": talk,
                "overwritten": overwritten}

    def put_back(self) -> dict[str, Any]:
        """Put back the person's own changes that a forced rewind overwrote; the model is told with the next message."""
        self._require_idle_and_unlocked()
        self.agent.sync()
        self.fresh = not self.agent.has_initial_context()
        self.invalidate_suggestion()
        self._wait_snapshot()
        if not self.snaps.overwritten:
            raise ControlError("There are no overwritten changes to put back.")
        before, paths = self.snaps.overwritten
        try:
            done = self.snaps.restore_paths(before, paths)
        except SnapshotError as exc:
            raise ControlError(f"The files could not be restored: {exc}") from None
        self.snaps.overwritten = None
        if done:
            files = ", ".join(p for _, p in done[:20]) + (f" and {len(done) - 20} more" if len(done) > 20 else "")
            self.agent.notes.append(f"[harness] the user put back their own changes to these files: {files}.")
        return {"files": [{"status": s, "path": p} for s, p in done]}

    def branch(self, n: int) -> Path:
        """A new session holding this one up to the end of the turn the person's message number *n* started: the
        transcript, the journal it is shown from, the images and the file snapshots. This session is left as it is,
        and so are the files in the folder: both sessions work on them."""
        self._require_idle_and_unlocked()
        self.agent.sync()
        self.fresh = not self.agent.has_initial_context()
        self._wait_snapshot()
        shown = self.asked()
        if not 0 <= n < len(shown):
            raise ControlError("There is no such reply to branch from.")
        records = self.messages()
        offset = len(shown) - len(records)                 # records line up with the newest messages
        items, kept = list(self.agent.items), records[:max(n + 1 - offset, 0)]
        rewind_users: int | None = None
        if n + 1 < len(shown):                             # a reply before the last: cut before the next message
            nxt = n + 1
            record = records[nxt - offset] if 0 <= nxt - offset < len(records) else None
            firsts = [(e["text"].strip().splitlines() or [""])[0] for e in shown]
            cut = self.cut_point(record, shown[nxt]["text"], sum(1 for f in firsts[:nxt] if f == firsts[nxt]))
            if cut is None:
                raise ControlError("A context edit took the next message out of the transcript, so the conversation "
                                   "cannot be cut after this reply.")
            items = items[:cut]
            rewind_users = n + 1
        return session.fork(self.dir, items=items, messages=kept, rewind_users=rewind_users)

    IMAGE_FILE_MAX = 20_000_000

    def image_file(self, raw: str) -> tuple[bytes, str]:
        """An image the model shows in a reply (`![...](path)`): validated through `server.linked_file` (same cloud
        sandbox, worktree, and SSH root checks) and verified by image magic bytes."""
        from umivo import remotehost
        from umivo.runtime import remote
        from umivo.runtime.agent import image_mime
        from umivo.server import ApiError, linked_file

        try:
            target = linked_file(self, raw)
        except ApiError as exc:
            if exc.status == 403:
                raise
            raise ApiError(404, "No such image here.") from None
        if isinstance(target, remotehost.RemoteFile):
            try:
                data = remotehost.read_path(target.host, target.path, self.IMAGE_FILE_MAX + 1)
            except remote.RemoteError as exc:
                if "too large" in str(exc):
                    raise ApiError(413, "The image is too large to show.") from None
                raise ApiError(404, "No such image here.") from None
            if len(data) > self.IMAGE_FILE_MAX:
                raise ApiError(413, "The image is too large to show.")
        else:
            if target.stat().st_size > self.IMAGE_FILE_MAX:
                raise ApiError(413, "The image is too large to show.")
            data = target.read_bytes()
        kind = image_mime(data)
        if not kind:
            raise ApiError(404, "That is not an image.")
        return data, kind

    def context(self) -> dict[str, Any]:
        """The transcript the model edits, item by item, for looking at: nothing here changes it."""
        rows = [item_summary(item) for item in self.agent.items]
        total = sum(r["chars"] for r in rows) or 1
        tokens = self.agent.meta.get("last_context_tokens") or 0
        for r in rows:                               # the API counts tokens for the whole; an item gets its share
            r["tokens"] = round(tokens * r["chars"] / total) if tokens else round(r["chars"] / 4)
        return {"items": rows, "tokens": tokens, "window": self.agent.cfg.get("context_window"),
                "path": str(self.dir / "transcript.json"),
                "cache_economics": cache_economics_summary(self.agent.meta)}

    def configure(self, key: str, value: Any) -> None:
        """The connection, model, reasoning effort, or global option of this session. Chosen while the model works,
        connection/model/effort changes are set when the turn is over: a turn does not change halfway."""
        from umivo import connections
        if key in ("connection", "model", "reasoning_effort", "compaction", "project_cache_prefix",
                   "cache_instructions_in_input"):
            self.keepalive.stop("reconfigured")
        pending_conn: dict[str, Any] | None = None
        if key == "connection":
            if os.environ.get("UMIVO_WEB_CLOUD") == "1":
                raise ControlError("Connection switching is unavailable in cloud mode.")
            if not isinstance(value, str) or not value:
                raise ControlError(f"{key} cannot be set here.")
            try:
                connections.session_switch(value)
            except ValueError as exc:
                raise ControlError(str(exc)) from None
        elif key == "reasoning_effort":
            if not self.busy:
                self.agent.sync()
                self.fresh = not self.agent.has_initial_context()
            if self.busy and "connection" in self.pending:
                try:
                    pending_conn = connections.session_switch(self.pending["connection"])[0]
                except ValueError as exc:
                    raise ControlError(str(exc)) from None
            base_cfg = pending_conn or self.agent.cfg
            model = self.pending.get("model") or base_cfg.get("model")
            offered = session.model_efforts(base_cfg, model)
            if value not in offered:
                raise ControlError(f"{model} takes the effort {ui.efforts_text(offered)}." if offered
                                   else f"The reasoning effort of {model} cannot be set.")
        if key in ("progress_updates", "next_question", "plan_mode"):
            if type(value) is not bool:
                raise ControlError(f"{key} must be true or false.")
        elif key == "permission_mode":
            try:
                value = permissions.validate_permission_mode(value)
            except ValueError as exc:
                raise ControlError(str(exc)) from None
        elif key == "compaction":
            from umivo.runtime.compaction import validate
            try:
                value = validate(value)
            except ValueError as exc:
                raise ControlError(str(exc)) from None
        elif key not in ("connection", "model", "reasoning_effort") or not isinstance(value, str) or not value:
            raise ControlError(f"{key} cannot be set here.")
        with self.lock:
            if self.busy and key not in ("permission_mode",):
                if key == "connection":
                    self.pending.pop("model", None)
                    self.pending.pop("reasoning_effort", None)
                self.pending[key] = value
                return
            if not self.busy:
                self.agent.sync()
                self.fresh = not self.agent.has_initial_context()
            self.suggestions.cancel()
            changes: dict[str, Any] = {key: value}
            removed: set[str] = set()
            if key == "connection":
                try:
                    changes, removed, _ = connections.session_switch(value)
                    extra = {k: v for k, v in changes.items() if k not in ("model", "provider")}
                    self.agent.switch_api(changes["model"], changes["provider"], drop_reasoning=True, **extra)
                except ValueError as exc:
                    raise ControlError(str(exc)) from None
            elif key == "model":
                prev_model = self.agent.cfg.get("model")
                gw = self.agent.cfg.get("gateway")
                route = session.gateway_route(value, gw) if gw else session.umivo_route(value, self.agent.cfg)
                api_switched = False
                if route and route["provider"] != self.agent.provider.name:
                    try:                                 # e.g. GPT -> Claude through one gateway: another transcript format
                        self.agent.switch_api(value, **route)
                    except ValueError as exc:
                        raise ControlError(str(exc)) from None
                    changes.update(route)
                    api_switched = True
                if not api_switched:
                    self.agent.strip_stale_reasoning_for_model_switch(prev_model, value)
                changes.update(session.model_changes(self.agent.cfg, value))
            cfg = json.loads((self.dir / "config.json").read_text(encoding="utf-8"))
            cfg.update(changes)
            for k in removed:
                cfg.pop(k, None)
            session._atomic_write_json(self.dir / "config.json", cfg)
            if self.busy:
                self.agent.cfg.update(changes)
                for k in removed:
                    self.agent.cfg.pop(k, None)
                self.agent.note_config_saved()
            else:
                self.agent.load_config()
            if key in ("model", "connection"):
                self.agent.load_prompt()
            if key in ("model", "connection", "reasoning_effort"):
                self.agent.request_ends = []
                self.agent._last_prefix_fp = None
                self.agent.meta.pop("idle_warming", None)
                self.agent.meta["last_cache_warm_at"] = 0.0
                self.agent.save_meta()
            if key in ("permission_mode", "plan_mode"):
                if self.busy:
                    self._sandbox_reattach_pending = True
                else:
                    self._reattach_sandbox()
            self.mine()                                  # a switch of API is journaled
        if key not in ("connection", "model", "reasoning_effort", "plan_mode", "permission_mode"):
            session.save_setting(key, value)
