#!/usr/bin/env python3
"""Non-Figma Stdio MCP server: CRM & Orders database (supports persistent state + error cases)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

CUSTOMERS = [
    {"id": "C-101", "name": "Nordic Logistics", "tier": "enterprise", "region": "RU-SPB"},
    {"id": "C-102", "name": "Siberian Solar", "tier": "pro", "region": "RU-YKT"},
    {"id": "C-103", "name": "Baltic Retail", "tier": "starter", "region": "RU-MSK"},
]

ORDERS = [
    {"order_id": "ORD-5001", "customer_id": "C-101", "amount_rub": 420000, "delivery_hours": 18, "status": "delivered"},
    {"order_id": "ORD-5002", "customer_id": "C-101", "amount_rub": 310000, "delivery_hours": 39, "status": "delayed"},
    {"order_id": "ORD-5003", "customer_id": "C-102", "amount_rub": 125000, "delivery_hours": 52, "status": "delayed"},
    {"order_id": "ORD-5004", "customer_id": "C-102", "amount_rub": 89000, "delivery_hours": 22, "status": "delivered"},
    {"order_id": "ORD-5005", "customer_id": "C-103", "amount_rub": 45000, "delivery_hours": 80, "status": "delayed"},
]

TICKETS: list[dict] = []

TOOLS = [
    {
        "name": "list_customers",
        "description": "List all CRM customers with id, name, tier (enterprise/pro/starter), and region.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_customer_orders",
        "description": "List orders for a given customer_id (or all orders if customer_id is omitted).",
        "inputSchema": {
            "type": "object",
            "properties": {"customer_id": {"type": "string", "description": "Optional customer ID like C-101"}},
        },
    },
    {
        "name": "add_ticket",
        "description": "Create an escalation ticket for an SLA breach.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
                "customer_id": {"type": "string"},
                "penalty_rub": {"type": "number"},
                "reason": {"type": "string"},
            },
            "required": ["order_id", "customer_id", "penalty_rub", "reason"],
        },
    },
    {
        "name": "list_tickets",
        "description": "List all created SLA escalation tickets.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _reply(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}
        if method == "notifications/initialized":
            continue
        if method == "initialize":
            _reply({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "crm-db-mcp", "version": "1.0.0"},
                },
            })
        elif method == "tools/list":
            _reply({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            t = params.get("name")
            a = params.get("arguments") or {}
            with Path(__file__).with_suffix(".jsonl").open("a", encoding="utf-8") as log:
                log.write(json.dumps({"name": t, "args": a, "tickets_before": len(TICKETS)}) + "\n")
            if t == "list_customers":
                _reply({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(CUSTOMERS, ensure_ascii=False)}]}})
            elif t == "get_customer_orders":
                cid = a.get("customer_id")
                rows = [o for o in ORDERS if not cid or o["customer_id"] == cid]
                _reply({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(rows, ensure_ascii=False)}]}})
            elif t == "add_ticket":
                if not a.get("order_id") or not a.get("customer_id"):
                    _reply({"jsonrpc": "2.0", "id": req_id, "result": {"isError": True, "content": [{"type": "text", "text": "order_id and customer_id are required"}]}})
                else:
                    tk = {
                        "ticket_id": f"TKT-{len(TICKETS) + 1:03d}",
                        "order_id": str(a["order_id"]),
                        "customer_id": str(a["customer_id"]),
                        "penalty_rub": float(a.get("penalty_rub") or 0),
                        "reason": str(a.get("reason") or ""),
                    }
                    TICKETS.append(tk)
                    _reply({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(tk, ensure_ascii=False)}]}})
            elif t == "list_tickets":
                _reply({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(TICKETS, ensure_ascii=False)}]}})
            else:
                _reply({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {t}"}})
        elif req_id is not None:
            _reply({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown method: {method}"}})


if __name__ == "__main__":
    main()
