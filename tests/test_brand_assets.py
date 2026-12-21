"""Keep the shipped icon, theme lockups and generated desktop artwork in sync, without image dependencies."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import struct
import xml.etree.ElementTree as ET

from umivo import server

ROOT = Path(__file__).resolve().parents[1]
NS = "{http://www.w3.org/2000/svg}"
PALETTE = ("#FFC42E", "#FF8A2A", "#22C3F3", "#3A78FF", "#FF8A2A",
           "#FF4A4A", "#FF4D8D", "#7A4DFF", "#3A78FF")


def svg(name):
    return ET.parse(ROOT / name).getroot()


def colors(root):
    return tuple(g.find(NS + "stop").get("stop-color") for g in root.iter(NS + "radialGradient"))


def test_signature_and_original_spectrum_match_in_both_themes_and_readme():
    for theme in ("light", "dark"):
        logo = svg(f"src/umivo/web/logo-on-{theme}.svg")
        assert logo.get("viewBox") == "0 0 152 48"
        paths = list(logo.iter(NS + "path"))
        assert len(paths) == 1
        assert paths[0].get("fill") == ("#0B0B0C" if theme == "light" else "#F5F5F2")
        texts = list(logo.iter(NS + "text"))
        assert len(texts) == 1 and texts[0].text == "Umivo"
    icon = svg("src/umivo/web/favicon.svg")
    assert icon.get("viewBox") == "0 0 1024 1024"
    assert icon.find(NS + "rect").get("fill") == "#09090b"
    assert icon.find(NS + "path").get("fill") == "#FFFFFF"


def test_desktop_rasters_are_current_and_have_the_expected_canvas():
    manifest = json.loads((ROOT / "desktop/build/icons.json").read_text(encoding="utf-8"))
    pngs = {"desktop/build/icon.png", "desktop/build/icon-mac.png"}
    outputs = pngs | {"desktop/build/icon.ico"}
    assert set(manifest["sha256"]) == outputs | {"src/umivo/web/favicon.svg"}
    assert manifest["size"] == 1024 and manifest["mac_tile"] == 824
    for name, digest in manifest["sha256"].items():
        data = (ROOT / name).read_bytes()
        hashed = data.replace(b"\r\n", b"\n") if name.endswith(".svg") else data
        assert hashlib.sha256(hashed).hexdigest() == digest, f"Regenerate desktop icons: {name} has changed"
        if name in pngs:
            assert data[:8] == b"\x89PNG\r\n\x1a\n"
            assert data[12:16] == b"IHDR"
            assert struct.unpack(">IIBB", data[16:26]) == (1024, 1024, 8, 6)
        elif name.endswith(".ico"):
            assert data[:4] == b"\x00\x00\x01\x00"


def test_desktop_packages_use_the_current_icons():
    build = json.loads((ROOT / "desktop/package.json").read_text(encoding="utf-8"))["build"]
    assert build["mac"]["icon"] == "build/icon-mac.png"
    assert build["linux"]["icon"] in ("build/icon.png", "build/icons")
    assert build["win"]["icon"] == "build/icon.ico"
    assert {"build/icon.png", "build/icon-mac.png", "build/icon.ico"} <= set(build["files"])


def test_web_serves_the_same_brand_assets_that_ship_on_disk():
    for name in ("favicon.svg", "logo-on-light.svg", "logo-on-dark.svg"):
        data, content_type = server.STATIC["/" + name]
        assert content_type == "image/svg+xml"
        assert data == (ROOT / "src/umivo/web" / name).read_bytes()


def test_readme_references_both_updated_headers_with_a_shared_cache_version():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    urls = re.findall(r'(?:srcset|src)="(docs/assets/readme-header-(?:light|dark)\.svg\?v=[^"]+)"', readme)
    assert len(urls) == 2
    assert {url.split("?")[0] for url in urls} == {
        "docs/assets/readme-header-light.svg", "docs/assets/readme-header-dark.svg",
    }
    assert len({url.split("?v=")[1] for url in urls}) == 1
    assert all((ROOT / url.split("?")[0]).is_file() for url in urls)


def test_readme_shows_the_benchmark_chart_after_the_title():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    chart = "docs/assets/readme-header-benchmarks.png"
    assert readme.index("\n# Umivo\n") < readme.index(chart) < readme.index("\n## The idea\n")
    assert (ROOT / chart).is_file()
