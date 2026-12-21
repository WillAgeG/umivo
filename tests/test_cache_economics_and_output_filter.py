"""Tests for cache economics (arXiv:2611.22238) and PACT/RTK bash output filtering."""
from __future__ import annotations

import ast
import json
import time
from pathlib import Path

from fakes import FakeResponses, call, load_runtime, make_session, say
from umivo.runtime import compaction as c, keepalive, output_filter as of, providers


def _bulky_items(n_old: int = 4, old_size: int = 12000, n_recent: int = 7, recent_size: int = 4500):
    items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "investigate issue"}]}]
    idx = 1
    for _ in range(n_old):
        items.append(call("bash", idx, command=f"cat old_{idx}.log"))
        items.append({"type": "function_call_output", "call_id": f"call_bash_{idx}", "output": f"OLD_{idx}\n" + ("A" * old_size)})
        idx += 1
    for _ in range(n_recent):
        items.append(call("bash", idx, command=f"cat new_{idx}.log"))
        items.append({"type": "function_call_output", "call_id": f"call_bash_{idx}", "output": f"NEW_{idx}\n" + ("B" * recent_size)})
        idx += 1
    return items


# ----------------------------------------------------------------------------------------------------------------- #
# 1. Cache Economics & arXiv:2611.22238 Observation Masking Guards
# ----------------------------------------------------------------------------------------------------------------- #
def test_keepalive_estimated_ttl_honors_prompt_cache_retention_and_grace():
    assert keepalive.estimated_ttl_s({"provider": "openai-responses", "model": "gpt-6-astra"}) == 300
    assert keepalive.estimated_ttl_s({
        "provider": "openai-responses", "model": "gpt-6-astra",
        "request_extra": {"prompt_cache_retention": "24h"},
    }) == 86400
    assert keepalive.estimated_ttl_s({
        "provider": "openai-chat", "model": "claude-opus-5-5", "cache_ttl": "1h",
    }) == 3600
    assert keepalive.estimated_ttl_s({
        "provider": "openai-responses", "model": "gpt-6.3-astra",
    }) == 1800
    # Destructive prefix mutation adds a 60s safety grace on top of TTL.
    assert keepalive.cache_expiry_threshold_s({"provider": "openai-responses", "model": "gpt-6-astra"}) == 360.0
    assert keepalive.cache_expiry_threshold_s({
        "provider": "openai-responses", "model": "gpt-6-astra",
        "request_extra": {"prompt_cache_retention": "24h"},
    }) == 86460.0


def test_hot_cache_never_busts_when_compaction_enabled_even_at_90_percent(tmp_path):
    """arXiv:2611.22238: under prefix caching with rolling Cache-Safe Fork compaction enabled,
    masking a warm cache at 85-95% of limit raises total cost +38..116% and MUST NOT fire."""
    h = make_session(
        tmp_path / "hot90", "http://127.0.0.1:1",
        model="claude-opus-5-5", provider="anthropic",
        context_window=200_000, compaction={"enabled": True, "threshold_tokens": 22_000},
    )
    mod = load_runtime(h)
    a = mod.Agent(h)
    a.load_config()
    a.cfg["observation_masking"] = True
    a.provider = mod._providers.get(providers.ANTHROPIC)
    a.load_prompt()
    a.items = providers.convert(_bulky_items(n_old=4, old_size=12000, n_recent=7, recent_size=4500),
                                providers.RESPONSES, providers.ANTHROPIC)
    a.meta["last_cache_warm_at"] = time.time() - 10.0  # warm cache
    a.request_ends = [4, 10]
    before = c.context_tokens(a)
    assert before >= int(22_000 * 0.85)  # ~20.5K >= 18.7K (93% of threshold!)

    # Warm cache with compaction enabled: MUST NOT bust cache!
    assert a.mask_old_observations() is False
    assert a.request_ends == [4, 10]
    assert c.OBS_MASK_MARKER not in json.dumps(a.items)

    # Just past nominal 300s (within 60s safety grace) -> STILL does not fire!
    a.meta["last_cache_warm_at"] = time.time() - 320.0
    assert a.mask_old_observations() is False

    # Genuinely expired (>360s) -> free to mask!
    a.meta["last_cache_warm_at"] = time.time() - 400.0
    assert a.mask_old_observations() is True
    assert c.OBS_MASK_MARKER in json.dumps(a.items)


