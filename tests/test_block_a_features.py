"""Regression tests for Block A features (#465, #594, #595, #592, #580) and Umivo adaptations."""
from __future__ import annotations

import base64
import json
import threading
from pathlib import Path

import pytest

from fake_providers import FakeChat
from fakes import FakeResponses, say
from repl_driver import wait_until
from test_server import Client
from umivo import cli, export, server, session, usercommands


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"], ids=["utf8", "utf8-bom"])
def test_shared_skills_metadata_bom_long_comment_and_cloud_guard(tmp_path, isolated_home, monkeypatch, capsys, encoding):
    skill = Path.home() / ".agents" / "skills" / "digest" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    description = "Compare the release notes with the changelog."
    skill.write_text(
        f'---\n#{" " * 8000}\nname: release-digest\ndescription: "{description}"\n---\n# Draft a release digest\n',
        encoding=encoding,
    )
    monkeypatch.chdir(tmp_path)
    assert cli.main(["skills"]) == 0
    listed, path, *_ = capsys.readouterr().out.splitlines()
    assert listed.split(maxsplit=1) == ["release-digest", description]
    assert Path(path.strip()) == skill

    # Cloud mode must NOT discover host-level ~/.agents/skills
    monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
    assert all(s["name"] != "release-digest" for s in session.skills(tmp_path, project=False))


@pytest.mark.parametrize(("trusted", "selected"), [(False, "shared"), (False, "personal"), (True, "project")])
def test_skills_resolution_priority_and_indented_separator(tmp_path, isolated_home, monkeypatch, capsys, trusted, selected):
    roots = {"shared": Path.home() / ".agents" / "skills", "personal": isolated_home / "skills",
             "project": tmp_path / ".agents" / "skills"}
    descriptions = {"shared": "Use the shared rules", "personal": "Use personal rules",
                    "project": 'Label project results as "ready"'}
    for source, root in roots.items():
        if source == "personal" and selected == "shared":
            continue
        skill = root / "format-report" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\ndescription: {descriptions[source]}\n---\n# {source} report rules\n", encoding="utf-8")

    session.set_trust(tmp_path, trusted)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["skills"]) == 0
    output = capsys.readouterr().out
    listed, path, *_ = output.splitlines()
    assert listed.split(maxsplit=1) == ["format-report", descriptions[selected]]
    assert Path(path.strip()) == roots[selected] / "format-report" / "SKILL.md"

    # Indented --- inside a multiline description must not end front matter prematurely
    indented = isolated_home / "skills" / "verify-release" / "SKILL.md"
    indented.parent.mkdir(parents=True)
    indented.write_text("---\ndescription: >-\n  Verify signature.\n  ---\n  Check manifest.\n---\n# Body\n",
                        encoding="utf-8")
    meta = session.front_matter(indented.read_text(encoding="utf-8"))
    assert meta["description"] == "Verify signature. --- Check manifest."

    # Malformed huge file without closing --- stops at FRONT_MATTER_MAX_CHARS
    huge = ("---\ndescription: ok\n" + ("# pad\n" * 20_000) + "name: never-reached\n")
    meta_huge = session.front_matter(iter(huge.splitlines(keepends=True)))
    assert meta_huge.get("description") == "ok" and "name" not in meta_huge


