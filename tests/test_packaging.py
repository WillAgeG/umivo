"""Release plumbing: one version everywhere, and `umivo update` picks the tool that installed Umivo."""
from __future__ import annotations

import json
import os
import runpy
import shlex
import sys
from pathlib import Path

import pytest

import umivo
from umivo import acp_mcp, cli, mcp, session
from umivo.runtime import agent
from test_mcp import STDIO_SERVER


def test_runtime_and_desktop_versions_match_the_package():
    assert agent.VERSION == umivo.__version__
    desktop = Path(__file__).resolve().parents[1] / "desktop"
    package = json.loads((desktop / "package.json").read_text())
    lock = json.loads((desktop / "package-lock.json").read_text())
    assert package["version"] == umivo.__version__
    assert lock["version"] == umivo.__version__
    assert lock["packages"][""]["version"] == umivo.__version__


DEBIAN_CA = "/etc/ssl/certs/ca-certificates.crt"


@pytest.mark.parametrize("platform,present,defaults_exist,overrides,expected_file", [
    ("darwin", {"/etc/ssl/cert.pem"}, True, {}, "/etc/ssl/cert.pem"),
    ("darwin", {"/etc/ssl/cert.pem"}, True, {"SSL_CERT_FILE": "/custom/roots.pem"}, "/custom/roots.pem"),
    ("darwin", {"/etc/ssl/cert.pem"}, True, {"SSL_CERT_DIR": "/custom/roots"}, None),
    ("darwin", set(), True, {}, None),
    # #277: the AppImage's OpenSSL looks under /usr/lib/ssl, which Arch-based systems such as Omarchy lack.
    ("linux", {"/etc/ssl/cert.pem"}, False, {}, "/etc/ssl/cert.pem"),
    ("linux", {DEBIAN_CA, "/etc/ssl/cert.pem"}, False, {}, DEBIAN_CA),
    ("linux", {"/etc/ssl/cert.pem"}, True, {}, None),
    ("linux", {"/etc/ssl/cert.pem"}, False, {"SSL_CERT_FILE": "/custom/roots.pem"}, "/custom/roots.pem"),
    ("linux", {"/etc/ssl/cert.pem"}, False, {"SSL_CERT_DIR": "/custom/roots"}, None),
    ("linux", set(), False, {}, None),
    ("win32", {"/etc/ssl/cert.pem"}, False, {}, None),
])
def test_desktop_cli_ca_bundle(monkeypatch, platform, present, defaults_exist, overrides, expected_file):
    import ssl
    entry = Path(__file__).resolve().parents[1] / "desktop" / "bundle_entry.py"
    isfile = os.path.isfile
    known = {"/etc/ssl/cert.pem", DEBIAN_CA}
    monkeypatch.setattr(os.path, "isfile", lambda p: p in present if p in known else isfile(p))
    found = "/usr/lib/ssl/cert.pem" if defaults_exist else None
    monkeypatch.setattr(ssl, "get_default_verify_paths", lambda: ssl.DefaultVerifyPaths(
        found, found and "/usr/lib/ssl/certs", "SSL_CERT_FILE", "/usr/lib/ssl/cert.pem", "SSL_CERT_DIR",
        "/usr/lib/ssl/certs"))
    monkeypatch.setattr(os, "environ", dict(overrides))
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "argv", ["umivo", "models"])

    def check_cli_environment():
        assert os.environ.get("SSL_CERT_FILE") == expected_file
        assert os.environ.get("SSL_CERT_DIR") == overrides.get("SSL_CERT_DIR")
        return 0

    monkeypatch.setattr(cli, "main", check_cli_environment)
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(str(entry), run_name="__main__")
    assert exit_info.value.code == 0


@pytest.fixture
def frozen_cli(tmp_path, monkeypatch):
    """Stand in for the desktop app's bundled CLI: sys.frozen set and sys.executable an executable that takes
    Umivo's arguments through desktop/bundle_entry.py, as the PyInstaller binary does. Returns this Python, for the
    MCP servers themselves."""
    if os.name != "posix":
        pytest.skip("POSIX launcher")
    entry = Path(__file__).resolve().parents[1] / "desktop" / "bundle_entry.py"
    launcher = tmp_path / "umivo-bundle"
    launcher.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(entry))} \"$@\"\n")
    launcher.chmod(0o755)
    python = sys.executable
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(launcher))
    (tmp_path / "server.py").write_text(STDIO_SERVER)
    return python


def test_the_bundled_cli_starts_a_persistent_mcp_server(frozen_cli, tmp_path, capsys):
    assert cli.main(["mcp", "add", "fake", "--persistent", "--", frozen_cli, str(tmp_path / "server.py")]) == 0
    capsys.readouterr()
    sock = mcp._socket_path("fake", session.load_settings()["mcp_servers"]["fake"])
    try:
        assert cli.main(["mcp", "call", "fake", "echo", '{"text": "hi"}', "--timeout", "10"]) == 0
        assert capsys.readouterr().out.startswith("hi | ")
    finally:
        if sock.exists():
            try:
                mcp._sock_call(sock, {"op": "stop"}, timeout=2.0)
            except Exception:
                pass


def test_the_bundled_cli_runs_acp_session_mcp_servers(frozen_cli, tmp_path):
    spec = {"name": "host", "command": frozen_cli, "args": [str(tmp_path / "server.py")], "env": []}
    broker = acp_mcp.Broker(tmp_path, acp_mcp.validate([spec], tmp_path))
    try:
        client = mcp.open_client("host", acp_mcp.servers(session.load_settings(), tmp_path)["host"], 10)
        assert [tool["name"] for tool in client.tools()] == ["echo", "fail"]
    finally:
        broker.close()


