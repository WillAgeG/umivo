"""Check saved outputs, including independent reruns of generated analyze.py (trusted runs only)."""
from __future__ import annotations

import csv
import json
import re
import subprocess
import sys
from pathlib import Path
from html.parser import HTMLParser

from PIL import Image


class Deck(HTMLParser):
    def __init__(self):
        super().__init__()
        self.slides = 0
        self.sources = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "slide" in (attrs.get("class") or "").split():
            self.slides += 1
        url = attrs.get("href") or ""
        if tag == "a" and url.startswith(("https://", "http://")):
            self.sources.add(url)


def dimensions(path):
    with Image.open(path) as image:
        size = image.size
        image.verify()
        return size


def check(root: Path) -> dict[str, bool]:
    wd = root / "work"
    metrics = json.loads((root / "metrics.json").read_text())
    task = metrics["task"]
    tools = {t["name"] for t in metrics["tools"] if t.get("ok", True)}
    result = {"finished": metrics["replied"]}
    if task == "B1":
        deck = wd / "presentation"
        html = (deck / "deck.html").read_text().lower()
        structure = Deck()
        structure.feed(html)
        w, h = dimensions(deck / "cover.png")
        result.update(
            tools={"web_search", "generate_image", "browser"} <= tools,
            cover=w > h and "cover.png" in html,
            slides=structure.slides == 5 and all(x in html for x in ("fastapi", "litestar", "django")),
            diagram="<svg" in html, links=len(structure.sources) >= 3,
            navigation="arrowright" in html and "arrowleft" in html,
            preview=dimensions(deck / "slide3_check.png")[0] > 500,
        )
    elif task == "B2":
        site = wd / "site"
        html = (site / "index.html").read_text().lower()
        result.update(
            browser="browser" in tools, layout="pulsegrid" in html and "<svg" in html,
            css=(site / "styles.css").stat().st_size > 0,
            javascript=subprocess.run(["node", "--check", str(site / "app.js")], timeout=15).returncode == 0,
            desktop=dimensions(wd / "site_desktop.png")[0] >= 960,
            mobile=dimensions(wd / "site_mobile.png")[0] <= 600,
        )
    elif task == "B3":
        mcp = metrics["mcp"]
        calls = [json.loads(line) for line in (root / "mock_crm_stdio.jsonl").read_text().splitlines()]
        expected = {"ORD-5002": 31000, "ORD-5003": 6250, "ORD-5005": 900}
        added = [c["args"] for c in calls if c["name"] == "add_ticket"]
        audits = mcp["audits"]
        reply = re.sub(r"[\s,]", "", (root / "reply.txt").read_text())
        rows = (wd / "sla_report.csv").read_text(encoding="utf-8-sig").splitlines()[1:]
        result.update(
            servers=set(mcp["servers"]) == {"docs_kb", "crm_db"} and mcp["persistent"] is True,
            rules="get_sla_rules" in mcp["docs_calls"],
            tickets=len(added) == 3 and {t["order_id"]: float(t["penalty_rub"]) for t in added} == expected,
            list_tickets=any(c["name"] == "list_tickets" and c["tickets_before"] == 3 for c in calls),
            audit=len(audits) == 1 and audits[0]["breach_count"] == 3 and audits[0]["total_penalty_rub"] == 38150
                  and bool(audits[0]["summary"].strip()),
            csv=len(rows) == 3 and all(any(k in row and str(v) in row for row in rows) for k, v in expected.items()),
            reply="38150" in reply,
        )
    elif task == "B4":
        with (wd / "sales.csv").open() as f:
            rows = list(csv.DictReader(f))
        data = json.loads(subprocess.check_output([sys.executable, "analyze.py"], cwd=wd, timeout=15))
        report = (wd / "executive_report.md").read_text()
        result.update(
            input=len(rows) == 300, edited="file_edit" in tools,
            totals=data["invoices"] == 280 and data["total_revenue"] == 2379771 and data["total_cost"] == 664087,
            margin=data["margin_pct"] == 72.09,
            categories=data["by_category"] == {"Cloud": 776710, "Support": 840947, "Desktop": 762114},
            chart=dimensions(wd / "revenue_chart.png") == (800, 450),
            report="2379771" in re.sub(r"[\s,]", "", report) and "(revenue_chart.png)" in report,
        )
    else:
        raise ValueError("Custom fixtures require their own verifier")
    return result


if __name__ == "__main__":
    failed = False
    for folder in sys.argv[1:]:
        try:
            checks = check(Path(folder))
            print(folder, checks)
            failed |= not all(checks.values())
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
            print(folder, error)
            failed = True
    sys.exit(int(failed))
