"""Unit tests for sandbox policy, validation, CLI flags, Seatbelt/bwrap compilation, and fail-closed selection."""
from __future__ import annotations

import ctypes
import json
import os
import sys

import pytest

from umivo import cli, sandbox, session
from umivo.runtime.agent import Agent
from umivo.sandbox._linux_exec import _PathBeneathAttr, _load_spec
from umivo.sandbox.backend import SandboxBackend, SandboxError
from umivo.sandbox.linux import (
    _helper_cmd, _landlock_ro_paths, _landlock_rw_paths, _spawn_with_spec, build_bwrap_argv,
)
from umivo.sandbox.macos import _sbpl_quote, build_seatbelt_profile


def test_parse_and_validate_sandbox_config():
    assert sandbox.parse_config(None) == sandbox.SandboxConfig(mode="workspace", network="full")
    assert sandbox.parse_config(False) == sandbox.SandboxConfig(mode="off", network="off")
    assert sandbox.parse_config("off") == sandbox.SandboxConfig(mode="off", network="off")
    assert sandbox.parse_config(True) == sandbox.SandboxConfig(mode="workspace", network="off")
    assert sandbox.parse_config("read-only") == sandbox.SandboxConfig(mode="read-only", network="off")

    cfg = sandbox.parse_config({
        "mode": "workspace",
        "backend": "bwrap",
        "network": "allowlist",
        "allowed_domains": ["pypi.org", "*.github.com"],
        "writable_paths": ["/tmp/extra"],
        "denied_read_paths": ["~/secrets"],
        "protect_git": False,
        "allow_env_secrets": True,
    })
    assert cfg.enabled() is True
    assert cfg.backend == "bwrap"
    assert cfg.network == "allowlist"
    assert cfg.allowed_domains == ("pypi.org", "*.github.com")
    assert cfg.protect_git is False
    assert cfg.allow_env_secrets is True

    for bad in (
        "invalid-mode",
        123,
        {"mode": "bogus"},
        {"backend": "docker"},
        {"network": "unrestricted"},
        {"unknown_key": True},
        {"allowed_domains": "pypi.org"},
        {"protect_git": "yes"},
        {"allow_env_secrets": 1},
    ):
        with pytest.raises(ValueError):
            sandbox.validate(bad)


