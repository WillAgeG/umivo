"""Offline checks for the live harness comparison."""
from pathlib import Path
import subprocess
import sys


def test_balanced_schedule_and_conditions(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/benchmark"))
    import freehand_study as study
    from compare_harness import study_config

    jobs = list(study.schedule(["one", "two"], ["x", "y"], "ABCD", 2))
    assert len(jobs) == len(set(jobs)) == 32
    assert [job[1] for job in jobs[:4]] == ["A", "B", "B", "C"]
    a, b, c, d, e = map(study_config, "ABCDE")
    assert a["tool_output_max_chars"] == 12000
    assert a["bash_output_filter"] and a["post_edit_diagnostics"]
    assert b["tool_output_max_chars"] == c["tool_output_max_chars"] == 40000
    assert not b["bash_output_filter"] and not b["post_edit_diagnostics"]
    assert {k for k in b if b[k] != c[k]} == {"browser", "image_generation", "web_search", "file_edit"}
    assert e == d and "tool_output_max_chars" not in d


def test_noise_receipt_requires_execution(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/benchmark"))
    from compare_harness import setup

    setup(tmp_path, "noise")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    log = subprocess.check_output([sys.executable, "trace.py"], cwd=tmp_path, text=True)
    assert 12000 < len(log) < 40000
    assert "FAILED " + (tmp_path / "expected").read_text().split()[1] in log


def test_challenge_fixtures(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/benchmark"))
    from freehand_study import CHALLENGE
    from compare_harness import CODE_TASKS, PROMPTS, setup

    assert len(set(CHALLENGE)) == 8
    assert set(CHALLENGE) <= PROMPTS.keys()
    for task in ("pointer", "quota", "fresh", "streamcsv"):
        work = tmp_path / task
        work.mkdir()
        assert setup(work, task) == "PASS " + task
        _, target, seed, public, hidden = CODE_TASKS[task]
        assert (work / target).read_text() == seed
        assert (work / "check.py").read_text() == public
        compile(hidden, task, "exec")
        result = subprocess.run([sys.executable, "check.py"], cwd=work, capture_output=True)
        assert result.returncode and b"SyntaxError" not in result.stderr


def test_challenge_cli_opencode(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/benchmark"))
    import freehand_study as study
    from umivo import umivo_cloud

    src = Path(__file__).resolve().parents[1] / "src"
    jobs = []
    monkeypatch.setattr(sys, "argv", [
        "study", "--challenge", "--variants", "E", "v2", "--upstream", str(tmp_path),
        "--baseline", str(src), "--output", str(tmp_path / "out.jsonl"), "--v2-binary", sys.executable,
    ])
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "opencode v2.5.1\n")
    monkeypatch.setattr(umivo_cloud, "api_key", lambda: "fake")
    monkeypatch.setattr(study.bench, "run", lambda args, name, task, idx, key: jobs.append((args.model, name, task)))
    study.main()
    assert len(set(jobs)) == len(jobs) == 48
