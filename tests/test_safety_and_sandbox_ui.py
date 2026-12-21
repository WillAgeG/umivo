"""Tests for built-in pre_bash destructive command guard, Web Settings Sandbox UI, and Russian/Dark Umivo defaults."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import umivo
from umivo import session
from umivo.runtime import agent as agent_mod
from umivo.runtime import safety
from test_server import Client
import test_web_e2e as e2e

chrome_page = e2e.chrome_page


@pytest.mark.parametrize("cmd", [
    "rm -rf /",
    "rm -rf /*",
    "rm -fr /",
    "sudo rm -rf /",
    "rm -rf ~",
    "rm -rf ~/",
    "rm -rf $HOME",
    "rm -rf ${HOME}/*",
    "rm --no-preserve-root -rf /tmp/x",
    "rm -rf /System",
    "rm -rf /etc",
    "rm -rf /Users",
    "rm -rf /Users/*",
    "rm -rf ~/.ssh",
    "rm -rf ~/.umivo",
    "echo ok && rm -rf /",
    "bash -c 'rm -rf /'",
    "sh -lc \"rm -rf ~\"",
    "mkfs.ext4 /dev/sda1",
    "dd if=/dev/zero of=/dev/disk0 bs=1m",
    "diskutil eraseDisk APFS Untitled disk0",
    ":(){ :|:& };:",
    "chmod -R 777 /",
    "chown -R root:root /etc",
    "shutdown -h now",
    "reboot",
    "echo bad > /dev/sda",
    # Windows PowerShell & cmd.exe catastrophic commands
    r"Remove-Item -Recurse -Force C:\\",
    r"Remove-Item -Recurse -Force C:\Windows",
    r"Remove-Item -Recurse -Force $env:USERPROFILE",
    r"Remove-Item -Recurse -Force C:\Users\Alex",
    r"Remove-Item -Recurse HKLM:\SOFTWARE\Test",
    r"del /s /q C:\Windows",
    r"rd /s /q C:\Users\Alex",
    r"rmdir /s /q C:\\",
    r"format C:",
    r"Format-Volume -DriveLetter C",
    r"Clear-Disk -Number 0 -RemoveData",
    r"reg delete HKLM\SOFTWARE\Microsoft /f",
    r'powershell -Command "Remove-Item -Recurse -Force C:\Windows"',
    r'cmd /c "rd /s /q C:\Windows"',
    # Grammar, substitution, wrapper, Windows $env:, chmod, glob, and raw-device bypasses
    "echo ok & rm -rf /",
    "echo ok |& rm -rf /",
    "echo $(rm -rf /)",
    'echo "$(rm -rf /)"',
    "echo `rm -rf /`",
    "(rm -rf /)",
    "{ rm -rf /; }",
    "! rm -rf /",
    "if true; then rm -rf /; fi",
    'eval "rm -rf /"',
    "env -u FOO rm -rf /",
    "nice -n 10 rm -rf /",
    "timeout -s KILL 10 rm -rf /",
    'su -c "rm -rf /"',
    r"Remove-Item -Recurse -Force $env:USERPROFILE\.ssh",
    r"Remove-Item -Recurse -Force C:\Windows\Temp\..",
    "rmdir /s /q /",
    "rd -rf /etc",
    "chmod -R --reference=/tmp/ref /",
    "chmod -R -x /",
    "dd if=/dev/zero of=//dev/sda bs=1m",
    "shred //dev/sda",
    "echo x > //dev/sda",
    "echo x > /dev/mmcblk0",
    "rm -rf /?",
    "rm -rf /etc/*.*",
    "find / -delete",
])
def test_safety_guard_blocks_catastrophic_commands(cmd: str, tmp_path: Path):
    reason = safety.check_command(cmd, cwd=tmp_path)
    assert reason is not None, f"Expected safety guard to block: {cmd}"


@pytest.mark.parametrize("cmd", [
    "rm -rf ./dist",
    "rm -rf build node_modules",
    "rm -rf /tmp/umivo-test-dir",
    'echo "never run rm -rf /"',
    'git commit -m "block rm -rf / and diskutil eraseDisk"',
    'grep -n "rm -rf /" src/umivo/runtime/safety.py',
    "dd if=/dev/zero of=/dev/null bs=1 count=1",
    "chmod -R 755 ./scripts",
    "python3 -c 'print(1 + 1)'",
    r"Remove-Item -Recurse -Force .\dist",
    r"Remove-Item -LiteralPath .\temp.txt -Force",
    r"del /q .\temp.log",
    "echo '$(rm -rf /)'",
    "find ./build -name '*.tmp' -delete",
])
def test_safety_guard_allows_normal_commands(cmd: str, tmp_path: Path):
    reason = safety.check_command(cmd, cwd=tmp_path)
    assert reason is None, f"Unexpectedly blocked safe command {cmd!r}: {reason}"


def test_agent_run_bash_enforces_safety_guard_by_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "fh"))
    sess_dir = tmp_path / "sess"
    sess_dir.mkdir()
    workdir = tmp_path / "work"
    workdir.mkdir()

    # Enabled by default
    ag = agent_mod.Agent(sess_dir)
    ag.cfg["workdir"] = str(workdir)
    blocked = ag.tool_bash({"command": "rm -rf /"}, 1)
    assert "blocked by safety guard" in blocked

    # Safe command still executes normally
    ok = ag.tool_bash({"command": "echo umivo-ok"}, 2)
    assert "umivo-ok" in ok

    # Explicit opt-out via safe_commands: false disables the built-in guard
    ag_off = agent_mod.Agent(sess_dir)
    ag_off.cfg["workdir"] = str(workdir)
    ag_off.cfg["safe_commands"] = False
    ran: list[str] = []
    ag_off.pre_bash_hook = lambda c: (ran.append(c) or "custom hook stopped it")
    res = ag_off.tool_bash({"command": "rm -rf /"}, 3)
    assert ran == ["rm -rf /"]
    assert "blocked by hook" in res


def test_workbench_advanced_sandbox_and_safe_commands_api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "fh"))
    web_client = Client(tmp_path / "project")
    try:
        status, data = web_client.request("/api/workbench/advanced")
        assert status == 200
        assert "sandbox_host" in data
        assert data["sandbox_resolved"]["mode"] == "workspace"
        assert data["sandbox_resolved"]["network"] == "full"

        status, reply = web_client.request("/api/workbench/advanced", {
            "values": {
                "safe_commands": False,
                "permission_mode": "auto",
                "sandbox": {
                    "mode": "workspace",
                    "network": "allowlist",
                    "allowed_domains": ["pypi.org", "github.com"],
                    "protect_git": True,
                },
            },
        })
        assert status == 200, reply
        saved = session.read_settings()
        assert saved["safe_commands"] is False
        assert saved["permission_mode"] == "auto"
        assert saved["sandbox"]["mode"] == "workspace"
        assert saved["sandbox"]["network"] == "allowlist"
        assert saved["sandbox"]["allowed_domains"] == ["pypi.org", "github.com"]

        # Invalid sandbox mode and permission_mode are rejected cleanly
        bad_status, _ = web_client.request("/api/workbench/advanced", {
            "values": {"sandbox": {"mode": "invalid-mode"}},
        })
        assert bad_status == 400
        bad_perm_status, _ = web_client.request("/api/workbench/advanced", {
            "values": {"permission_mode": "godmode"},
        })
        assert bad_perm_status == 400
    finally:
        web_client.close()


@pytest.mark.parametrize("browser_language", [None], indirect=True)
def test_web_ui_russian_dark_umivo_defaults_and_sandbox_toggle(
    monkeypatch: pytest.MonkeyPatch,
    chrome_page,
    tmp_path: Path,
):
    from umivo import server

    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "fh_ui"))
    web_client = Client(tmp_path / "project")
    try:
        chrome_page.navigate(server.address(web_client.httpd, web_client.hub))
        chrome_page.wait_for("Boolean(document.querySelector('.welcome-title'))")

        # Out-of-the-box: Russian language, Dark theme, Umivo branding & direct sign-in prompt
        assert chrome_page.eval("document.documentElement.lang") == "ru-RU"
        assert chrome_page.eval("document.documentElement.dataset.theme") == "dark"
        assert chrome_page.eval("document.title") == "Umivo"
        assert "Войти в Umivo" in chrome_page.eval("document.querySelector('.welcome-title').textContent")
        assert chrome_page.eval("Boolean(document.querySelector('.umivo-google-btn'))")
        assert chrome_page.eval("Boolean(document.querySelector('.umivo-welcome-phone input[type=tel]'))")

        # Verify stale legacy appearance pref without languageChosen auto-migrates to Russian
        chrome_page.eval("localStorage.setItem('umivo.appearance', JSON.stringify({language:'en',font:'system',size:14,density:'compact'}))")
        chrome_page.navigate(server.address(web_client.httpd, web_client.hub))
        chrome_page.wait_for("Boolean(document.querySelector('.welcome-title'))")
        assert chrome_page.eval("document.documentElement.lang") == "ru-RU"
        assert "Войти в Umivo" in chrome_page.eval("document.querySelector('.welcome-title').textContent")

        # Open Settings -> General and verify Safety & Sandbox section
        chrome_page.eval("void openSettings('defaults')")
        chrome_page.wait_for("Boolean(document.querySelector('#dialog .safety-sandbox-section'))")
        sec_text = chrome_page.eval("document.querySelector('#dialog .safety-sandbox-section').textContent")
        assert "Безопасность и песочница" in sec_text
        assert "Защита от опасных команд" in sec_text
        assert "Песочница команд" in sec_text

        # Toggle built-in dangerous command protection off and verify persistence in config.json
        import time
        chrome_page.eval(
            "document.querySelector('#dialog .safety-sandbox-section .switch').click()"
        )
        chrome_page.wait_for(
            "document.querySelector('#dialog .safety-sandbox-section .switch').getAttribute('aria-checked') === 'false'"
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and session.read_settings().get("safe_commands") is not False:
            time.sleep(0.05)
        assert session.read_settings().get("safe_commands") is False

        # Out-of-the-box: Workspace sandbox is ALREADY enabled, so network controls are visible immediately
        chrome_page.wait_for(
            "Boolean(document.querySelector('#dialog [data-sandbox-network]'))",
            timeout=10,
        )
        # Toggle sandbox to "off", verify persisted, then back to "workspace"
        chrome_page.eval(
            "[...document.querySelectorAll('#dialog .sandbox-mode-card .seg button')][0].click()"
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and session.read_settings().get("sandbox", {}).get("mode") != "off":
            time.sleep(0.05)
        assert session.read_settings()["sandbox"]["mode"] == "off"

        chrome_page.eval(
            "[...document.querySelectorAll('#dialog .sandbox-mode-card .seg button')][1].click()"
        )
        chrome_page.wait_for(
            "Boolean(document.querySelector('#dialog [data-sandbox-network]'))",
            timeout=10,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and session.read_settings().get("sandbox", {}).get("mode") != "workspace":
            time.sleep(0.05)
        cfg = session.read_settings()
        assert cfg["sandbox"]["mode"] == "workspace"
        assert cfg["sandbox"]["network"] == "full"

        # Switch sandbox network to Allowlist and save allowed domains
        chrome_page.eval(
            "[...document.querySelectorAll('#dialog [data-sandbox-network] button')][1].click()"
        )
        chrome_page.wait_for(
            "Boolean(document.querySelector('#dialog .safety-sandbox-section input[type=text]'))",
            timeout=10,
        )
        chrome_page.eval(
            "document.querySelector('#dialog .safety-sandbox-section input[type=text]').value = 'pypi.org, github.com'; "
            "document.querySelector('#dialog .safety-sandbox-section button.ink').click()"
        )
        chrome_page.wait_for("true")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if session.read_settings().get("sandbox", {}).get("allowed_domains") == ["pypi.org", "github.com"]:
                break
            time.sleep(0.05)
        assert session.read_settings()["sandbox"]["allowed_domains"] == ["pypi.org", "github.com"]

        # Toggle Plan Mode on and off inside Settings -> General -> Safety & sandbox
        chrome_page.wait_for("Boolean(document.querySelector('#dialog .plan-mode-card .switch'))")
        chrome_page.eval("document.querySelector('#dialog .plan-mode-card .switch').click()")
        chrome_page.wait_for(
            "document.querySelector('#dialog .plan-mode-card .switch').getAttribute('aria-checked') === 'true'"
        )
        chrome_page.eval("document.querySelector('#dialog .plan-mode-card .switch').click()")
        chrome_page.wait_for(
            "document.querySelector('#dialog .plan-mode-card .switch').getAttribute('aria-checked') === 'false'"
        )

        # Close Settings and verify composer "Локальные разрешения" popover (and no Plan button cluttering composer)
        chrome_page.eval("document.querySelector('#dialog').close()")
        chrome_page.wait_for("Boolean(document.querySelector('#perm-btn')) && !document.querySelector('#plan-toggle')")
        assert "Turbo" in chrome_page.eval("document.querySelector('#perm-btn').textContent")
        chrome_page.eval("document.querySelector('#perm-btn').click()")
        chrome_page.wait_for("Boolean(document.querySelector('.perm-menu') && !document.querySelector('.perm-menu').hidden)")
        menu_txt = chrome_page.eval("document.querySelector('.perm-menu').textContent")
        for expected in (
            "Локальные разрешения",
            "Запрашивать проверку",
            "По умолчанию",
            "Авто",
            "Turbo",
            "Выполнять все команды без ограничений.",
        ):
            assert expected in menu_txt
        # Select "Авто" from the popover and verify button updates and persists
        chrome_page.eval("[...document.querySelectorAll('.perm-menu .perm-opt')][2].click()")
        chrome_page.wait_for("document.querySelector('#perm-btn').textContent.includes('Авто')")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and session.read_settings().get("permission_mode") != "auto":
            time.sleep(0.05)
        assert session.read_settings().get("permission_mode") == "auto"

        # Mobile viewport (<= 760px): always defaults to Turbo, hides permission picker, shortcut hint & model context bar
        chrome_page.set_viewport(390, 844)
        assert chrome_page.eval("getComputedStyle(document.querySelector('#perm-btn')).display") == "none"
        assert chrome_page.eval("getComputedStyle(document.querySelector('#hint .hint-keys')).display") == "none"
        assert chrome_page.eval("getComputedStyle(document.querySelector('#hint')).display") == "none"
        # Even with active session context usage reported, #hint and #context stay hidden on mobile
        chrome_page.eval(
            "(() => { const prev = view.state; "
            "view.state = { ...(prev || {}), context_share: 0.42, context_window: 128000, context_tokens: 53760 }; "
            "hint(); view._prevTestState = prev; })()"
        )
        assert chrome_page.eval("document.querySelector('#context').hidden") is False
        assert chrome_page.eval("getComputedStyle(document.querySelector('#hint')).display") == "none"
        assert chrome_page.eval("getComputedStyle(document.querySelector('#context')).display") == "none"
        chrome_page.eval("view.state = view._prevTestState; delete view._prevTestState; hint();")
        assert chrome_page.eval("currentPermissionState().mode") == "turbo"
        assert chrome_page.eval("peekNextConfig().permission_mode") == "turbo"
        chrome_page.eval("openPermMenu()")
        assert chrome_page.eval("!document.querySelector('.perm-menu') || document.querySelector('.perm-menu').hidden") is True
        assert chrome_page.eval("document.documentElement.scrollWidth <= window.innerWidth") is True

        # 1) iOS anti-zoom: >= 16px on composer input & mirror
        assert chrome_page.eval("getComputedStyle(document.querySelector('#input')).fontSize") == "16px"
        assert chrome_page.eval("getComputedStyle(document.querySelector('#voice-mirror')).fontSize") == "16px"

        # 2) Viewport + PWA meta + dynamic theme-color sync
        vp_content = chrome_page.eval("document.querySelector('meta[name=\"viewport\"]').content")
        assert "viewport-fit=cover" in vp_content
        assert "interactive-widget=resizes-content" in vp_content
        assert chrome_page.eval("document.querySelector('link[rel=\"manifest\"]').getAttribute('href')") == "/manifest.webmanifest"
        assert chrome_page.eval("document.querySelector('link[rel=\"apple-touch-icon\"]').getAttribute('href')") == "/apple-touch-icon.png"
        chrome_page.eval("applyTheme('light')")
        assert chrome_page.eval("document.querySelector('meta[name=\"theme-color\"]').content") == "#ffffff"
        chrome_page.eval("applyTheme('dark')")
        assert chrome_page.eval("document.querySelector('meta[name=\"theme-color\"]').content") == "#0f0f11"

        # 3) Welcome screen keeps composer pinned to the bottom of the mobile viewport
        dock_bottom = chrome_page.eval("Math.round(document.querySelector('#dock').getBoundingClientRect().bottom)")
        assert abs(dock_bottom - 844) <= 2

        # 4) Decluttered header & enlarged mobile touch targets (>= 36px)
        assert chrome_page.eval("getComputedStyle(document.querySelector('#more')).display") == "none"
        assert chrome_page.eval("document.querySelector('#head-new').hidden") is True
        for sel in ("#menu", "#attach", "#mic", "#send"):
            rect = chrome_page.eval(
                f"(() => {{ const r = document.querySelector('{sel}').getBoundingClientRect(); "
                f"return [Math.round(r.width), Math.round(r.height)]; }})()"
            )
            assert rect[0] >= 36 and rect[1] >= 36, f"{sel} touch target too small: {rect}"

        # 5) Model picker renders as a full-width bottom sheet with backdrop on mobile
        chrome_page.eval("pickModelAndEffort(true)")
        chrome_page.wait_for(
            "Boolean(document.querySelector('.pop.models.sheet') && document.querySelector('.pop-scrim')) "
            "&& Math.abs(document.querySelector('.pop.models.sheet').getBoundingClientRect().bottom - window.innerHeight) <= 2"
        )
        sheet_rect = chrome_page.eval(
            "(() => { const r = document.querySelector('.pop.models.sheet').getBoundingClientRect(); "
            "return { w: Math.round(r.width), bottom: Math.round(r.bottom) }; })()"
        )
        assert sheet_rect["w"] >= 388
        assert abs(sheet_rect["bottom"] - 844) <= 2
        assert chrome_page.eval("getComputedStyle(document.querySelector('.pop.models.sheet .sheet-grab')).display") == "block"
        chrome_page.eval("document.querySelector('.pop-scrim').click()")
        chrome_page.wait_for("!document.querySelector('.pop.models') && !document.querySelector('.pop-scrim')")

        # 6) Sidebar swipe-right from left edge opens, swipe-left closes
        chrome_page.eval("""
            (() => {
              const fire = (target, type, x, y) => {
                const touch = new Touch({ identifier: 1, target, clientX: x, clientY: y });
                const ev = new TouchEvent(type, {
                  bubbles: true, cancelable: true,
                  touches: type === 'touchend' ? [] : [touch],
                  targetTouches: type === 'touchend' ? [] : [touch],
                  changedTouches: [touch],
                });
                target.dispatchEvent(ev);
              };
              const main = document.querySelector('main');
              fire(main, 'touchstart', 12, 300);
              fire(main, 'touchmove', 110, 304);
              fire(main, 'touchend', 110, 304);
            })()
        """)
        assert chrome_page.eval("document.querySelector('#app').classList.contains('nav')") is True
        chrome_page.eval("""
            (() => {
              const fire = (target, type, x, y) => {
                const touch = new Touch({ identifier: 2, target, clientX: x, clientY: y });
                const ev = new TouchEvent(type, {
                  bubbles: true, cancelable: true,
                  touches: type === 'touchend' ? [] : [touch],
                  targetTouches: type === 'touchend' ? [] : [touch],
                  changedTouches: [touch],
                });
                target.dispatchEvent(ev);
              };
              const side = document.querySelector('#side');
              fire(side, 'touchstart', 190, 300);
              fire(side, 'touchmove', 50, 304);
              fire(side, 'touchend', 50, 304);
            })()
        """)
        assert chrome_page.eval("document.querySelector('#app').classList.contains('nav')") is False

        # 7) Full-screen Settings on mobile with zero horizontal overflow and zero squished vertical labels
        for tab_id in ("defaults", "appearance", "mcp", "about"):
            chrome_page.eval(f"void openSettings('{tab_id}')")
            chrome_page.wait_for(f"document.querySelector('dialog.settings .pane')?.dataset?.tab === '{tab_id}'")
            if tab_id == "defaults":
                chrome_page.eval("document.querySelectorAll('dialog.settings details').forEach(d => d.open = true)")
            metrics = chrome_page.eval("""(() => {
              const d = document.querySelector('dialog.settings');
              const pg = d.querySelector('.settings-page');
              const r = d.getBoundingClientRect();
              const squished = [];
              for (const el of pg.querySelectorAll('.card .what, .wb-field > span')) {
                const er = el.getBoundingClientRect();
                if (er.width > 0 && er.width < 120 && el.textContent.trim().length > 8) {
                  squished.push(el.textContent.trim().slice(0, 32));
                }
              }
              return { w: Math.round(r.width), h: Math.round(r.height), overflowX: pg.scrollWidth > pg.clientWidth + 1, squished };
            })()""")
            assert metrics["w"] == 390 and metrics["h"] == 844, f"Settings tab {tab_id} not fullscreen: {metrics}"
            assert metrics["overflowX"] is False, f"Settings tab {tab_id} overflowed horizontally: {metrics}"
            assert metrics["squished"] == [], f"Settings tab {tab_id} has squished labels: {metrics}"
        chrome_page.eval("document.querySelector('dialog.settings .settings-close').click()")
        chrome_page.wait_for("!document.querySelector('#dialog').open")

        # 8) Full-screen Command Palette on mobile with visible close button & translated actions
        chrome_page.eval("commandPalette()")
        chrome_page.wait_for("Boolean(document.querySelector('dialog.palette[open]'))")
        pal = chrome_page.eval("""(() => {
          const d = document.querySelector('dialog.palette');
          const r = d.getBoundingClientRect();
          return {
            w: Math.round(r.width),
            h: Math.round(r.height),
            closeDisplay: getComputedStyle(d.querySelector('.palette-close')).display,
            inputSize: getComputedStyle(d.querySelector('.palette-search')).fontSize,
            text: d.textContent,
          };
        })()""")
        assert pal["w"] == 390 and pal["h"] == 844
        assert pal["closeDisplay"] != "none"
        assert pal["inputSize"] == "16px"
        assert "Фильтр сессий" in pal["text"]
        chrome_page.eval("document.querySelector('dialog.palette .palette-close').click()")
        chrome_page.wait_for("!document.querySelector('#dialog').open")

        # 9) Mobile side drawer keeps single-row header with scrollable tabs
        chrome_page.eval("document.querySelector('.panel-toggle').click()")
        chrome_page.wait_for("!document.querySelector('#drawer').hidden")
        drawer_hdr_h = chrome_page.eval("Math.round(document.querySelector('#drawer > header').getBoundingClientRect().height)")
        assert drawer_hdr_h <= 64, f"Mobile drawer header wrapped unexpectedly: {drawer_hdr_h}px"
        chrome_page.eval("document.querySelector('#drawer-close').click()")
        chrome_page.wait_for("document.querySelector('#drawer').hidden")

        # 10) Desktop parity check (> 760px)
        chrome_page.set_viewport(1280, 800)
        assert chrome_page.eval("getComputedStyle(document.querySelector('#perm-btn')).display") != "none"
        assert chrome_page.eval("getComputedStyle(document.querySelector('#head-new')).display") == "none"
        chrome_page.eval("pickModelAndEffort()")
        chrome_page.wait_for("Boolean(document.querySelector('.pop.models'))")
        assert chrome_page.eval("document.querySelector('.pop.models').classList.contains('sheet')") is False
        assert chrome_page.eval("Boolean(document.querySelector('.pop-scrim'))") is False
        chrome_page.eval("closeMenus()")
        chrome_page.eval("void openSettings('defaults')")
        chrome_page.wait_for("document.querySelector('dialog.settings')?.open")
        desk_settings_w = chrome_page.eval("Math.round(document.querySelector('dialog.settings').getBoundingClientRect().width)")
        assert 900 <= desk_settings_w <= 1140
        chrome_page.eval("document.querySelector('#dialog').close()")
    finally:
        web_client.close()


def test_pwa_manifest_and_icons_served_by_server_and_gateway():
    from umivo import server, web_gateway

    # server.py static assets
    assert "/manifest.webmanifest" in server.STATIC
    raw_manifest, manifest_ctype = server.STATIC["/manifest.webmanifest"]
    assert "application/manifest+json" in manifest_ctype
    manifest = json.loads(raw_manifest.decode("utf-8"))
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/"
    icon_srcs = {item["src"] for item in manifest["icons"]}
    assert {"/icon-192.png", "/icon-512.png", "/favicon.svg"} <= icon_srcs

    for path in ("/apple-touch-icon.png", "/icon-192.png", "/icon-512.png"):
        data, ctype = server.STATIC[path]
        assert ctype == "image/png"
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        assert path not in server.STATIC_GZ

    # web_gateway.py public login + static assets
    for path in ("/manifest.webmanifest", "/apple-touch-icon.png", "/icon-192.png", "/icon-512.png"):
        assert path in web_gateway.LOGIN_ASSETS
        assert path in web_gateway._STATIC_WEB_ASSETS
        if path.endswith(".png"):
            assert path not in web_gateway._STATIC_WEB_GZ
    login_html = web_gateway._render_login_html("https://umivo.pro", "https://billing.umivo.pro").decode("utf-8")
    assert 'href="/manifest.webmanifest"' in login_html
    assert 'href="/apple-touch-icon.png"' in login_html
    assert "viewport-fit=cover" in login_html


def test_desktop_package_umivo_rebrand():
    root = Path(__file__).resolve().parents[1]
    pkg = json.loads((root / "desktop" / "package.json").read_text(encoding="utf-8"))
    assert pkg["productName"] == "Umivo"
    assert pkg["version"] == umivo.__version__
    assert pkg["desktopName"] == "pro.umivo.desktop"
    assert pkg["build"]["appId"] == "pro.umivo.desktop"
    assert pkg["build"]["nsis"]["artifactName"].startswith("Umivo-Setup-")
    assert pkg["build"]["mac"]["artifactName"].startswith("Umivo-")
    main_js = (root / "desktop" / "main.js").read_text(encoding="utf-8")
    assert 'title: "Umivo"' in main_js
    assert 'pro.umivo.desktop' in main_js
    assert 'Новый диалог' in main_js