def test_prompt_cache_retention_24h_protects_prefix_after_one_hour_idle(tmp_path):
    h = make_session(
        tmp_path / "ret24h", "http://127.0.0.1:1",
        model="gpt-6-astra", context_window=200_000,
        request_extra={"prompt_cache_retention": "24h"},
        compaction={"enabled": True, "threshold_tokens": 100_000},
    )
    mod = load_runtime(h)
    a = mod.Agent(h)
    a.load_config()
    a.cfg["observation_masking"] = True
    a.provider = mod._providers.get(providers.RESPONSES)
    a.load_prompt()
    a.items = _bulky_items()
    a.meta["last_cache_warm_at"] = time.time() - 3600.0  # 1h idle, still within 24h retention!
    assert a.mask_old_observations() is False

    a.meta["last_cache_warm_at"] = time.time() - 90_000.0  # >24h + grace -> expired
    assert a.mask_old_observations() is True


def test_expired_cache_skips_tiny_contexts_to_prevent_reread_backfire(tmp_path):
    """arXiv:2611.22238 behavioral effect: don't strip observations on small (<12K token) sessions."""
    h = make_session(tmp_path / "tiny", "http://127.0.0.1:1", model="deepseek-v4.1-flash-1214", context_window=128_000)
    mod = load_runtime(h)
    a = mod.Agent(h)
    a.load_config()
    a.cfg["observation_masking"] = True
    a.provider = mod._providers.get(providers.RESPONSES)
    a.load_prompt()
    # 1 bulky old output (~18K chars = 4.5K tokens) + 6 tiny recent outputs -> total ~6K tokens (<12K floor).
    a.items = _bulky_items(n_old=1, old_size=18000, n_recent=6, recent_size=400)
    assert c.context_tokens(a) < c.OBS_MASK_MIN_CONTEXT_TOKENS
    a.meta["last_cache_warm_at"] = time.time() - 1000.0
    assert a.mask_old_observations() is False


def test_uncached_endpoint_masks_under_pressure_and_disabled_compaction_cliff_guard(tmp_path):
    # 1. Endpoint proven uncached across >=2 calls -> saves 19-36% under pressure (>=70% limit).
    h = make_session(
        tmp_path / "uncached", "http://127.0.0.1:1",
        model="local-qwen", context_window=30_000,
        compaction={"enabled": True, "threshold_tokens": 25_000},
    )
    mod = load_runtime(h)
    a = mod.Agent(h)
    a.load_config()
    a.cfg["observation_masking"] = True
    a.provider = mod._providers.get(providers.CHAT)
    a.load_prompt()
    a.items = providers.convert(_bulky_items(n_old=4, old_size=12000, n_recent=7, recent_size=4000),
                                providers.RESPONSES, providers.CHAT)
    a.meta["model_calls"] = 3
    a.meta["cached_tokens"] = 0
    a.meta["cache_write_tokens"] = 0
    a.meta["last_cache_warm_at"] = time.time() - 5.0
    assert a.mask_old_observations() is True
    records = [json.loads(line) for line in (a.log_dir / "journal.jsonl").read_text().splitlines()]
    assert any(r.get("kind") == "observation_mask" and r.get("reason") == "uncached_pressure" for r in records)

    # 2. Warm cached endpoint with compaction disabled: only fires at >=92% cliff AND >=50% reclaim!
    h2 = make_session(
        tmp_path / "cliff", "http://127.0.0.1:1",
        model="gpt-6-astra", context_window=46_384,  # limit = 46384 - 16384 = 30000
        compaction={"enabled": False, "reserve_tokens": 16384},
    )
    mod2 = load_runtime(h2)
    b = mod2.Agent(h2)
    b.load_config()
    b.cfg["observation_masking"] = True
    b.provider = mod2._providers.get(providers.RESPONSES)
    b.load_prompt()
    # Huge early logs (~78K chars = ~19.5K tokens) + recent tail covering >=8K tokens (~36K chars = ~9K tokens)
    # -> ~29K / 30K (96.7%) with >65% reclaimable!
    b.items = _bulky_items(n_old=6, old_size=13000, n_recent=6, recent_size=6000)
    b.meta["last_cache_warm_at"] = time.time() - 5.0
    assert b.mask_old_observations() is True
    recs2 = [json.loads(line) for line in (b.log_dir / "journal.jsonl").read_text().splitlines()]
    assert any(r.get("kind") == "observation_mask" and r.get("reason") == "context_cliff" for r in recs2)


