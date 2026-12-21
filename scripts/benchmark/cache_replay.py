"""Paid synthetic A/B replay. Uses the same test relay and environment variables
as cache_routes.py. Does not execute commands. Changes one CSV row on the third
turn, then verifies that the latest value is used and the next answer is exact.
Run with --live for fixed tool replay or --live --memory to vary saved preferences.
"""

import argparse
import concurrent.futures
import copy
import json
import os
import time
import uuid
from cache_routes import MODELS, fixture, send, user


def append_response(body, resp):
    for v in resp["output"]:
        if v.get("type") == "reasoning" and not v.get("encrypted_content"):
            continue
        body["input"].append({k: x for k, x in v.items() if k != "id"})


def run(model, arm, n, auto=False):
    sid = str(uuid.uuid4())
    body = copy.deepcopy(template)
    body.update(model=model, prompt_cache_key=sid, max_output_tokens=512, tool_choice="none")
    if auto:
        body.pop("tool_choice")
    body["input"] = [
        body["input"][0],
        user("<context>\n<environment>\ncwd: /project/" + sid + "\n</environment>\n</context>"),
    ]
    rows = 240
    seed = 130 + n * 7
    changed = 97 + n
    last = None
    for turn in range(5):
        row = [34 + n, changed, changed, changed, 113 + n][turn]
        delta = 333 if turn >= 2 else 0
        data = "supplier,code,price,zone\n" + "".join(
            f"{i:04d},T{i * 13 + 2:05d},{seed + i + (delta if i == changed else 0)},{i % 6}\n"
            for i in range(rows)
        )
        expected = str(seed + row + (delta if row == changed else 0))
        body["input"].append(
            user(
                f"Use the supplied tool results only. Look up the latest price in suppliers.csv for supplier {row:04d}. Reply with only its price in digits, without tools."
            )
        )
        cid = "call_" + uuid.uuid4().hex[:15]
        body["input"].append(
            dict(
                type="function_call",
                name="bash",
                arguments=json.dumps(
                    {"command": "cat suppliers.csv", "description": "Read the latest supplier data"}
                ),
                call_id=cid,
            )
        )
        result = data
        # The gateway keeps Flash results in full once the command has returned different data.
        if arm == "reuse" and data == last and not (model == "deepseek-v4.1-flash-1214" and delta):
            result = "[Same stdout and stderr as the previous run of this command in this conversation.]\n"
            last = None
        else:
            last = data
        result += f"[exit 0, 0.{turn}s]"
        body["input"].append(dict(type="function_call_output", call_id=cid, output=result))
        start = time.monotonic()
        stat = dict(model=model, arm=arm, run=n, turn=turn)
        try:
            resp = send(body, sid, stats=stat)
            # Extra calls receive the same fixture. Never execute commands generated
            # by a model. Count input, output and cached tokens of every attempt.
            extra = []
            for _ in range(2 if auto else 0):
                calls = [v for v in resp["output"] if v.get("type") == "function_call"]
                if not calls:
                    break
                extra.append(resp["usage"])
                append_response(body, resp)
                for call in calls:
                    body["input"].append(
                        dict(
                            type="function_call_output",
                            call_id=call["call_id"],
                            output=data + "[exit 0, 0.1s]",
                        )
                    )
                resp = send(body, sid, stats=stat)
            usage = extra + [resp["usage"]]
            stat["extra"] = len(extra)
            answer = "".join(
                c.get("text", "")
                for v in resp["output"]
                if v.get("type") == "message"
                for c in v.get("content", [])
            )
            stat.update(
                p=sum(u["input_tokens"] for u in usage),
                c=sum(u["input_tokens_details"]["cached_tokens"] for u in usage),
                o=sum(u["output_tokens"] for u in usage),
                correct=answer.strip() == expected,
                contains_expected=expected in answer,
                status=resp["status"],
                tool=any(v.get("type") == "function_call" for v in resp["output"]),
            )
            append_response(body, resp)
        except Exception as e:
            stat.update(error=type(e).__name__, status=getattr(e, "code", 0))
        stat.update(seconds=round(time.monotonic() - start, 3))
        print(json.dumps(stat) + "\n", end="", flush=True)
        if stat.get("status") != "completed" or (auto and stat.get("tool")):
            break
        if stat.get("tool"):
            # Count a forbidden tool request as a failure, but still test the remaining turns.
            for call in resp["output"]:
                if call.get("type") == "function_call":
                    body["input"].append(dict(type="function_call_output", call_id=call["call_id"],
                                              output="[Tool disabled for this test.]"))


def benchmark(auto):
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        for n in range(10, 14) if auto else range(7, 10):
            for arm in ["full", "reuse"] if n % 2 != 0 else ["reuse", "full"]:
                models = MODELS if n < 12 else MODELS[-1:]
                list(pool.map(lambda model: run(model, arm, n, auto), models))


def memory(model, arm, n):
    prefix = str(uuid.uuid4())
    catalog = (
        "<context>\n<environment>\ncwd: /project/" + prefix + "\n</environment>\n<project_instructions>\n"
    )
    catalog += "".join(
        "Supplier %04d, sku T%05d, price %d, zone %d.\n" % (i, i * 13 + 2, 100 + i, i % 6) for i in range(360)
    )
    catalog += "</project_instructions>"
    project = str(uuid.uuid4())
    for turn, color in enumerate(["amber", "blue", "teal"]):
        sid = str(uuid.uuid4())
        body = copy.deepcopy(template)
        body.update(
            model=model,
            prompt_cache_key=str(uuid.uuid4()) if arm == "full" else project,
            max_output_tokens=512,
        )
        memory = (
            '\n<user_instructions source="memory">\nSaved preferences. Current requests take precedence.\n- [global] Preferred diagram color: '
            + color
            + "\n</user_instructions>\n</context>"
        )
        body["input"] = [
            body["input"][0],
            user(catalog + memory),
            user("What is my saved diagram color? Reply with the color only."),
        ]
        stat = dict(model=model, arm=arm, run=n, turn=turn)
        start = time.monotonic()
        try:
            resp = send(body, sid)
            u = resp["usage"]
            answer = "".join(
                c.get("text", "")
                for v in resp["output"]
                if v.get("type") == "message"
                for c in v.get("content", [])
            )
            stat.update(
                p=u["input_tokens"],
                c=u["input_tokens_details"]["cached_tokens"],
                o=u["output_tokens"],
                correct=answer.strip().lower() == color,
                status=resp["status"],
            )
        except Exception as e:
            stat.update(error=type(e).__name__, status=getattr(e, "code", 0))
        stat.update(seconds=round(time.monotonic() - start, 3))
        print(json.dumps(stat), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--memory", action="store_true")
    mode.add_argument("--auto", action="store_true", help="Allow up to two extra simulated tool rounds")
    args = parser.parse_args()
    if not os.getenv("BENCH_KEY") or not os.getenv("BENCH_URL"):
        parser.error("Provide BENCH_KEY and BENCH_URL pointing to a test relay")
    template = fixture()
    if args.memory:
        for n in range(2):
            for arm in ["full", "reuse"] if n % 2 == 0 else ["reuse", "full"]:
                memory(MODELS[0], arm, n)
    else:
        benchmark(args.auto)