def test_the_bundled_cli_tells_the_model_a_command_that_reaches_its_mcp_servers(frozen_cli, tmp_path, capsys):
    import subprocess
    assert cli.main(["mcp", "add", "fake", "--", frozen_cli, str(tmp_path / "server.py")]) == 0
    capsys.readouterr()
    command = session.own_command() + " mcp"
    assert f"`{command} call <server> <tool> '<JSON arguments>'`" in session.context_block(tmp_path)
    # as the model would from bash: the binary is Umivo itself, and it refuses the `-m umivo` of a Python
    done = subprocess.run(command + """ call fake echo '{"text": "hi"}' --timeout 10""", shell=True, cwd=tmp_path,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.startswith("hi | "), done.stderr


def test_update_uses_the_installer(tmp_path):
    pkg = tmp_path / "lib" / "python3.12" / "site-packages" / "umivo" / "__init__.py"
    pkg.parent.mkdir(parents=True)
    pip = [sys.executable, "-m", "pip", "install", "--upgrade", "--force-reinstall"]
    assert cli.update_command(tmp_path, pkg) == pip + ["https://umivo.pro"]
    (tmp_path / "pipx_metadata.json").write_text("{}")
    assert cli.update_command(tmp_path, pkg) == ["pipx", "upgrade", "umivo"]
    (tmp_path / "uv-receipt.toml").write_text("")
    assert cli.update_command(tmp_path, pkg) == ["uv", "tool", "upgrade", "umivo"]
    assert cli.update_command(tmp_path, Path(umivo.__file__)) is None     # this source checkout


import subprocess

@pytest.mark.skipif(os.name == "nt", reason="POSIX install.sh test")
def test_install_sh_says_how_to_reach_umivo_when_its_directory_is_not_on_path(tmp_path):
    # uv's installer puts its directory on PATH for new shells only; "next: umivo login" in this one would fail.
    fake = tmp_path / "fake-bin"
    tools = tmp_path / "tools-bin"
    fake.mkdir()
    tools.mkdir()
    (tools / "env").write_text("export PATH=...\n", encoding="utf-8")
    uv = fake / "uv"
    uv.write_text(f'#!/bin/sh\n[ "$1 $2" = "tool dir" ] && echo "{tools}"\nexit 0\n', encoding="utf-8")
    uv.chmod(0o755)
    script = Path(__file__).resolve().parents[1] / "install.sh"
    run = lambda path: subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True,
                                      env={**os.environ, "PATH": path}).stdout
    told = run(f"{fake}:/usr/bin:/bin")
    assert f'. "{tools}/env"' in told and "not on this shell's PATH yet" in told
    assert "not on" not in run(f"{fake}:{tools}:/usr/bin:/bin")


@pytest.mark.skipif(os.name == "nt", reason="POSIX install.sh test")
def test_install_sh_builds_from_the_github_source_unless_told_otherwise(tmp_path):
    # Umivo is not on PyPI yet, so the one-line install must not ask uv for a package it cannot find there.
    fake = tmp_path / "fake-bin"
    fake.mkdir()
    log = tmp_path / "uv-args"
    uv = fake / "uv"
    uv.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n[ "$1 $2" = "tool dir" ] && echo "{tmp_path}"\nexit 0\n',
                  encoding="utf-8")
    uv.chmod(0o755)
    script = Path(__file__).resolve().parents[1] / "install.sh"
    env = {k: v for k, v in os.environ.items() if k != "UMIVO_INSTALL_SPEC"}
    run = lambda **extra: subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True, check=True,
                                         env={**env, "PATH": f"{fake}:/usr/bin:/bin", **extra})
    run()
    assert "tool install --upgrade --python 3.12 https://umivo.pro" in log.read_text(encoding="utf-8")
    log.unlink()
    run(UMIVO_INSTALL_SPEC=str(tmp_path / "checkout"))
    assert f"tool install --upgrade --python 3.12 {tmp_path / 'checkout'}" in log.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell install.ps1 test")
def test_install_ps1_builds_from_github_source_and_honors_override(tmp_path):
    from umivo.runtime import osutil
    fake = tmp_path / "fake-bin"
    fake.mkdir()
    log = tmp_path / "uv-args.txt"
    (fake / "uv.cmd").write_text(
        f'@echo off\r\necho %*>> "{log}"\r\nif "%1 %2"=="tool dir" echo {tmp_path}\r\nexit /b 0\r\n',
        encoding="utf-8",
    )
    script = Path(__file__).resolve().parents[1] / "install.ps1"
    env = {k: v for k, v in os.environ.items() if k.upper() != "UMIVO_INSTALL_SPEC"}
    path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
    env[path_key] = f"{fake};{env.get(path_key, '')}"
    shell = osutil.find_shell()
    subprocess.run([shell, "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                   env=env, capture_output=True, text=True, encoding="utf-8", check=True)
    expected_default = "tool install --upgrade --python 3.12 https://umivo.pro"
    assert expected_default in log.read_text(encoding="utf-8")
    log.unlink()
    subprocess.run([shell, "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                   env={**env, "UMIVO_INSTALL_SPEC": str(tmp_path / "checkout")},
                   capture_output=True, text=True, encoding="utf-8", check=True)
    expected_override = f"tool install --upgrade --python 3.12 {tmp_path / 'checkout'}"
    assert expected_override in log.read_text(encoding="utf-8")