def test_strict_prefix_protects_encrypted_reasoning_even_beyond_last_12_items(tmp_path):
    """Encrypted reasoning buried >12 items back (e.g. behind parallel tool calls) must still block masking."""
    h = make_session(
        tmp_path / "strict_deep", "http://127.0.0.1:1",
        model="gpt-6.3-astra", context_window=272_000,
    )
    mod = load_runtime(h)
    a = mod.Agent(h)
    a.load_config()
    a.cfg["observation_masking"] = True
    a.provider = mod._providers.get(providers.RESPONSES)
    a.load_prompt()
    items = _bulky_items(n_old=4, old_size=12000, n_recent=0)
    # Place encrypted reasoning BEFORE 8 parallel tool calls (= 16 items after it, well beyond items[-12:]).
    items.append({"type": "reasoning", "summary": [], "encrypted_content": "enc-deep-blob"})
    for j in range(10, 18):
        items.append(call("bash", j, command=f"echo {j}"))
        items.append({"type": "function_call_output", "call_id": f"call_bash_{j}", "output": "Z" * 2000})
    a.items = items
    a.meta["last_cache_warm_at"] = time.time() - 7200.0
    assert a.mask_old_observations() is False


def test_chat_mark_anthropic_cache_honors_ttl_and_prior_turn_breakpoint():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "turn 1"},
        {"role": "assistant", "content": "calling", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "tool out 1"},
        {"role": "user", "content": "[harness] turn 1 status"},
        {"role": "assistant", "content": "calling 2", "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c2", "content": "tool out 2"},
        {"role": "user", "content": "[harness] turn 2 status"},
    ]
    ctl = {"type": "ephemeral", "ttl": "1h"}
    marked = providers._chat_mark_anthropic_cache(msgs, cache_control=ctl, request_ends=[5])
    # Breakpoints at: 0 (system), 4 (prior turn end), 7 (tail). Tool messages remain plain strings!
    assert marked[0]["content"][0]["cache_control"] == ctl
    assert marked[4]["content"][0]["cache_control"] == ctl
    assert marked[7]["content"][0]["cache_control"] == ctl
    assert marked[3]["content"] == "tool out 1"
    assert marked[6]["content"] == "tool out 2"
    cc_count = sum(
        1 for m in marked if isinstance(m.get("content"), list)
        for b in m["content"] if isinstance(b, dict) and "cache_control" in b
    )
    assert cc_count == 3


# ----------------------------------------------------------------------------------------------------------------- #
# 2. PACT / RTK Bash Output Filter
# ----------------------------------------------------------------------------------------------------------------- #
def test_output_filter_is_python39_stdlib_only():
    path = Path(__file__).parents[1] / "src" / "umivo" / "runtime" / "output_filter.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    # No 3.10+ match/case syntax.
    assert not any(type(node).__name__ == "Match" for node in ast.walk(tree))
    # Only stdlib imports.
    allowed = {"__future__", "re", "shlex", "collections", "typing"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in allowed
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] in allowed


def test_output_filter_terminal_hygiene_ansi_and_progress_bars():
    raw = "\x1b[32mDownloading\x1b[0m\n" + "".join(f"  {i}% [====>   ]\r" for i in range(100)) + "100% [========] done\n"
    shown, stats = of.filter_bash_output("curl -O https://example.com/file", raw, exit_code=0, full_path="/tmp/t.txt")
    assert "\x1b" not in shown and "\r" not in shown
    assert "100% [========] done" in shown
    assert "50% [====>" not in shown
    assert stats["saved_chars"] > 1000
    assert stats["applied"] is False  # pure hygiene: no noisy footer needed


def test_output_filter_pytest_preserves_failures_and_collapses_passes():
    passing = "\n".join(f"tests/test_big.py::test_case_{i:03d} PASSED [{i:3d}%]" for i in range(1, 81))
    failure_block = (
        "=================================== FAILURES ===================================\n"
        "_______________________________ test_broken_auth _______________________________\n"
        "E   AssertionError: expected 200 got 403\n"
        "=========================== short test summary info ============================\n"
        "FAILED tests/test_big.py::test_broken_auth - AssertionError\n"
        "========================= 1 failed, 80 passed in 4.2s ==========================\n"
    )
    raw = "============================= test session starts ==============================\n" + passing + "\n" + failure_block
    shown, stats = of.filter_bash_output(".venv/bin/pytest -v tests/", raw, exit_code=1, full_path="/sess/log/outputs/t001_c1.txt")
    assert stats["applied"] is True
    assert stats["family"] == "pytest"
    assert stats["saved_chars"] > 3000
    assert "80 passing/skipped test lines omitted" in shown
    assert "AssertionError: expected 200 got 403" in shown
    assert "FAILED tests/test_big.py::test_broken_auth" in shown
    assert "full output: /sess/log/outputs/t001_c1.txt" in shown
    # Compaction's path extractor recognizes our PACT footer automatically!
    assert c._extract_full_output_path(shown) == "/sess/log/outputs/t001_c1.txt"