def test_inline_skill_injection_web_queue_attachments_ssh_fallback_and_cap(tmp_path, isolated_home, monkeypatch):
    # 1. SSH remote skill keeps the "read ... first" fallback instead of local Path().open()
    remote_cwd = Path("devbox:/srv/app")
    with monkeypatch.context() as mp:
        mp.setattr(session, "skills", lambda cwd, project=True, remote=None: [
            {"name": "remote-deploy", "description": "Remote deploy", "path": "/srv/app/.agents/skills/remote-deploy/SKILL.md",
             "model_invocation": True}
        ])
        remote_expanded = usercommands.expand(remote_cwd, "/remote-deploy prod", project=True)
    assert remote_expanded is not None
    assert "read /srv/app/.agents/skills/remote-deploy/SKILL.md first" in remote_expanded
    assert remote_expanded.endswith("prod")

    # 2. Local skill body cap prevents unbounded expansion
    huge_skill = isolated_home / "skills" / "huge" / "SKILL.md"
    huge_skill.parent.mkdir(parents=True)
    huge_skill.write_text("---\ndescription: huge\n---\n" + ("A" * (usercommands.SKILL_BODY_MAX + 5000)), encoding="utf-8")
    capped = usercommands.expand(tmp_path, "/huge go", project=False)
    assert capped is not None and "…[truncated; full file:" in capped
    assert export.without_skills(capped) == "/huge go"

    # 3. Web failed turn returns queued skill invocation stripped of <invoked_skill> + attachment intact
    skill = isolated_home / "skills" / "review-cut" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\ndescription: Review a release candidate\n---\nCompare with checklist.\n", encoding="utf-8")
    release = threading.Event()

    def reject(_request):
        assert release.wait(10)
        return "error", 400, {"error": {"type": "invalid_request_error", "message": "Invalid request"}}

    client = Client(tmp_path / "proj")
    srv = FakeChat([reject])
    try:
        session.save_setting("provider", "openai-chat")
        session.save_setting("api_base", srv.url)
        session.set_trust(client.hub.cwd, True)
        sid, seen = client.request("/api/sessions", {})[1]["id"], []
        at = f"/api/sessions/{sid}"
        client.events(sid, seen)
        assert client.request(at + "/message", {"text": "Start release"}) == (200, {"result": "started"})
        wait_until(lambda: srv.requests, what="provider to receive active turn")

        invocation = "/review-cut v2"
        data = base64.b64encode(b"\x89PNG\r\n\x1a\ncomparison").decode()
        body = {"mode": "queue", "text": invocation, "images": [{"name": "compare.png", "data": data}]}
        assert client.request(at + "/message", body) == (200, {"result": "queued"})
        state = client.request(at)[1]["state"]
        assert [entry["text"] for entry in state["queued_messages"]] == [invocation]
        release.set()
        wait_until(lambda: any(e["type"] == "idle" for e in seen), what="failed turn to end")

        returned = next(e for e in seen if e["type"] == "returned")
        assert returned["texts"] == [invocation]
        assert [(img["name"], img["data"]) for img in returned["images"]] == [("compare.png", data)]
    finally:
        release.set()
        srv.close()
        client.close()


def test_copy_path_fields_respect_transcript_existence_and_hide_in_cloud_mode(tmp_path, isolated_home, monkeypatch):
    client = Client(tmp_path / "proj")
    srv = FakeResponses([[say("ok")]])
    try:
        session.save_setting("api_base", srv.url)
        session.set_trust(client.hub.cwd, True)
        sid = client.request("/api/sessions", {})[1]["id"]
        sdir = session.sessions_dir() / sid
        assert not (sdir / "transcript.json").exists()

        # Before first turn: session_folder_path is exposed locally
        st = client.request(f"/api/sessions/{sid}")[1]["state"]
        assert st.get("session_folder_path") == str(sdir.absolute())
        assert "transcript_path" not in st

        # After first turn: transcript_path is exposed locally
        seen = []
        client.events(sid, seen)
        assert client.request(f"/api/sessions/{sid}/message", {"text": "hi"}) == (200, {"result": "started"})
        wait_until(lambda: any(e["type"] == "idle" for e in seen), what="turn to finish")
        st2 = client.request(f"/api/sessions/{sid}")[1]["state"]
        assert st2.get("transcript_path") == str((sdir / "transcript.json").absolute())
        assert "session_folder_path" not in st2

        # In Cloud mode: NEITHER path is exposed in state or overview rows
        monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
        st_cloud = client.request(f"/api/sessions/{sid}")[1]["state"]
        assert "transcript_path" not in st_cloud and "session_folder_path" not in st_cloud
        ov_cloud = client.request("/api/state")[1]
        for row in ov_cloud["sessions"]:
            assert "transcript_path" not in row and "session_folder_path" not in row
    finally:
        srv.close()
        client.close()


