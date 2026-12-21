"""Opt-in live Umivo benchmark. Each scenario gets a clean workspace and private settings."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import threading
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from mock_docs_http import MockDocsKbServer
from profile_run import Profile
from tasks import prompt, setup_b4

HERE = Path(__file__).resolve().parent
SRC = HERE.parents[1] / "src"
sys.path.insert(0, str(SRC))
from umivo import control, mcp, session, umivo_cloud
from umivo.runtime import providers


def stop_crm(script):
    spec = (session.load_settings().get("mcp_servers") or {}).get("crm_db", {})
    if str(script) in (spec.get("args") or []) and spec.get("persistent"):
        sock = mcp._socket_path("crm_db", spec)
        if sock.exists():
            mcp._sock_call(sock, {"op": "stop"}, timeout=2)


def run(opts, task):
    key = umivo_cloud.api_key()
    if not key:
        raise SystemExit("Sign in to Umivo first.")
    root = opts.output.resolve() / task
    wd = root / "work"
    wd.mkdir(mode=0o700, parents=True)
    with ExitStack() as stack:
        home = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="umivo-prof-"))).resolve()
        stack.enter_context(patch.dict(os.environ, UMIVO_HOME=str(home),
                                       PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]))
        os.environ.pop("UMIVO_API_KEY", None)
        stack.enter_context(patch.object(providers, "api_key", lambda name: key if name == "UMIVO_API_KEY" else None))
        cfg = {"provider": opts.provider, "model": opts.model, "api_base": "https://umivo.pro/v1",
               "auth": "api_key", "api_key_env": "UMIVO_API_KEY", "reasoning_effort": opts.effort,
               "permission_mode": "turbo", "session_titles": "off", "mcp_servers": {}}
        session.write_settings(cfg)
        docs, url = MockDocsKbServer(), ""
        if task == "B3":
            url = docs.start()
            stack.callback(docs.stop)
            shutil.copyfile(HERE / "mock_crm_stdio.py", root / "mock_crm_stdio.py")
            stack.callback(stop_crm, root / "mock_crm_stdio.py")
        if task == "B4":
            setup_b4(wd)
        if task == "custom":
            shutil.copytree(opts.fixtures, wd, dirs_exist_ok=True)
            text = opts.prompt.read_text()
        else:
            text = prompt(task, url, str(root / "mock_crm_stdio.py"))
        overrides = dict(cfg, max_turns=opts.turns, bash_timeout_s=90, unbounded_connection_retries=False,
                         image_generation=task == "B1")
        if task != "B3" and not (task == "custom" and opts.local_servers):
            overrides["sandbox"] = {"mode": "workspace", "network": "full" if task == "custom" else "off",
                                    "denied_read_paths": ["~/.umivo", "~/.gemini/config", "~/.codex"]}
        sd = session.create(wd, interactive=True, overrides=overrides)
        ctl = control.Controller(sd, wd)
        stack.callback(ctl.close)
        ag = ctl.agent
        if ag.cfg["model"] != opts.model or ag.cfg["reasoning_effort"] != opts.effort:
            raise RuntimeError("The chosen model or effort was changed by the provider configuration")
        print(task, opts.model, opts.effort, wd, flush=True)
        timer = threading.Timer(opts.timeout, ag.cancel)
        timer.daemon = True
        timer.start()
        stack.callback(timer.cancel)
        prof = Profile(ctl)
        replied = ctl.turn(text, [])
        stats = prof.finish()
        timer.cancel()
        metrics = dict(task=task, model=opts.model, provider=ag.provider.name, effort=opts.effort, replied=replied,
                       shell_mode="workspace" if "sandbox" in overrides else "local",
                       turn_limit=opts.turns, timeout_s=opts.timeout, **stats)
        journal = sd / "log" / "journal.jsonl"
        events = [json.loads(line) for line in journal.read_text().splitlines()] if journal.exists() else []
        metrics["tool_failures"] = [
            {"step": e.get("turn"), "name": e.get("tool"), "exit_code": e.get("exit_code")}
            for e in events if e["kind"] == "tool_result" and (e.get("ok") is False or e.get("exit_code"))
        ]
        (root / "reply.txt").write_text("\n".join(e.get("text","") for e in events if e["kind"] == "assistant"))
        if task == "B3":
            servers = session.load_settings().get("mcp_servers") or {}
            metrics["mcp"] = {"servers": list(servers), "persistent": servers.get("crm_db", {}).get("persistent"),
                              "docs_calls": docs.call_log, "audits": docs.audit_events}
        (root / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n")
        print({k:v for k,v in metrics.items() if k not in ("steps","tools","mcp")}, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tasks", choices=("B1","B2","B3","B4","custom"), nargs="+")
    p.add_argument("--model", default="deepseek-v4.1-flash-1214", choices=("deepseek-v4.1-flash-1214","gemini-4-neon"))
    p.add_argument("--effort", default="none", choices=("low","none","medium"))
    p.add_argument("--provider", default=providers.RESPONSES, choices=(providers.RESPONSES, providers.CHAT))
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--fixtures", type=Path)
    p.add_argument("--prompt", type=Path)
    p.add_argument("--local-servers", action="store_true",
                   help="Use Umivo turbo without its shell sandbox for trusted custom fixtures that bind a local port.")
    p.add_argument("--turns", type=int, default=30)
    p.add_argument("--timeout", type=int, default=420)
    args = p.parse_args()
    if "custom" in args.tasks and not (args.prompt and args.fixtures):
        p.error("custom requires --prompt and --fixtures")
    if args.turns <= 0 or args.timeout <= 0:
        p.error("--turns and --timeout must be positive")
    for task in args.tasks:
        run(args, task)