def test_output_filter_cargo_collapses_compiling_and_ok_tests_keeps_errors():
    compiling = "\n".join(f"   Compiling crate_{i:02d} v0.1.{i} (/src/crate_{i})" for i in range(30))
    ok_tests = "\n".join(f"test module::case_{i:02d} ... ok" for i in range(45))
    err = (
        "test module::failing_case ... FAILED\n"
        "failures:\n"
        "---- module::failing_case stdout ----\n"
        "thread 'module::failing_case' panicked at src/lib.rs:42:5: boom\n"
        "test result: FAILED. 45 passed; 1 failed; 0 ignored\n"
    )
    raw = compiling + "\nRunning unittests src/lib.rs\n" + ok_tests + "\n" + err
    shown, stats = of.filter_bash_output("cd services/umivo-api && cargo test", raw, exit_code=101, full_path="/out/t002_c1.txt")
    assert stats["applied"] is True and stats["family"] == "cargo"
    assert "30 compile/fetch progress lines omitted" in shown
    assert "45 passing tests omitted" in shown
    assert "panicked at src/lib.rs:42:5: boom" in shown
    assert "test result: FAILED" in shown


def test_output_filter_respects_caller_pipes_and_short_outputs():
    passing = "\n".join(f"tests/test_big.py::test_case_{i:03d} PASSED [{i:3d}%]" for i in range(1, 81))
    # Caller piped to grep -> command-specific filter MUST NOT run.
    assert of.detect_command_family("pytest -v | grep PASSED") is None
    shown, stats = of.filter_bash_output("pytest -v | grep PASSED", passing, exit_code=0, full_path="/out/x.txt")
    assert stats["applied"] is False
    assert shown == passing

    # Short normal command -> untouched verbatim, no footer.
    short = "hello world\nline 2\n"
    shown2, stats2 = of.filter_bash_output("echo hi", short, exit_code=0, full_path="/out/y.txt")
    assert shown2 == short and stats2["applied"] is False and stats2["cleaned"] is False


def test_output_filter_pkg_docker_git_go_and_repeated_lines():
    # pip install
    pip_raw = "\n".join(f"Collecting pkg-{i}==1.0.{i}\n  Downloading pkg_{i}-1.0.{i}.whl (42 kB)" for i in range(25)) + "\nSuccessfully installed pkg-0..24\n"
    pip_out, pip_st = of.filter_bash_output("pip install -r req.txt", pip_raw, exit_code=0, full_path="/o/p.txt")
    assert pip_st["applied"] and pip_st["family"] == "pkg_install" and "Successfully installed" in pip_out

    # docker build (>1500 chars with realistic BuildKit CACHED + sha256 + layer transfer noise)
    dk_raw = (
        "\n".join(
            f"#{i} [builder {i}/40] RUN echo step {i}\n"
            f"#{i} sha256:{i:064x}\n"
            f"#{i} CACHED\n"
            f"#{i} DONE 0.0s"
            for i in range(1, 35)
        )
        + "\n#35 naming to docker.io/library/app:latest done\n"
    )
    dk_out, dk_st = of.filter_bash_output("docker build -t app .", dk_raw, exit_code=0, full_path="/o/d.txt")
    assert dk_st["applied"] and dk_st["family"] == "docker" and "naming to docker.io/library/app:latest" in dk_out

    # git status > 50 files
    gs_raw = "On branch main\nUntracked files:\n" + "\n".join(f"\tassets/img_{i:03d}.png" for i in range(80))
    gs_out, gs_st = of.filter_bash_output("git status", gs_raw, exit_code=0, full_path="/o/g.txt")
    assert gs_st["applied"] and gs_st["family"] == "git_status" and "assets/" in gs_out

    # go test -v
    go_raw = "\n".join(f"=== RUN   TestCase{i}\n--- PASS: TestCase{i} (0.00s)" for i in range(30)) + "\n=== RUN   TestBad\n--- FAIL: TestBad (0.01s)\nFAIL\tpkg/a\t0.1s\n"
    go_out, go_st = of.filter_bash_output("go test -v ./...", go_raw, exit_code=1, full_path="/o/go.txt")
    assert go_st["applied"] and go_st["family"] == "go_test" and "--- FAIL: TestBad" in go_out

    # Generic timestamp-normalized duplicate flood (>3500 chars)
    flood = "\n".join(f"2026-12-15T21:00:{i % 60:02d}Z INFO heartbeat connection pool healthy waiting for work..." for i in range(70))
    fl_out, fl_st = of.filter_bash_output("./run-server.sh", flood, exit_code=0, full_path="/o/f.txt")
    assert fl_st["applied"] and "repeated 69 more times" in fl_out


