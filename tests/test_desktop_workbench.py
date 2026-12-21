"""Desktop recovery and packaging contracts; no update server or user credentials."""
from pathlib import Path
import json
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_desktop_source_ui_and_cli_selection():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed")
    result = subprocess.run([node, str(Path(__file__).with_name("desktop_development.js"))], capture_output=True,
                            text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "ok\n"


@pytest.mark.parametrize("script", ["desktop_recovery.js", "desktop_service.js"])
def test_desktop_service_recovery(script):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is not installed")
    result = subprocess.run([node, str(Path(__file__).with_name(script))], capture_output=True,
      text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_packaging_includes_cli_and_signed_release_configuration():
    data = json.loads((ROOT / "desktop" / "package.json").read_text())
    assert data["build"]["extraResources"][0]["to"] == "umivo"
    # Installed copies depend on a stable application identity.
    assert data["build"]["appId"] == "pro.umivo.desktop"
    assert data["build"]["mac"]["hardenedRuntime"]
    assert data["build"]["afterSign"] == "scripts/notarize.js"
    assert (ROOT / "desktop" / data["build"]["afterSign"]).is_file()
    assert data["build"]["mac"].get("identity") != "-"
    assert data["dependencies"]["electron-updater"]
    assert "bundle:cli" in data["scripts"]["dist"]
    source = (ROOT / "desktop" / "main.js").read_text(encoding="utf-8")
    assert source.index('"umivo", exe') < source.index('const dirs =')
    updates = (ROOT / "desktop" / "updates.js").read_text(encoding="utf-8")
    assert "updates.js" in data["build"]["files"]
    assert 'autoUpdater.autoDownload = false' in updates
    assert 'autoUpdater.autoInstallOnAppQuit = false' in updates
    assert 'event.sender === liveWin()?.webContents' in source
    assert 'if (DEVELOPMENT && process.env.UMIVO_FORCE_UPDATE_CHECK !== "1")' in source
    assert 'extraMetadata.umivoDevelopment=true' in (ROOT / "desktop/scripts/dev-app.js").read_text(encoding="utf-8")


def test_linux_packages_install_icons_at_the_sizes_themes_look_up():
    import struct

    data = json.loads((ROOT / "desktop" / "package.json").read_text())
    assert data["desktopName"] == "pro.umivo.desktop"
    assert data["build"]["linux"]["icon"] == "build/icons"
    assert data["build"]["linux"]["syncDesktopName"] is True
    folder = ROOT / "desktop" / "build" / "icons"
    for size in (16, 24, 32, 48, 64, 128, 256, 512):
        raw = (folder / f"{size}x{size}.png").read_bytes()
        assert raw[:8] == b"\x89PNG\r\n\x1a\n"
        assert struct.unpack(">II", raw[16:24]) == (size, size)


def test_the_window_appears_with_its_first_frame_not_as_an_empty_window_before_it():
    main = (ROOT / "desktop/main.js").read_text(encoding="utf-8")
    assert "show: false" in main and 'win.once("ready-to-show", reveal)' in main
    assert 'once("did-fail-load", reveal)' in main               # a page that failed still gets its window
    assert "nativeTheme?.shouldUseDarkColors" in main            # and its colour until then is the system's