def test_block_a_browser_pagination_copy_path_cloud_guard_and_shared_skills(tmp_path, isolated_home, chrome_binary):
    import test_web_e2e as e2e

    proj = (tmp_path / "proj-a").resolve()
    proj.mkdir()
    session.set_trust(proj, True)
    # Create shared + project skills (#594)
    shared = Path.home() / ".agents" / "skills" / "shared-check" / "SKILL.md"
    shared.parent.mkdir(parents=True)
    shared.write_text("---\ndescription: Shared personal skill\n---\nBody\n", encoding="utf-8")
    local_skill = proj / ".agents" / "skills" / "proj-check" / "SKILL.md"
    local_skill.parent.mkdir(parents=True)
    local_skill.write_text("---\ndescription: Project skill\n---\nBody\n", encoding="utf-8")

    # Create MAX_LISTED + 2 sessions in proj-a (#465)
    total = server.MAX_LISTED + 2
    first_dir = None
    for i in range(total):
        d = session.create(proj, interactive=True)
        session.set_title(d, f"Task {i:02d}")
        (d / "messages.json").write_text(json.dumps([{"items": 0, "commit": None, "text": f"Task {i:02d}", "time": 1000.0 + i}]))
        if i == total - 1:
            first_dir = d

    srv = FakeResponses([])
    httpd, hub = server.make_server(proj, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    session.save_setting("api_base", srv.url)
    page = e2e.CDPPage(chrome_binary)
    try:
        page.call("Page.addScriptToEvaluateOnNewDocument", {
            "source": "window.__copied = []; Object.defineProperty(navigator, 'clipboard', "
                      "{value: {writeText: async (t) => { window.__copied.push(t); }}, configurable: true});",
        })
        page.navigate(server.address(httpd, hub))
        page.wait_for("typeof view !== 'undefined' && Boolean(view.overview)")
        page.set_viewport(1280, 900)

        # 1. #465 Sidebar pagination (+10 at a time + .more-line .fewer + server listed cap)
        box = "document.querySelector('#projects .proj')"
        assert page.eval(f"{box}.querySelectorAll('.row').length") == 6
        assert page.eval("view.overview.listed") == server.MAX_LISTED
        assert page.eval(f"{box}.querySelector('.more-line')") is None
        for expected in range(16, server.MAX_LISTED, 10):
            page.eval(f"{box}.querySelector('.all').click()")
            page.wait_for(f"{box}.querySelectorAll('.row').length === {expected}")
            assert page.eval(f"Boolean({box}.querySelector('.more-line .fewer'))")
        assert page.eval("view.overview.projects[0].sessions.length") == server.MAX_LISTED
        # Next step crosses MAX_LISTED and asks server for all sessions
        page.eval(f"{box}.querySelector('.all').click()")
        page.wait_for(f"{box}.querySelectorAll('.row').length === {total}")
        assert page.eval("view.overview.projects[0].sessions.length") == total
        # Collapse back to 6 via Show fewer button
        page.eval(f"{box}.querySelector('.all').click()")
        page.wait_for(f"{box}.querySelectorAll('.row').length === 6")

        # 2. #592 Copy session folder path locally, hidden in Cloud mode
        assert first_dir is not None
        page.eval(f"document.querySelector('[data-menu=\"session:{first_dir.name}\"]').click()")
        page.wait_for("Boolean(document.querySelector('.pop'))")
        copy_btn = ("[...document.querySelectorAll('.pop button')].find("
                    "b => b.textContent.includes('Copy session folder path') || b.textContent.includes('Копировать путь к папке сессии'))")
        assert page.eval(f"Boolean({copy_btn})")
        page.eval(f"{copy_btn}.click()")
        page.wait_for("window.__copied.length === 1")
        assert page.eval("window.__copied[0]") == str(first_dir.absolute())

        # Simulate Cloud mode on frontend: copy path menu item MUST be hidden
        page.eval("window.umivoCloud = true")
        page.eval(f"document.querySelector('[data-menu=\"session:{first_dir.name}\"]').click()")
        page.wait_for("Boolean(document.querySelector('.pop'))")
        assert not page.eval(f"Boolean({copy_btn})")
        page.eval("document.querySelector('.pop')?.remove(); window.umivoCloud = false;")

        # 3. #594 Settings -> Skills renders both shared personal skills and project skills
        page.eval("void openSettings('skills')")
        page.wait_for("dialog.open && dialog.textContent.includes('shared-check') && dialog.textContent.includes('proj-check')")
        dialog_text = page.eval("dialog.textContent")
        assert "Shared personal skills (read-only)" in dialog_text or "Общие личные навыки (только чтение)" in dialog_text
        assert not page.exceptions, page.exceptions
    finally:
        page.close()
        httpd.shutdown()
        httpd.server_close()
        srv.close()