def test_agent_tool_bash_end_to_end_pact_filter_and_verbatim_disk_archive(tmp_path):
    """End-to-end: tool_bash saves untouched verbatim log to log/outputs/t001_c1.txt while returning compact
    PACT-filtered output to transcript.json, and respects bash_output_filter=False."""
    py_script = (
        "print('=== test session starts ===')\n"
        "for i in range(1, 81):\n"
        "    print(f'tests/test_a.py::test_n{i:03d} PASSED [{i}%]')\n"
        "print('=== 80 passed in 1.2s ===')\n"
    )
    script_path = tmp_path / "emit_pytest.py"
    script_path.write_text(py_script, encoding="utf-8")

    # Command looks like pytest (`python3 -m pytest` style via shell comment? No, use a tiny fake pytest wrapper).
    fake_pytest = tmp_path / "pytest"
    fake_pytest.write_text(f"#!/usr/bin/env python3\n{py_script}", encoding="utf-8")
    fake_pytest.chmod(0o755)

    srv = FakeResponses([
        [call("bash", 1, command=f"{fake_pytest} -v")],
        [say("all passed")],
    ])
    try:
        h = make_session(tmp_path / "sess", srv.url, workdir=str(tmp_path), compaction={"enabled": False})
        mod = load_runtime(h)
        a = mod.Agent(h)
        a.load_config()
        a.provider = mod._providers.get(providers.RESPONSES)
        a.credentials = lambda force_refresh=False: ("test-key", "api_key")
        a.load_prompt()
        assert a.cfg["tool_output_max_chars"] == 40_000
        assert a.cfg["bash_output_filter"] is False
        a.cfg["bash_output_filter"] = True
        a.cfg["tool_output_max_chars"] = 2000
        a.items = [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "run tests"}]}]
        a.save_transcript()

        status, reply = a.run_turn(interactive=True)
        assert (status, reply) == ("replied", "all passed")
        # Transcript tool output is compact and points to the verbatim disk file.
        tool_out = next(it["output"] for it in a.items if it.get("type") == "function_call_output")
        assert "80 passing/skipped test lines omitted" in tool_out
        assert "=== 80 passed in 1.2s ===" in tool_out
        disk_path = c._extract_full_output_path(tool_out)
        assert disk_path is not None and Path(disk_path).is_file()
        # Disk archive keeps ALL 80 raw lines untouched (PACT verbatim guarantee).
        raw_disk = Path(disk_path).read_text(encoding="utf-8")
        assert "tests/test_a.py::test_n001 PASSED" in raw_disk
        assert "tests/test_a.py::test_n080 PASSED" in raw_disk
        # Telemetry recorded savings in journal and meta.
        assert a.meta["output_filter_saved_chars"] > 2000
        records = [json.loads(line) for line in (a.log_dir / "journal.jsonl").read_text().splitlines()]
        tr = next(r for r in records if r.get("kind") == "tool_result" and r.get("tool") == "bash")
        assert tr["filter_family"] == "pytest" and tr["filtered_saved"] > 2000

        # When bash_output_filter=False, raw output passes through unfiltered.
        a.cfg["bash_output_filter"] = False
        raw_res = a.tool_bash({"command": f"{fake_pytest} -v"}, 2)
        assert "tests/test_a.py::test_n001 PASSED" in raw_res
        assert "[output filtered:" not in raw_res
        # Logs that fit the limit and unlimited output stay complete, even for known commands.
        a.cfg["bash_output_filter"] = True
        for idx, limit in enumerate((12000, 0), start=3):
            a.cfg["tool_output_max_chars"] = limit
            fitting = a.tool_bash({"command": f"{fake_pytest} -v"}, idx)
            assert "tests/test_a.py::test_n040 PASSED" in fitting
            assert "[output filtered:" not in fitting
    finally:
        srv.close()
