"""Offline tests of Umivo's actual desktop release script. Never contact the distribution service."""
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/upload-desktop-releases.py"


@pytest.fixture
def publisher():
    spec = importlib.util.spec_from_file_location("desktop_publish", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def digest(path):
    return base64.b64encode(hashlib.sha512(path.read_bytes()).digest()).decode("ascii")


@pytest.fixture
def release(tmp_path):
    exe = tmp_path / "Umivo-Setup-1.2.3.exe"
    exe.write_bytes(b"install")
    exe.with_suffix(".exe.blockmap").write_bytes(b"blocks")
    (tmp_path / "latest.yml").write_text(
        f"version: 1.2.3\nfiles:\n  - url: {exe.name}\n    sha512: {digest(exe)}\n"
        f"    size: 7\npath: {exe.name}\nsha512: {digest(exe)}\n", encoding="utf-8")
    core = tmp_path / "Umivo-Core-1.2.3.tar.gz"
    core.write_bytes(b"core")
    (tmp_path / "latest-core.json").write_text(json.dumps({
        "filename": core.name, "sha512": digest(core), "size": 4, "version": "1.2.3",
    }), encoding="utf-8")
    return exe, core


@pytest.mark.parametrize("broken", ["exe", "core", "missing", "version", "feed"])
def test_bad_input_is_rejected_before_upload(publisher, release, broken, monkeypatch):
    exe, core = release
    args = [str(SCRIPT), "--publish", "--win", str(exe), "--core", str(core)]
    if broken == "exe":
        exe.write_bytes(b"altered")  # equal length
    elif broken == "core":
        core.write_bytes(b"bad!")
    elif broken == "missing":
        exe.unlink()
    elif broken == "version":
        args.extend(["--version", "1.2.4"])
    else:
        feed = exe.with_name("latest.yml")
        feed.write_text(feed.read_text().replace(exe.name, "old.exe"), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(publisher, "load_bucket_creds", lambda: pytest.fail("unexpected bucket access"))
    with pytest.raises(ValueError):
        publisher.main()


def test_verify_only_and_publish_order(publisher, release, monkeypatch):
    exe, core = release
    events = []
    args = [str(SCRIPT), "--aws-profile", "fixture", "--win", str(exe), "--core", str(core)]
    monkeypatch.setattr(publisher, "upload_aws_cli", lambda profile, bucket, path, *a: events.append(path.name))
    monkeypatch.setattr(publisher, "publish_aws_release", lambda version, *a: events.append(version))
    monkeypatch.setattr(sys, "argv", args + ["--verify-only"])
    publisher.main()
    assert events == []
    monkeypatch.setattr(sys, "argv", args + ["--publish"])
    publisher.main()
    assert events == [exe.name, exe.name + ".blockmap", core.name, "latest.yml", "latest-core.json", "1.2.3"]


def test_failed_edge_trigger_does_not_report_success(publisher, tmp_path, monkeypatch, capsys):
    def fake_ssh(host, command, *args, **kwargs):
        if "systemctl" in command:
            assert kwargs["check"]
            raise subprocess.CalledProcessError(1, ["ssh"])

    monkeypatch.setattr(publisher, "EC2_KEY", str(tmp_path))
    monkeypatch.setattr(publisher, "_ssh", fake_ssh)
    publisher.publish_aws_release("1.2.3", None, None, None, None)
    message = capsys.readouterr().out
    assert "not confirmed" in message and "sync requested" not in message
