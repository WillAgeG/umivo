"""Comprehensive tests for out-of-the-box sandboxing, Windows OS sandbox backend,
granular permission modes (ask / default / auto / turbo), interactive approval flow, and Plan Mode.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

from umivo import control, sandbox, session
from umivo.runtime import agent as agent_mod
from umivo.runtime import permissions
from umivo.sandbox import windows as win_sbx
from test_server import Client


# ---------------------------------------------------------------------------
# 1. Command classification & 4 permission modes + Plan Mode
# ---------------------------------------------------------------------------

def test_classify_command_categories_and_inline_scripts(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()

    # Pure read-only commands
    for cmd in ("ls -la", "rg TODO src/", "git status", "git diff HEAD~1", "cat README.md", "git branch"):
        a = permissions.classify_command(cmd, cwd=ws)
        assert a.is_read_only is True, f"Expected read-only for {cmd!r}, got {a}"
        assert a.categories == ()

    # Local write inside workspace
    a_write = permissions.classify_command("echo hi > notes.txt", cwd=ws)
    assert a_write.is_read_only is False
    assert "write" in a_write.categories
    assert "outside_workspace" not in a_write.categories

    # Redirection to /dev/null is still read-only
    a_devnull = permissions.classify_command("grep foo bar.txt 2>/dev/null", cwd=ws)
    assert a_devnull.is_read_only is True

    # Network commands & inline Python/Node network exfiltration attempts
    for cmd in (
        "curl https://example.com",
        "wget -O out.html https://example.com",
        "python3 -c 'import urllib.request; print(urllib.request.urlopen(\"https://example.com\").read())'",
        "node -e 'fetch(\"https://evil.test\")'",
        "npm install lodash",
        "pip install requests",
    ):
        a = permissions.classify_command(cmd, cwd=ws)
        assert "network" in a.categories, f"Expected network category for {cmd!r}, got {a}"
        assert a.is_read_only is False

    # Git push & force push
    a_push = permissions.classify_command("git push origin main", cwd=ws)
    assert "git_remote" in a_push.categories
    assert "network" in a_push.categories
    assert a_push.grant_key == "git:push"

    # Outside workspace write
    outside_file = tmp_path / "secret.txt"
    a_out = permissions.classify_command(f"cp notes.txt {outside_file}", cwd=ws)
    assert "outside_workspace" in a_out.categories
    a_rel_out = permissions.classify_command("echo pwned > ../outside.txt", cwd=ws)
    assert "outside_workspace" in a_rel_out.categories
    a_etc = permissions.classify_command("tee /etc/hosts", cwd=ws)
    assert "outside_workspace" in a_etc.categories

    # Destructive & privilege escalation
    a_rm = permissions.classify_command("rm -rf ./build", cwd=ws)
    assert "destructive" in a_rm.categories
    assert a_rm.high_impact_destructive is True

    a_reset = permissions.classify_command("git reset --hard HEAD~2", cwd=ws)
    assert "destructive" in a_reset.categories
    assert a_reset.high_impact_destructive is True

    a_sudo = permissions.classify_command("sudo apt-get update", cwd=ws)
    assert "privilege" in a_sudo.categories


def test_evaluate_command_across_all_four_permission_modes(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()

    # 1) ask: EVERY command asks until granted in session
    d_ls = permissions.evaluate_command("ls -la", cwd=ws, permission_mode="ask")
    assert d_ls.action == "ask"
    d_ls_granted = permissions.evaluate_command(
        "ls -la", cwd=ws, permission_mode="ask", session_grants={d_ls.assessment.grant_key}
    )
    assert d_ls_granted.action == "allow"

    # 2) default: local read/write allowed; network / git push / destructive / outside / sudo ask
    assert permissions.evaluate_command("ls -la", cwd=ws, permission_mode="default").action == "allow"
    assert permissions.evaluate_command("mkdir -p src/new", cwd=ws, permission_mode="default").action == "allow"
    assert permissions.evaluate_command("pytest -q", cwd=ws, permission_mode="default").action == "allow"
    for risky in (
        "curl https://api.github.com",
        "git push origin main",
        "rm -rf ./tmp_dir",
        "cp a.txt ../escape.txt",
        "sudo ls",
        "python3 -c 'import requests; requests.get(\"https://x.io\")'",
    ):
        dec = permissions.evaluate_command(risky, cwd=ws, permission_mode="default")
        assert dec.action == "ask", f"Expected default mode to ask on {risky!r}, got {dec}"

    # 3) auto: routine network allowed in sandbox; high-risk (git push, outside, sudo, rm -rf) still asks
    assert permissions.evaluate_command("curl https://pypi.org", cwd=ws, permission_mode="auto").action == "allow"
    assert permissions.evaluate_command("rm single.tmp", cwd=ws, permission_mode="auto").action == "allow"
    for high_risk in ("git push origin main", "cp a.txt ../escape.txt", "sudo whoami", "rm -rf ./dist", "git reset --hard"):
        dec = permissions.evaluate_command(high_risk, cwd=ws, permission_mode="auto")
        assert dec.action == "ask", f"Expected auto mode to ask on high-risk {high_risk!r}, got {dec}"

    # 4) turbo: everything passes without prompts
    for cmd in ("git push origin main", "curl https://example.com", "rm -rf ./dist", "sudo ls"):
        assert permissions.evaluate_command(cmd, cwd=ws, permission_mode="turbo").action == "allow"


def test_evaluate_command_plan_mode_blocks_mutations_even_in_turbo(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()

    # Read-only commands pass in Plan Mode
    assert permissions.evaluate_command("rg foo src/", cwd=ws, permission_mode="default", plan_mode=True).action == "allow"
    assert permissions.evaluate_command("git diff", cwd=ws, permission_mode="turbo", plan_mode=True).action == "allow"

    # Mutating / network / script commands are hard-blocked in Plan Mode regardless of permission_mode
    for mut in ("echo x > file.txt", "mkdir foo", "git commit -m hi", "curl https://x.io", "python3 -c 'open(\"a\",\"w\")'"):
        for mode in ("default", "auto", "turbo"):
            dec = permissions.evaluate_command(mut, cwd=ws, permission_mode=mode, plan_mode=True)
            assert dec.action == "block_plan", f"Plan Mode must block {mut!r} in {mode}, got {dec}"
            assert "Plan Mode" in dec.message

    # In ask + Plan Mode, read-only still asks for confirmation unless granted
    assert permissions.evaluate_command("ls -la", cwd=ws, permission_mode="ask", plan_mode=True).action == "ask"


def test_permissions_closes_grammar_tool_path_and_grant_key_bypasses(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()

    # Quote-aware redirects: `=>` / HTML in search patterns stay read-only; `>& file` is a write
    for ro in ('rg "a => b" src/', 'grep "<div>hi</div>" index.html', "awk '{print $1}' a.txt",
               "git branch | sort", "sed -n '1,5p' a.txt", "docker ps"):
        a = permissions.classify_command(ro, cwd=ws)
        assert a.is_read_only is True, f"Expected read-only for {ro!r}, got {a}"
        assert permissions.evaluate_command(ro, cwd=ws, permission_mode="default", plan_mode=True).action == "allow"

    # Plan Mode & tool bypasses: perl/awk/sort/sed, `>&`, git branch create, docker compose/-H, find -okdir
    for mut in (
        "perl -e 'system(\"id\")'",
        "awk 'BEGIN{system(\"id\")}'",
        "sort -o out.txt file.txt",
        "sed '1e id' file.txt",
        "echo hi >& file.txt",
        "git branch new-feature",
        "docker compose up -d",
        "docker -H tcp://1.2.3.4:2375 run alpine",
        "ls & curl https://evil.test",
        "echo $(curl https://evil.test)",
    ):
        dec = permissions.evaluate_command(mut, cwd=ws, permission_mode="turbo", plan_mode=True)
        assert dec.action == "block_plan", f"Plan Mode must block {mut!r}, got {dec}"

    # Subshell / wrapper / git -C unwrapping preserves high-risk categories in default & auto
    for risky, expected_cat in (
        ("(git push origin main)", "git_remote"),
        ("bash -c 'git push origin main'", "git_remote"),
        ("git -C . push origin main", "git_remote"),
        ("nice -n 10 git push origin main", "git_remote"),
        ("env -u FOO curl https://evil.test", "network"),
        ("sh -c 'curl https://evil.test'", "network"),
        ("cp a.txt ./../escape.txt", "outside_workspace"),
        ("cp a.txt sub/../../escape.txt", "outside_workspace"),
        ("echo hi > /tmp/../etc/passwd", "outside_workspace"),
        ("dd if=a of=/etc/foo", "outside_workspace"),
        ("python3 /etc/script.py", "outside_workspace"),
        ("sort -o /etc/hosts file.txt", "outside_workspace"),
        ("find / -exec rm -rf {} +", "destructive"),
        ("find /etc -delete", "destructive"),
    ):
        a = permissions.classify_command(risky, cwd=ws)
        assert expected_cat in a.categories, f"Expected {expected_cat!r} for {risky!r}, got {a}"
        assert permissions.evaluate_command(risky, cwd=ws, permission_mode="default").action == "ask"
    assert permissions.classify_command("git -C . push origin main", cwd=ws).grant_key == "git:push"
    assert permissions.classify_command("find / -exec rm -rf {} +", cwd=ws).high_impact_destructive is True

    # Chained commands cannot hijack an existing single-category session grant
    assert permissions.evaluate_command(
        "git push origin main && sudo rm -rf ./build",
        cwd=ws, permission_mode="default", session_grants={"git:push"},
    ).action == "ask"
    assert permissions.evaluate_command(
        "curl https://pypi.org && rm -rf ./build",
        cwd=ws, permission_mode="auto", session_grants={"net:curl"},
    ).action == "ask"
    assert permissions.evaluate_command(
        "echo hi && ls",
        cwd=ws, permission_mode="ask", session_grants={"cmd:echo"},
    ).action == "ask"


# ---------------------------------------------------------------------------
# 2. Sandbox default-on, Plan Mode read-only escalation, Turbo opt-out
# ---------------------------------------------------------------------------

def test_sandbox_attach_defaults_plan_escalation_and_turbo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "fh"))
    monkeypatch.delenv("UMIVO_WEB_CLOUD", raising=False)
    sdir = tmp_path / "sess"
    sdir.mkdir()
    work = tmp_path / "work"
    work.mkdir()

    class StubBackend(sandbox.SandboxBackend):
        name = "stub"

        def available(self):
            return True, "stub ready"

        def spawn(self, *args, **kwargs):
            raise AssertionError("not spawned in attach test")

    monkeypatch.setattr(sandbox, "select_backend", lambda preferred="auto": StubBackend())

    # Default permission mode is turbo -> implicit sandbox disabled out-of-the-box
    ag = agent_mod.Agent(sdir)
    ag.cfg["workdir"] = str(work)
    assert sandbox.attach(ag, sdir, work) is None
    assert ag.bash_runner is None

    # Default permission_mode="default" -> workspace sandbox ON
    sbx = sandbox.attach(ag, sdir, work, permission_mode="default")
    try:
        assert sbx is not None
        assert sbx.policy.mode == "workspace"
        assert sbx.policy.network == "full"
        assert ag.bash_runner is not None
    finally:
        if sbx:
            sbx.close()

    # Plan Mode -> escalates sandbox to read-only (workdir NOT writable)
    sbx_plan = sandbox.attach(ag, sdir, work, plan_mode=True)
    try:
        assert sbx_plan is not None
        assert sbx_plan.policy.mode == "read-only"
        assert work.resolve() not in sbx_plan.policy.writable_paths
    finally:
        if sbx_plan:
            sbx_plan.close()

    # Turbo without explicit sandbox -> disables implicit sandbox
    sbx_turbo = sandbox.attach(ag, sdir, work, permission_mode="turbo", plan_mode=False)
    assert sbx_turbo is None
    assert ag.bash_runner is None

    # Inside cloud Docker container (UMIVO_WEB_CLOUD=1) -> implicit sandbox defers to outer container
    monkeypatch.setenv("UMIVO_WEB_CLOUD", "1")
    sbx_cloud = sandbox.attach(ag, sdir, work)
    assert sbx_cloud is None


# ---------------------------------------------------------------------------
# 3. Windows OS-native Sandbox Backend (ACL plan, env, registration)
# ---------------------------------------------------------------------------

def test_windows_sandbox_acl_plan_env_and_registration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert "windows" in sandbox.BACKENDS
    backends = sandbox._all_backends()
    assert "windows" in backends
    assert isinstance(backends["windows"], win_sbx.WindowsSandboxBackend)

    fh = tmp_path / "fh"
    sdir = fh / "sessions" / "s1"
    (sdir / "log" / "outputs").mkdir(parents=True)
    work = tmp_path / "repo"
    (work / ".git" / "hooks").mkdir(parents=True)
    (work / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (work / ".gitmodules").write_text("", encoding="utf-8")
    tdir = tmp_path / "tmp"
    tdir.mkdir()

    # Workspace policy: workdir & tmpdir get Low-IL write; .git/hooks, .git/config, .gitmodules stay Medium-IL
    pol_ws = sandbox.build_policy(
        sandbox.parse_config({"mode": "workspace", "backend": "windows", "network": "allowlist",
                              "allowed_domains": ["pypi.org"]}),
        workdir=work,
        session_dir=sdir,
        umivo_home=fh,
        tmpdir=tdir,
        home_dir=tmp_path,
        platform_name="win32",
    )
    plan_ws = win_sbx.build_acl_plan(pol_ws)
    assert work.resolve() in plan_ws["grant_low_il"]
    assert tdir.resolve() in plan_ws["grant_low_il"]
    assert (work / ".git" / "hooks").resolve() in plan_ws["keep_medium_il"]
    assert (work / ".git" / "config").resolve() in plan_ws["keep_medium_il"]
    assert (work / ".gitmodules").resolve() in plan_ws["keep_medium_il"]

    # Read-only (Plan Mode) policy: workdir is NOT granted Low-IL; stays Medium-IL read-only
    pol_ro = sandbox.build_policy(
        sandbox.parse_config({"mode": "read-only", "backend": "windows", "network": "off"}),
        workdir=work,
        session_dir=sdir,
        umivo_home=fh,
        tmpdir=tdir,
        home_dir=tmp_path,
        platform_name="win32",
    )
    plan_ro = win_sbx.build_acl_plan(pol_ro)
    assert work.resolve() not in plan_ro["grant_low_il"]
    assert work.resolve() in plan_ro["keep_medium_il"]
    assert tdir.resolve() in plan_ro["grant_low_il"]

    # Env wiring for network="off" vs proxy (both bare host:port and full EgressProxy URL, case-insensitive scrubbing)
    env_off = win_sbx.build_windows_env({"PATH": "C:\\Windows", "no_proxy": "*", "Temp": "C:\\Old"}, pol_ro)
    assert env_off["UMIVO_SANDBOX"] == "windows"
    assert env_off["UMIVO_SANDBOX_MODE"] == "read-only"
    assert env_off["HTTP_PROXY"] == "http://127.0.0.1:9"
    assert env_off["HTTPS_PROXY"] == "http://127.0.0.1:9"
    assert "no_proxy" not in env_off and "Temp" not in env_off

    env_proxy = win_sbx.build_windows_env(
        {"PATH": "C:\\Windows"}, pol_ws, proxy_endpoint="127.0.0.1:41234", proxy_token="tok123"
    )
    assert env_proxy["HTTP_PROXY"] == "http://fh:tok123@127.0.0.1:41234"
    assert env_proxy["HTTPS_PROXY"] == "http://fh:tok123@127.0.0.1:41234"
    assert env_proxy["ALL_PROXY"] == "socks5h://fh:tok123@127.0.0.1:41234"

    env_full_url = win_sbx.build_windows_env(
        {"PATH": "C:\\Windows"}, pol_ws, proxy_endpoint="http://fh:tok123@127.0.0.1:41234", proxy_token="tok123"
    )
    assert env_full_url["HTTP_PROXY"] == "http://fh:tok123@127.0.0.1:41234"
    assert env_full_url["ALL_PROXY"] == "socks5h://fh:tok123@127.0.0.1:41234"

    # Win32 Unicode environment block: case-insensitive sort and deduplication
    block = win_sbx._build_windows_env_block({"TEMP": "C:\\T", "Path": "C:\\old", "PATH": "C:\\new", "alpha": "1"})
    assert block == "alpha=1\0PATH=C:\\new\0TEMP=C:\\T\0\0"

    # Valid icacls /setintegritylevel syntax (never invalid `(NW)`; recursive `/T` only on dirs)
    dir_cmd = win_sbx._icacls_argv("icacls.exe", work, "L")
    assert "(NW)" not in " ".join(dir_cmd)
    assert dir_cmd == ["icacls.exe", str(work), "/setintegritylevel", "(OI)(CI)L", "/T", "/C", "/Q"]
    file_cmd = win_sbx._icacls_argv("icacls.exe", work / ".gitmodules", "M")
    assert file_cmd == ["icacls.exe", str(work / ".gitmodules"), "/setintegritylevel", "M", "/C", "/Q"]

    # Backend close() restores Medium-IL on previously Low-IL labeled paths
    applied: list[tuple[Path, str]] = []
    monkeypatch.setattr(win_sbx, "_apply_icacls_integrity", lambda p, lvl: applied.append((p, lvl)))
    backend_inst = win_sbx.WindowsSandboxBackend()
    backend_inst._labeled_paths = [work]
    backend_inst.close()
    assert applied == [(work, "M")]
    assert backend_inst._labeled_paths == []

    # Non-Windows platform reports unavailable cleanly
    if sys.platform != "win32":
        ok, detail = backends["windows"].available()
        assert ok is False
        assert "Windows" in detail

    # Platform dispatch on win32 selects Windows backend
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(win_sbx.WindowsSandboxBackend, "available", lambda self: (True, "Windows Restricted Token + Job Object"))
    chosen = sandbox.select_backend("auto")
    assert chosen.name == "windows"


# ---------------------------------------------------------------------------
# 4. End-to-end Controller + Server HTTP approval & Plan Mode lifecycle
# ---------------------------------------------------------------------------

def test_interactive_approval_flow_allow_once_session_deny_and_interrupt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "fh"))
    project = tmp_path / "project"
    project.mkdir()
    session.set_trust(project, True)
    web_client = Client(project)
    try:
        # Create a session via API with permission_mode="ask"
        status, created = web_client.request("/api/sessions", {
            "cwd": str(project),
            "permission_mode": "ask",
            "sandbox": "off",
        })
        assert status == 200, created
        sid = created["id"]
        assert created["state"]["permission_mode"] == "ask"
        ctrl = web_client.hub.controller(sid)

        def run_tool(cmd: str) -> tuple[threading.Thread, list[str]]:
            out: list[str] = []

            def _worker():
                out.append(ctrl.agent.tool_bash({"command": cmd}, 1))

            t = threading.Thread(target=_worker, daemon=True)
            t.start()
            return t, out

        def wait_pending(timeout: float = 5.0) -> dict:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if ctrl.pending_approval:
                    return dict(ctrl.pending_approval)
                time.sleep(0.02)
            raise AssertionError("Timed out waiting for pending_approval")

        # 1) Deny with note -> command does NOT execute and agent receives user rejection
        t1, out1 = run_tool("echo should-not-run")
        req1 = wait_pending()
        assert req1["command"] == "echo should-not-run"
        st, resp = web_client.request(f"/api/sessions/{sid}/approve", {
            "id": req1["id"],
            "decision": "deny",
            "note": "не нужно",
        })
        assert st == 200 and resp["ok"] is True
        t1.join(timeout=5.0)
        assert not t1.is_alive()
        assert "отклонено пользователем" in out1[0]
        assert "не нужно" in out1[0]
        assert "should-not-run" not in out1[0]

        # 2) Allow once -> executes this call, asks again next time
        t2, out2 = run_tool("echo once-ok")
        req2 = wait_pending()
        st, _ = web_client.request(f"/api/sessions/{sid}/approve", {
            "id": req2["id"],
            "decision": "allow_once",
        })
        assert st == 200
        t2.join(timeout=5.0)
        assert "once-ok" in out2[0]
        assert "[exit 0," in out2[0]

        # 3) Allow session -> executes and remembers grant_key so subsequent `echo` runs immediately
        t3, out3 = run_tool("echo session-first")
        req3 = wait_pending()
        st, _ = web_client.request(f"/api/sessions/{sid}/approve", {
            "id": req3["id"],
            "decision": "allow_session",
        })
        assert st == 200
        t3.join(timeout=5.0)
        assert "session-first" in out3[0]

        # Subsequent `echo` does NOT block for approval
        immediate = ctrl.agent.tool_bash({"command": "echo session-second"}, 4)
        assert "session-second" in immediate
        assert ctrl.pending_approval is None

        # 4) Interrupt while waiting for approval unblocks cleanly (no hang)
        t4, out4 = run_tool("pwd")
        _ = wait_pending()
        ctrl.stopping = True
        ctrl._approval_event.set()
        t4.join(timeout=5.0)
        assert not t4.is_alive()
        assert "отменена пользователем" in out4[0]
        ctrl.stopping = False
    finally:
        web_client.close()


def test_plan_mode_controller_and_approve_plan_endpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("UMIVO_HOME", str(tmp_path / "fh"))
    project = tmp_path / "project"
    project.mkdir()
    session.set_trust(project, True)
    web_client = Client(project)
    try:
        status, created = web_client.request("/api/sessions", {
            "cwd": str(project),
            "plan_mode": True,
        })
        assert status == 200, created
        sid = created["id"]
        assert created["state"]["plan_mode"] is True
        ctrl = web_client.hub.controller(sid)

        # The next turn injects a note without invalidating the prompt cache.
        ctrl.agent.load_prompt()
        assert "[PLAN MODE — READ-ONLY]" not in ctrl.agent.prompt
        ctrl.agent.sync_plan_mode()
        assert "[PLAN MODE — READ-ONLY]" in str(ctrl.agent.items[-1])
        count = len(ctrl.agent.items)
        ctrl.agent.sync_plan_mode()
        assert len(ctrl.agent.items) == count

        # Sandbox escalated to read-only (when native sandbox is available on macOS/Linux)
        if ctrl.sandbox_session is not None:
            assert ctrl.sandbox_session.policy.mode == "read-only"

        # Read-only bash succeeds; mutating bash is blocked in Plan Mode
        ro_out = ctrl.agent.tool_bash({"command": "pwd"}, 1)
        assert "[exit 0," in ro_out
        mut_out = ctrl.agent.tool_bash({"command": "echo nope > blocked.txt"}, 2)
        assert "Plan Mode" in mut_out
        assert not (project / "blocked.txt").exists()

        # Approve plan turns off plan_mode, restores workspace sandbox, and calls send()
        sent_texts: list[str] = []
        monkeypatch.setattr(ctrl, "send", lambda text, images=None: (sent_texts.append(text) or {"ok": True, "queued": False}))
        st, res = web_client.request(f"/api/sessions/{sid}/approve-plan", {"message": "Поехали!"})
        assert st == 200, res
        assert sent_texts == ["Поехали!"]
        assert ctrl.agent.cfg.get("plan_mode") is False
        ctrl.agent.load_prompt()
        assert "[PLAN MODE — READ-ONLY]" not in ctrl.agent.prompt
        if ctrl.sandbox_session is not None:
            assert ctrl.sandbox_session.policy.mode == "workspace"

        # Now local writes inside project succeed
        ok_out = ctrl.agent.tool_bash({"command": "echo allowed > ok.txt"}, 3)
        assert "[exit 0," in ok_out
        assert (project / "ok.txt").read_text(encoding="utf-8").strip() == "allowed"
    finally:
        web_client.close()


def test_approve_plan_keeps_read_only_when_send_is_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    session.set_trust(project, True)
    web_client = Client(project)
    try:
        status, created = web_client.request("/api/sessions", {"cwd": str(project), "plan_mode": True})
        assert status == 200, created
        sid = created["id"]
        ctrl = web_client.hub.controller(sid)

        def unavailable(_text):
            raise control.ControlError("No key in this fixture")

        monkeypatch.setattr(ctrl, "send", unavailable)
        failed, response = web_client.request(f"/api/sessions/{sid}/approve-plan", {})
        assert failed == 409, response
        assert ctrl.state()["plan_mode"] is True
        assert "[PLAN MODE — READ-ONLY]" not in ctrl.agent.prompt
        ctrl.agent.sync_plan_mode()
        assert "[PLAN MODE — READ-ONLY]" in str(ctrl.agent.items[-1])
        count = len(ctrl.agent.items)
        ctrl.agent.sync_plan_mode()
        assert len(ctrl.agent.items) == count
        if ctrl.sandbox_session is not None:
            assert ctrl.sandbox_session.policy.mode == "read-only"

        sent = []
        monkeypatch.setattr(ctrl, "send", lambda text: sent.append(text) or "started")
        assert web_client.request(f"/api/sessions/{sid}/approve-plan", {})[0] == 200
        assert web_client.request(f"/api/sessions/{sid}/approve-plan", {})[0] == 409
        assert len(sent) == 1
    finally:
        web_client.close()
