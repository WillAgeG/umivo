"""Read-only, deterministic two-server stdio MCP workload."""

import json
import sys
from pathlib import Path

ORDERS = [{"sku": i % 7, "units": 1 + (13 * i) % 17} for i in range(100)]
PRICES = [{"sku": i, "price": 37 + i * 19} for i in range(7)]


def total():
    return sum(row["units"] * PRICES[row["sku"]]["price"] for row in ORDERS)


if __name__ == "__main__":
    server = sys.argv[1]
    name = "list_" + server
    rows = ORDERS if server == "orders" else PRICES
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        method = request["method"]
        if method == "initialize":
            result = dict(
                protocolVersion=request["params"]["protocolVersion"],
                capabilities={"tools": {}},
                serverInfo=dict(name=server, version="1.0"),
            )
        elif method == "tools/list":
            result = dict(
                tools=[
                    dict(
                        name=name,
                        description="Return all " + server + " as a JSON array.",
                        inputSchema=dict(type="object", properties={}, additionalProperties=False),
                    )
                ]
            )
        elif method == "tools/call" and request["params"]["name"] == name:
            with Path(sys.argv[2]).open("a") as out:
                print(name, file=out)
            result = dict(content=[dict(type="text", text=json.dumps(rows))])
        else:
            result = {}
        print(json.dumps(dict(jsonrpc="2.0", id=request["id"], result=result)), flush=True)