def test_session_read_settings_rejects_invalid_sandbox_config(tmp_path, monkeypatch):
    monkeypatch.setenv("UMIVO_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"sandbox": {"mode": "typo"}}), encoding="utf-8")
    with pytest.raises(session.SettingsError, match="sandbox.mode"):
        session.read_settings()


def test_build_policy_protects_git_and_umivo_home(tmp_path):
    fh = tmp_path / "fh"
    sdir = fh / "sessions" / "s1"
    (sdir / "log" / "outputs").mkdir(parents=True)
    work = tmp_path / "repo"
    (work / ".git" / "hooks").mkdir(parents=True)
    (work / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (work / ".gitmodules").write_text("", encoding="utf-8")
    tdir = tmp_path / "tmp"
    tdir.mkdir()

    cfg = sandbox.parse_config({"mode": "workspace", "network": "off"})
    pol = sandbox.build_policy(cfg, workdir=work, session_dir=sdir, umivo_home=fh, tmpdir=tdir,
                               home_dir=tmp_path, platform_name="darwin")
    assert work.resolve() in pol.writable_paths
    assert tdir.resolve() in pol.writable_paths
    assert (work / ".git" / "hooks").resolve() in pol.readonly_paths
    assert (work / ".git" / "config").resolve() in pol.readonly_paths
    assert (work / ".gitmodules").resolve() in pol.readonly_paths
    assert (sdir / "config.json").resolve() in pol.readonly_paths
    assert (sdir / ".state").resolve() in pol.readonly_paths
    assert fh.resolve() in pol.denied_read_paths
    assert (tmp_path / ".ssh").resolve() in pol.denied_read_paths
    assert (tmp_path / "Library" / "Keychains").resolve() in pol.denied_read_paths

    ro_cfg = sandbox.parse_config("read-only")
    ro_pol = sandbox.build_policy(ro_cfg, workdir=work, session_dir=sdir, umivo_home=fh, tmpdir=tdir,
                                  home_dir=tmp_path, platform_name="linux")
    assert work.resolve() not in ro_pol.writable_paths
    assert tdir.resolve() in ro_pol.writable_paths


def test_build_policy_protects_git_worktree_pointer(tmp_path):
    work = tmp_path / "wt"
    work.mkdir()
    (work / ".git").write_text("gitdir: ../main/.git/worktrees/wt\n", encoding="utf-8")
    tdir = tmp_path / "tmp"
    tdir.mkdir()
    pol = sandbox.build_policy(sandbox.parse_config("workspace"), workdir=work, session_dir=None,
                               umivo_home=tmp_path / "fh", tmpdir=tdir, home_dir=tmp_path)
    assert (work / ".git").resolve() in pol.readonly_paths


def test_seatbelt_profile_generation_and_rule_order(tmp_path):
    assert _sbpl_quote('/tmp/repo "quoted"\\dir') == '"/tmp/repo \\"quoted\\"\\\\dir"'
    with pytest.raises(SandboxError):
        _sbpl_quote("/tmp/bad\npath")

    fh = tmp_path / "fh"
    sdir = fh / "sessions" / "s1"
    (sdir / "log" / "outputs").mkdir(parents=True)
    work = tmp_path / "repo"
    (work / ".git" / "hooks").mkdir(parents=True)
    tdir = tmp_path / "tmp"
    tdir.mkdir()

    pol = sandbox.build_policy(sandbox.parse_config({"mode": "workspace", "network": "allowlist",
                                                     "allowed_domains": ["github.com"]}),
                               workdir=work, session_dir=sdir, umivo_home=fh, tmpdir=tdir,
                               home_dir=tmp_path, platform_name="darwin")
    sb = build_seatbelt_profile(pol, proxy_port=45678, mcp_socket=tmp_path / "mcp.sock")
    assert "(version 1)" in sb
    assert "(deny file-write*)" in sb
    assert "(deny network*)" in sb
    assert '(allow network-outbound (remote tcp "localhost:45678"))' in sb
    # Specific protections must come AFTER broader allows (last matching rule wins in SBPL).
    assert sb.index("(deny file-write*)") < sb.index("transcript.json")
    assert sb.index("(deny file-read*") < sb.index("outputs")
    assert sb.index("transcript.json") < sb.rindex("(deny file-write*")

    # No proxy port -> no TCP allow rule.
    sb_off = build_seatbelt_profile(pol, proxy_port=None)
    assert "remote tcp" not in sb_off


def test_bwrap_argv_compilation(tmp_path):
    fh = tmp_path / "fh"
    sdir = fh / "sessions" / "s1"
    (sdir / "log" / "outputs").mkdir(parents=True)
    (sdir / "config.json").write_text("{}", encoding="utf-8")
    (sdir / ".state").mkdir()
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    netrc = tmp_path / ".netrc"
    netrc.write_text("machine example.com\n", encoding="utf-8")
    work = tmp_path / "work"
    (work / ".git" / "hooks").mkdir(parents=True)
    tdir = tmp_path / "tmp"
    tdir.mkdir()

    pol = sandbox.build_policy(sandbox.parse_config("workspace"), workdir=work, session_dir=sdir,
                               umivo_home=fh, tmpdir=tdir, home_dir=tmp_path, platform_name="linux")
    argv = build_bwrap_argv(pol, inner_argv=["/bin/bash", "-lc", "echo hi"], cwd=work, bwrap_bin="/usr/bin/bwrap")
    assert argv[0] == "/usr/bin/bwrap"
    for flag in ("--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-net"):
        assert flag in argv
    assert "--ro-bind" in argv
    assert "--bind" in argv
    # Active session directory is bind-mounted while its config.json and .state are overlaid read-only.
    sdir_str = str(sdir.resolve())
    cfg_str = str((sdir / "config.json").resolve())
    hooks_str = str((work / ".git" / "hooks").resolve())
    assert ["--bind", sdir_str, sdir_str] in [argv[i:i + 3] for i in range(len(argv) - 2)]
    assert ["--ro-bind", cfg_str, cfg_str] in [argv[i:i + 3] for i in range(len(argv) - 2)]
    assert ["--ro-bind", hooks_str, hooks_str] in [argv[i:i + 3] for i in range(len(argv) - 2)]
    assert argv[-4:] == ["--", "/bin/bash", "-lc", "echo hi"]


def test_bwrap_argv_resolves_symlinked_denied_paths(tmp_path):
    """Symlinked dotfile dirs (Stow, WSL) must mask the resolved target instead of passing a symlink to --tmpfs."""
    real_aws = tmp_path / "real_aws"
    real_aws.mkdir()
    link_aws = tmp_path / ".aws"
    try:
        link_aws.symlink_to(real_aws, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable on this platform")
    work = tmp_path / "work"
    work.mkdir()
    tdir = tmp_path / "tdir"
    tdir.mkdir()
    pol = sandbox.build_policy(sandbox.parse_config("workspace"), workdir=work, session_dir=None,
                               umivo_home=tmp_path / "fh", tmpdir=tdir, home_dir=tmp_path, platform_name="linux")
    argv = build_bwrap_argv(pol, inner_argv=["/bin/true"], cwd=work, bwrap_bin="/usr/bin/bwrap")
    assert ["--tmpfs", str(link_aws)] not in [argv[i:i + 2] for i in range(len(argv) - 1)]
    if not str(real_aws.resolve()).startswith("/tmp"):
        assert ["--tmpfs", str(real_aws.resolve())] in [argv[i:i + 2] for i in range(len(argv) - 1)]


def test_bwrap_argv_masks_denied_after_writable_and_respects_masked_readonly(tmp_path):
    """Writable binds (even $HOME as workdir) must never overmount denied_read_paths, nor re-expose masked .git."""
    work = tmp_path / "home_work"
    fh = work / ".umivo"
    sdir = fh / "sessions" / "s1"
    (sdir / "log" / "outputs").mkdir(parents=True)
    (sdir / "config.json").write_text("{}", encoding="utf-8")
    (work / ".ssh").mkdir()
    (work / ".git" / "hooks").mkdir(parents=True)
    (work / ".env").write_text("SECRET=1\n", encoding="utf-8")
    tdir = tmp_path / "tmp"
    tdir.mkdir()

    pol = sandbox.build_policy(
        sandbox.parse_config({"mode": "workspace", "denied_read_paths": [".env", ".git"]}),
        workdir=work, session_dir=sdir, umivo_home=fh, tmpdir=tdir, home_dir=work, platform_name="linux",
    )
    argv = build_bwrap_argv(pol, inner_argv=["/bin/true"], cwd=work, bwrap_bin="/usr/bin/bwrap")
    pairs = [argv[i:i + 2] for i in range(len(argv) - 1)]
    triples = [argv[i:i + 3] for i in range(len(argv) - 2)]

    idx_work = triples.index(["--bind", str(work.resolve()), str(work.resolve())])
    idx_ssh = pairs.index(["--tmpfs", str((work / ".ssh").resolve())])
    idx_fh = pairs.index(["--tmpfs", str(fh.resolve())])
    idx_env = triples.index(["--ro-bind", "/dev/null", str((work / ".env").resolve())])
    idx_git = pairs.index(["--tmpfs", str((work / ".git").resolve())])
    idx_sdir = triples.index(["--bind", str(sdir.resolve()), str(sdir.resolve())])

    assert idx_work < idx_ssh and idx_work < idx_fh and idx_work < idx_env and idx_work < idx_git
    assert idx_fh < idx_sdir
    assert ["--ro-bind", str((work / ".git" / "hooks").resolve()), str((work / ".git" / "hooks").resolve())] not in triples


def test_landlock_paths_keep_session_outputs_and_exclude_denied_inside_workdir(tmp_path):
    fh = tmp_path / "fh"
    sdir = fh / "sessions" / "s1"
    (sdir / "log" / "outputs").mkdir(parents=True)
    (sdir / "config.json").write_text("{}", encoding="utf-8")
    work = tmp_path / "repo"
    work.mkdir()
    (work / "ok.txt").write_text("ok\n", encoding="utf-8")
    (work / ".env").write_text("SECRET=1\n", encoding="utf-8")
    tdir = tmp_path / "tmp"
    tdir.mkdir()

    ro_pol = sandbox.build_policy(
        sandbox.parse_config({"mode": "read-only", "denied_read_paths": [".env"]}),
        workdir=work, session_dir=sdir, umivo_home=fh, tmpdir=tdir, home_dir=tmp_path, platform_name="linux",
    )
    ro_paths = _landlock_ro_paths(ro_pol)
    assert str((sdir / "log" / "outputs").resolve()) in ro_paths
    assert str((sdir / "config.json").resolve()) in ro_paths
    assert str((work / "ok.txt").resolve()) in ro_paths
    assert str(work.resolve()) not in ro_paths
    assert str((work / ".env").resolve()) not in ro_paths

    rw_pol = sandbox.build_policy(
        sandbox.parse_config({"mode": "workspace", "denied_read_paths": [".env"]}),
        workdir=work, session_dir=sdir, umivo_home=fh, tmpdir=tdir, home_dir=tmp_path, platform_name="linux",
    )
    rw_paths = _landlock_rw_paths(rw_pol, [])
    assert str((work / "ok.txt").resolve()) in rw_paths
    assert str(work.resolve()) not in rw_paths
    assert str((work / ".env").resolve()) not in rw_paths


def test_linux_exec_spec_fd_and_packed_struct(tmp_path):
    assert ctypes.sizeof(_PathBeneathAttr) == 12
    assert _PathBeneathAttr.allowed_access.offset == 0
    assert _PathBeneathAttr.parent_fd.offset == 8

    r_fd, w_fd = os.pipe()
    os.write(w_fd, b'{"hello":"world"}')
    os.close(w_fd)
    assert _load_spec(f"--spec-fd={r_fd}") == {"hello": "world"}
    with pytest.raises(OSError):
        os.fstat(r_fd)

    # End-to-end _spawn_with_spec with a >16 KiB command (exercises async pipe writer + --spec-fd reader).
    out = tmp_path / "out.txt"
    big_comment = "#" + ("x" * 24000) + "\necho ok-pipe-spec"
    spec = {
        "shell": "/bin/sh", "command": big_comment, "cwd": str(tmp_path),
        "proxy_unix": None, "proxy_token": "super-secret-token", "landlock": None,
    }
    captured_argv: list[str] = []

    def build_argv(spec_arg: str) -> list[str]:
        argv = _helper_cmd(spec_arg)
        captured_argv.extend(argv)
        return argv

    with open(out, "wb") as f:
        proc = _spawn_with_spec(build_argv, spec, tmp_path, dict(os.environ), f)
        rc = proc.wait(timeout=10)
        proc.close()
    assert rc == 0
    assert "ok-pipe-spec" in out.read_text(encoding="utf-8")
    assert all("super-secret-token" not in a for a in captured_argv)
    assert any(a.startswith("--spec-fd=") for a in captured_argv)


def test_select_backend_fails_closed(monkeypatch):
    class Unavailable(SandboxBackend):
        name = "fake"

        def available(self):
            return False, "not installed"

        def spawn(self, *args, **kwargs):
            raise AssertionError("should not spawn")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sandbox, "_all_backends", lambda: {"bwrap": Unavailable(), "landlock": Unavailable(),
                                                           "seatbelt": Unavailable()})
    with pytest.raises(SandboxError, match="no working sandbox backend"):
        sandbox.select_backend("auto")
    with pytest.raises(SandboxError, match="not installed"):
        sandbox.select_backend("bwrap")


def test_cli_first_message_keeps_sandbox_value_options():
    rest, first = cli.first_message(["--sandbox", "workspace", "--sandbox-network", "allowlist", "fix bug"], {"web"})
    assert first == "fix bug"
    assert rest == ["--sandbox", "workspace", "--sandbox-network", "allowlist"]


def test_agent_bash_runner_hook_and_cancel(tmp_path):
    """Agent.tool_bash delegates to bash_runner and calls close() and kill_group() cleanly."""
    sdir = tmp_path / "session"
    work = tmp_path / "work"
    work.mkdir()
    agent = Agent(sdir)
    agent.cfg["workdir"] = str(work)
    events: list[str] = []

    class FakeProc:
        def __init__(self, out):
            out.write(b"hello from sandbox\n")
            out.flush()

        def wait(self, timeout=None):
            events.append(f"wait:{timeout}")
            return 0

        def kill_group(self):
            events.append("kill_group")

        def close(self):
            events.append("close")

    def fake_runner(cmd, cwd, env, out):
        events.append(f"run:{cmd}:{cwd}")
        return FakeProc(out)

    agent.bash_runner = fake_runner
    result = agent.tool_bash({"command": "echo hi", "timeout_s": 5}, 1)
    assert "hello from sandbox" in result
    assert "[exit 0," in result
    assert events == [f"run:echo hi:{work}", "wait:5", "close"]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Seatbelt live test")
def test_macos_seatbelt_live_enforcement(tmp_path):
    fh = tmp_path / "fh"
    sdir = fh / "sessions" / "s1"
    (sdir / "log" / "outputs").mkdir(parents=True)
    (fh / "auth.json").write_text('{"token":"secret-value"}\n', encoding="utf-8")
    (sdir / "transcript.json").write_text('{"items":[]}\n', encoding="utf-8")
    (sdir / "config.json").write_text('{"workdir":"x"}\n', encoding="utf-8")
    work = tmp_path / "work"
    (work / ".git" / "hooks").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()

    sbx = sandbox.SandboxSession(sandbox.parse_config("workspace"), workdir=work, session_dir=sdir, umivo_home=fh)
    try:
        agent = Agent(sdir)
        agent.cfg["workdir"] = str(work)
        agent.bash_runner = sbx.run_command

        assert "[exit 0," in agent.tool_bash({"command": "echo ok > ok.txt && cat ok.txt"}, 1)
        assert (work / "ok.txt").read_text(encoding="utf-8").strip() == "ok"

        out_outside = agent.tool_bash({"command": f"touch {outside}/nope.txt"}, 2)
        assert "[exit 0," not in out_outside
        assert not (outside / "nope.txt").exists()

        out_auth = agent.tool_bash({"command": f"cat {fh}/auth.json"}, 3)
        assert "secret-value" not in out_auth

        out_hook = agent.tool_bash({"command": f"echo evil > {work}/.git/hooks/pre-commit"}, 4)
        assert "[exit 0," not in out_hook
        assert not (work / ".git" / "hooks" / "pre-commit").exists()

        out_tr = agent.tool_bash({"command": f"echo '{{\"items\":[1]}}' > {sdir}/transcript.json"}, 5)
        assert "[exit 0," in out_tr
        assert '"items":[1]' in (sdir / "transcript.json").read_text(encoding="utf-8")

        # .git rename bypass is blocked while normal writes inside .git/index succeed
        out_git_mv = agent.tool_bash({"command": f"mv {work}/.git {work}/.git.old"}, 6)
        assert "[exit 0," not in out_git_mv
        assert (work / ".git").is_dir()
        assert "[exit 0," in agent.tool_bash({"command": f"echo idx > {work}/.git/index"}, 7)

        # Denied read path inside workdir is also protected against overwrite
        secret_env = work / ".env"
        secret_env.write_text("SECRET=1\n", encoding="utf-8")
        sbx2 = sandbox.SandboxSession(
            sandbox.parse_config({"mode": "workspace", "denied_read_paths": [".env"]}),
            workdir=work, session_dir=sdir, umivo_home=fh,
        )
        try:
            agent.bash_runner = sbx2.run_command
            out_env_w = agent.tool_bash({"command": f"echo HACK > {secret_env}"}, 8)
            assert "[exit 0," not in out_env_w
            assert secret_env.read_text(encoding="utf-8") == "SECRET=1\n"
        finally:
            sbx2.close()
    finally:
        sbx.close()


def test_landlock_session_staging_supports_atomic_replace_and_blocks_symlink_escape(tmp_path):
    from umivo.sandbox.linux import _prepare_landlock_session, _sync_landlock_session

    fh = tmp_path / "fh"
    sdir = fh / "sessions" / "s1"
    (sdir / "log" / "outputs").mkdir(parents=True)
    (sdir / ".state").mkdir(parents=True)
    (sdir / "config.json").write_text('{"workdir":"x"}\n', encoding="utf-8")
    (sdir / "transcript.json").write_text('{"items":["before"]}\n', encoding="utf-8")
    (sdir / "log" / "outputs" / "t001_c1.txt").write_text("saved\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    pol = sandbox.build_policy(
        sandbox.parse_config({"mode": "workspace", "backend": "landlock", "network": "off"}),
        workdir=work, session_dir=sdir, umivo_home=fh, tmpdir=tmpdir,
    )

    staged = _prepare_landlock_session(pol)
    assert staged is not None
    staged_dir, before_digest = staged
    try:
        # Read-only log outputs remain reachable through $UMIVO_SESSION/log/outputs.
        assert (staged_dir / "log" / "outputs" / "t001_c1.txt").read_text(encoding="utf-8") == "saved\n"
        # Atomic tmp + os.replace inside staged_dir syncs cleanly back to real transcript.json.
        tmp_file = staged_dir / "transcript.json.tmp"
        tmp_file.write_text('{"items":["atomic"]}\n', encoding="utf-8")
        os.replace(tmp_file, staged_dir / "transcript.json")
        assert _sync_landlock_session(staged_dir, before_digest, pol.transcript_path) is True
        assert json.loads((sdir / "transcript.json").read_text(encoding="utf-8")) == {"items": ["atomic"]}
    finally:
        import shutil
        shutil.rmtree(staged_dir, ignore_errors=True)

    # Unchanged staged copy does NOT clobber a direct in-place edit on the real transcript.json.
    staged2 = _prepare_landlock_session(pol)
    assert staged2 is not None
    staged_dir2, before_digest2 = staged2
    try:
        (sdir / "transcript.json").write_text('{"items":["direct"]}\n', encoding="utf-8")
        assert _sync_landlock_session(staged_dir2, before_digest2, pol.transcript_path) is False
        assert json.loads((sdir / "transcript.json").read_text(encoding="utf-8")) == {"items": ["direct"]}

        # Symlink escape inside staged_dir is rejected via O_NOFOLLOW.
        secret = tmp_path / "host_secret.txt"
        secret.write_text("SECRET-HOST-DATA", encoding="utf-8")
        (staged_dir2 / "transcript.json").unlink()
        os.symlink(secret, staged_dir2 / "transcript.json")
        assert _sync_landlock_session(staged_dir2, before_digest2, pol.transcript_path) is False
        assert json.loads((sdir / "transcript.json").read_text(encoding="utf-8")) == {"items": ["direct"]}
    finally:
        import shutil
        shutil.rmtree(staged_dir2, ignore_errors=True)
