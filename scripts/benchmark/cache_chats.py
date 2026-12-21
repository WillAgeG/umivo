"""Opt-in live DeepSeek cache benchmark. Uses quota, synthetic context only, no tool execution.

Run with PYTHONPATH=src python scripts/benchmark/cache_chats.py --live.
Each project has four fresh chats, two turns each, and a single accelerated warm-up probe.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from umivo import memory, session, umivo_cloud
from umivo.runtime import agent, keepalive, providers

MODEL = "deepseek-v4.1-flash-1214"


def log(**fields):
    print(json.dumps(fields), flush=True)


def turn(ag, key, text, label, run, chat, expected="OK"):
    ag.items.append(ag.provider.user([{"type": "input_text", "text": text}]))
    prev_cached = ag.meta["cached_tokens"]
    start = time.perf_counter()
    first = []
    original = ag._on_stream

    def observe(kind, data):
        if not first and kind.endswith(".delta") and data.get("delta"):
            first.append(time.perf_counter() - start)
        original(kind, data)

    with patch.object(ag, "_on_stream", observe):
        response = ag._send_once(key, "api_key")
    seconds = time.perf_counter() - start
    ag.account(response)
    ag.items.extend(response["output"])
    usage = response["usage"]
    cached = ag.meta["cached_tokens"] - prev_cached
    reply = "".join(part.get("text", "") for item in response["output"] for part in item.get("content", []))
    words = set(re.findall(r"[a-z]+", reply.casefold()))
    exact = reply.strip().casefold() == expected.casefold()
    if any(item.get("type") == "function_call" for item in response["output"]):
        result = "tool"
    elif exact:
        result = "exact"
    elif expected.casefold() in words:
        result = "extra_text"
    elif words.intersection({"blue", "green", "orange"}):
        result = "other_color"
    else:
        result = "other" if reply else "empty"
    log(run=run, chat=chat, kind=label, result=result, seconds=round(seconds, 3), ttft=round(first[0], 3) if first else None,
        input=usage["input_tokens"], cached=cached, output=usage["output_tokens"], correct=exact)


def project(key, run, recall):
    cfg = dict(provider="openai-responses", api_base="https://umivo.pro/v1", model=MODEL, auth="api_key",
               api_key_env="UMIVO_API_KEY", reasoning_effort="none", max_output_tokens=96 if recall else 16, session_titles="off",
               stream=True, mcp_servers={}, unbounded_connection_retries=False)
    with tempfile.TemporaryDirectory(prefix="umivo-cache-") as tmp, patch.dict(os.environ, UMIVO_HOME=tmp):
        root = Path(tmp).resolve()
        if session.auth.home().resolve() != root:
            raise RuntimeError("The benchmark requires a private home")
        wd = root / "project"
        wd.mkdir()
        (wd / "AGENTS.md").write_text("Project catalogue for reference.\n" + "".join(
            f"Module {i:04d} handles product {i*7} in district {i%13}. Use its integration tests for changes.\n"
            for i in range(330)), encoding="utf-8")
        session.write_settings(cfg)
        session.set_trust(wd, True)
        for chat, color in enumerate(("blue", "blue", "green", "orange")):
            memory.command("clear global", None)
            memory.command("add Preferred diagram color: " + color, None)
            sd = session.create(wd, interactive=True, overrides=cfg)
            ag = agent.Agent(sd)
            try:
                ag.start()
                assert ag.cfg["model"] == MODEL and ag.flash_chat_request() is not None
                context = session.context_block(wd, mcp_names=[], chat_dir=sd)
                assert "Preferred diagram color: " + color in context and "Module 0329" in context
                assert context.count("Preferred diagram color: ") == 1
                ag.meta["context_prefix_len"] = len(context)
                label = ("first", "same", "changed", "changed")[chat]
                if recall:
                    task = f"Check {chat}. What is my saved preferred diagram color? Reply with the color only."
                    turn(ag, key, context + task, label, run, chat, color)
                    continue
                turn(ag, key, context + f"Check {chat}. Respond with just OK.", label, run, chat)
                extra = ""
                if chat == 3:
                    extra = "Reference data:\n" + "".join(f"Item {i}: total {i*13} units.\n" for i in range(1900))
                turn(ag, key, extra + "Acknowledge this message with just OK.", "follow", run, chat)
                if chat == 3 and keepalive.IdleKeepAlive(ag).eligible():
                    result = keepalive.send_keepalive_ping(ag, threading.Event(), mode="idle")
                    log(run=run, chat=chat, kind="ping", seconds=result.get("latency_s"),
                        input=result.get("input_tokens"), cached=result.get("cached_tokens"),
                        output=result.get("output_tokens"), correct=result["ok"])
            finally:
                ag.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--recall", action="store_true", help="Only test recall of current preferences in fresh chats")
    args = parser.parse_args()
    key = umivo_cloud.api_key()
    if not key:
        raise SystemExit("Sign in to Umivo first.")
    with patch.object(providers, "api_key", lambda name: key if name == "UMIVO_API_KEY" else None):
        for run in range(args.runs):
            project(key, run, args.recall)
