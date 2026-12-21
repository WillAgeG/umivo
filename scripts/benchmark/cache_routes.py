"""Synthetic model cache benchmark. Use a direct v1 test relay with BENCH_KEY and BENCH_URL.
Run from umivo with PYTHONPATH=src python scripts/benchmark/cache_routes.py --live.
Real inference requests incur cost. No customer data, tools are declared but never executed.
The relay must pass through prompt_cache_key unchanged for an unbiased comparison."""

import argparse
import concurrent.futures
import copy
import json
import os
from pathlib import Path
import tempfile
import time
import urllib.request
import uuid

MODELS = ["gpt-6.3-astra", "deepseek-v4.1-flash-1214", "minimax-m4"]


def user(s):
    return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": s}]}


def send(body, sid, *, stats=None):
    from umivo.runtime.providers import StreamFailure, StreamInterrupted, read_stream

    headers = {
        "Authorization": "Bearer " + os.environ["BENCH_KEY"],
        "Content-Type": "application/json",
        "X-Session-ID": sid,
        "Session-Id": sid,
        "session_id": sid,
        "X-Umivo-Affinity": "bench:" + sid,
    }
    start = time.monotonic()

    def observe(kind, event):
        if stats is not None and kind == "response.output_text.delta" and event.get("delta"):
            stats.setdefault("ttft", round(time.monotonic() - start, 3))

    for stream in (True, False):
        request = urllib.request.Request(
            os.environ["BENCH_URL"] + "/responses", json.dumps({**body, "stream": stream}).encode(), headers
        )
        with urllib.request.urlopen(request, timeout=90) as res:
            if stats is not None:
                stats.setdefault("request_ids", []).append(res.headers.get("X-Oneapi-Request-Id"))
            if not stream:
                return json.load(res)
            try:
                return read_stream(res, observe)
            except (StreamFailure, StreamInterrupted) as exc:
                if stats is None or body["model"] != "minimax-m4" or "ttft" in stats:
                    raise
                if isinstance(exc, StreamFailure) and exc.code != "empty_response":
                    raise
                stats["retry"] = "json"
        time.sleep(0.2)


def run(model, arm, round_n):
    active = []
    prefix = "".join(chr(97 + b % 26) for b in uuid.uuid4().bytes)
    catalog = (
        "<context>\n<environment>\nworkdir: /project/" + prefix + "</environment>\n<project_instructions>\n"
    )
    catalog += "".join(
        "Supplier %04d, sku T%05d, price %d, zone %d.\n" % (i, i * 13 + 2, 100 + i, i % 6) for i in range(320)
    )
    catalog += "</project_instructions>\n</context>"
    project = str(uuid.uuid4())
    for chat in range(2):
        sid = str(uuid.uuid4())
        body = copy.deepcopy(template)
        if round_n in (1, 2, 3):
            body["input"][0]["content"][0]["text"] = (
                "Workspace " + prefix + "\n" + body["input"][0]["content"][0]["text"]
            )
        elif round_n >= 4:
            body["input"][0]["content"][0]["text"] += "\nWorkspace " + prefix
        body.update(model=model, prompt_cache_key=sid if arm == "session" else project, max_output_tokens=512)
        body["input"] = [body["input"][0], user(catalog)]
        row = 147 + chat + round_n * 11
        code = ["amber", "violet", "mint", "orange"][chat]
        tasks = [
            (
                f"Project color is {code}. Give the price of supplier {row:04d} as digits only.",
                str(100 + row),
            ),
            ("What is the project color? One word only.", code),
            ("Give the SKU of that supplier, code only.", f"T{row * 13 + 2:05d}"),
        ]
        if round_n == 3:
            tasks[0] = (
                "Notes for this chat:\n"
                + "".join(f"Row {chat}-{i} price {i + chat * 3}.\n" for i in range(450))
                + tasks[0][0],
                tasks[0][1],
            )
        active.append((body, sid, tasks))
    order = [(chat, turn) for chat in range(2) for turn in range(3)]
    if round_n == 3:
        order.sort(key=lambda pair: pair[1])
    for chat, turn in order:
        body, sid, tasks = active[chat]
        task, expected = tasks[turn]
        idle = 29 if chat == 0 and turn == 2 and round_n == 0 else 0
        time.sleep(idle)
        body["input"].append(user(task))
        start = time.monotonic()
        result = dict(model=model, arm=arm, run=round_n, chat=chat, turn=turn, idle=idle)
        try:
            resp = send(body, sid)
            u = resp["usage"]
            answer = "".join(
                c.get("text", "")
                for v in resp["output"]
                if v.get("type") == "message"
                for c in v.get("content", [])
            )
            result.update(
                p=u["input_tokens"],
                c=u["input_tokens_details"]["cached_tokens"],
                o=u["output_tokens"],
                correct=answer.strip().casefold() == expected.casefold(),
                status=resp["status"],
            )
            for v in resp["output"]:
                if v.get("type") == "reasoning" and not v.get("encrypted_content"):
                    continue
                body["input"].append({k: x for k, x in v.items() if k != "id"})
        except Exception as e:
            result.update(error=type(e).__name__, status=getattr(e, "code", 0))
        result.update(seconds=round(time.monotonic() - start, 3))
        print(json.dumps(result), flush=True)
        if result.get("status") != "completed":
            break


def benchmark():
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        for n in range(rounds):
            for arm in ["session", "project"] if n % 2 == 0 else ["project", "session"]:
                list(pool.map(lambda model: run(model, arm, n), MODELS))


def fixture():
    from umivo.runtime import agent
    from umivo import session

    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        (p / "prompt.md").write_bytes(session.PROMPT.read_bytes())
        (p / "config.json").write_text(
            json.dumps(
                {
                    **agent.DEFAULT_CONFIG,
                    "api_base": "https://umivo.pro/v1",
                    "auth": "none",
                    "provider": "openai-responses",
                    "model": "gpt-6.3-astra",
                    "reasoning_effort": "low",
                    "workdir": str(p),
                }
            )
        )
        a = agent.Agent(p)
        a.state_dir.mkdir(exist_ok=True, parents=True)
        a.load_config()
        a.load_prompt()
        a.items = [
            a.provider.user(
                [
                    {
                        "type": "input_text",
                        "text": "<context>\n<environment>\nworkdir: /project\n</environment>\n</context>\n\nQuestion",
                    }
                ]
            )
        ]

        return a.provider.body(a, False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--rounds", type=int, choices=range(1, 7), default=6)
    rounds = parser.parse_args().rounds
    if not os.getenv("BENCH_KEY") or not os.getenv("BENCH_URL"):
        parser.error("Provide BENCH_KEY and BENCH_URL for a test relay")
    template = fixture()
    benchmark()
