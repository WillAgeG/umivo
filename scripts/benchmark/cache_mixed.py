"""Paid Responses replay of project date changes, MCP JSON and browser snapshots.
Use a pass-through test relay. No model-generated commands are executed.
Exploratory variants include changes rejected by the quality checks.
"""

import argparse
import concurrent.futures
import copy
import json
import os
import time
import uuid

from cache_routes import MODELS, fixture, send, user

BASH = (
    "[Same stdout and stderr as the previous run of this command in this conversation.]"
)
PAGE = "[Page text identical to the previous snapshot in this conversation.]"


def measure(body, sid, arm, n, turn, expected):
    stat = dict(model=body["model"], arm=arm, run=n, turn=turn)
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
            status=resp["status"],
            correct=answer.strip() == expected,
        )
        for item in resp["output"]:
            if item.get("type") != "reasoning" or item.get("encrypted_content"):
                body["input"].append({k: v for k, v in item.items() if k != "id"})
    except Exception as e:
        stat.update(error=type(e).__name__, status=getattr(e, "code", 0))
    stat.update(seconds=round(time.monotonic() - start, 3))
    print(json.dumps(stat), flush=True)
    return stat.get("status") == "completed"


def dates(model, arm, n):
    workspace = str(uuid.uuid4())
    catalog = "".join(
        f"Supplier S{i:03d} price {n * 50 + i + 110} USD.\n" for i in range(400)
    )
    for day in range(3):
        sid = str(uuid.uuid4())
        body = copy.deepcopy(template)
        date = f"2026-12-{16 + day}"
        route = workspace if arm == "after" and model == MODELS[0] else sid
        body.update(
            model=model,
            prompt_cache_key=route,
            max_output_tokens=512,
            tool_choice="none",
        )
        ctx = f"<context>\n<environment>\ncwd: /project/{workspace}\nshell: bash"
        if arm == "before":
            ctx += "\ndate: " + date
        ctx += (
            '\n</environment>\n<project_instructions path="/project/AGENTS.md">\n'
            + catalog
            + "</project_instructions>"
        )
        if arm == "after":
            ctx += "\n<current_date>\n" + date + "\n</current_date>"
        row = n * 21 + day + 109
        task = f"Use only project context. Give the environment date and price of S{row:03d}. Reply as YYYY-MM-DD/price, digits for price. No tools."
        body["input"] = [body["input"][0], user(ctx + "\n</context>"), user(task)]
        measure(body, sid, arm, n, day, f"{date}/{n * 50 + row + 110}")


def compact(model, arm, n):
    sid = str(uuid.uuid4())
    body = copy.deepcopy(template)
    body.update(
        model=model, prompt_cache_key=sid, max_output_tokens=512, tool_choice="none"
    )
    body["input"] = [
        body["input"][0],
        user(
            "<context>\n<environment>\ncwd: /project/"
            + sid
            + "\n</environment>\n</context>"
        ),
    ]
    for turn in range(3):
        row = 33 + 19 * (n % 4) + 4 * turn
        seed = 120 + 13 * n + 100 * turn
        if turn == 1:
            name, args = "browser", {"action": "snapshot"}
            data = [f"S{i:03d} stock {seed + i}" for i in range(135)]
            output = 'URL: https://example.test/stock\nTitle: Stock\n\nInteractive elements (1):\n  [1] select "Stock" options='
            output += json.dumps(
                data, separators=(",", ":") if arm == "after" else None
            )
            field = "stock"
        else:
            name, args = "bash", {"command": "umivo mcp call crm list_suppliers '{}'"}
            data = [
                {"id": f"S{i:03d}", "price": seed + i, "zone": i % 6}
                for i in range(165)
            ]
            output = (
                json.dumps(data, separators=(",", ":"))
                if arm == "after"
                else json.dumps(data, indent=1)
            )
            output += "\n[exit 0, 0.1s]"
            field = "price"
        cid = "call_" + uuid.uuid4().hex[:15]
        body["input"].extend(
            [
                user(
                    f"Use the supplied tool result only. Give the latest {field} for S{row:03d}. Reply with only the number in digits, without tools."
                ),
                dict(
                    type="function_call",
                    name=name,
                    arguments=json.dumps(args),
                    call_id=cid,
                ),
                dict(type="function_call_output", call_id=cid, output=output),
            ]
        )
        if not measure(body, sid, arm, n, turn, str(row + seed)):
            break


def play(model, arm, n, scenario):
    sid = str(uuid.uuid4())
    body = copy.deepcopy(template)
    body.update(
        model=model, prompt_cache_key=sid, max_output_tokens=512, tool_choice="none"
    )
    body["input"] = [
        body["input"][0],
        user(
            "<context>\n<environment>\ncwd: /project/"
            + sid
            + "\n</environment>\n</context>"
        ),
    ]
    if scenario == "strict" and arm == "after":

        def stable(v, properties=False):
            if isinstance(v, list):
                return [stable(x) for x in v]
            if isinstance(v, dict):
                return {
                    k: stable(v[k], not properties and k == "properties")
                    for k in (v if properties else sorted(v))
                }
            return v

        body["tools"] = stable(body["tools"])
    for turn in range(4):
        row = 33 + 19 * n + (turn % 2) * 9
        seed = 120 + 13 * n + (400 if turn >= 2 else 0)
        data = "id,price\n" + "".join(f"S{i:03d},{i + seed}\n" for i in range(208))
        page = "".join(f"S{i:03d} stock {i + 2 * seed}\n" for i in range(180)).strip()
        head = 'URL: https://example.test/stock\nTitle: Stock\n\nInteractive elements (1):\n  [1] button "Refresh"\n\nPage text:\n'
        body["input"].append(
            user(
                (
                    ""
                    if scenario == "mixed"
                    else "Use the supplied tool results only, without further tools. "
                )
                + f"For S{row:03d}, give latest MCP price and browser stock. "
                "Reply only as price/stock, two numbers separated by /."
            )
        )
        short = arm == "after" and turn % 2
        for name, args, output in (
            (
                "bash",
                {"command": "umivo mcp call crm list_suppliers '{}'"},
                (
                    BASH + "\n"
                    if short and (scenario != "safe" or model == MODELS[0])
                    else data
                )
                + f"[exit 0, 0.{turn}s]",
            ),
            ("browser", {"action": "snapshot"}, head + (PAGE if short else page)),
        ):
            cid = "call_" + uuid.uuid4().hex[:15]
            body["input"].extend(
                [
                    dict(
                        type="function_call",
                        name=name,
                        arguments=json.dumps(args),
                        call_id=cid,
                    ),
                    dict(type="function_call_output", call_id=cid, output=output),
                ]
            )
        if not measure(body, sid, arm, n, turn, f"{row + seed}/{row + 2 * seed}"):
            break


def compare(scenario):
    def one(model):
        if scenario == "dates":
            dates(model, arm, n)
        elif scenario in ("compact", "mm_extra"):
            compact(model, arm, n)
        else:
            play(model, arm, n, scenario)

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        for n in range(4, 7) if scenario == "mm_extra" else range(4):
            for arm in ["before", "after"] if n % 2 == 0 else ["after", "before"]:
                list(pool.map(one, MODELS[-1:] if scenario == "mm_extra" else MODELS))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument(
        "--scenario",
        choices=["dates", "compact", "mixed", "strict", "safe", "mm_extra"],
        default="dates",
    )
    args = parser.parse_args()
    if not os.getenv("BENCH_KEY") or not os.getenv("BENCH_URL"):
        parser.error("Provide BENCH_KEY and BENCH_URL pointing to a test relay")
    template = fixture()
    compare(args.scenario)
