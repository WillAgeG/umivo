"""Offline tests for the leaderboard-style benchmark report."""

import importlib.util
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "compare_report", ROOT / "scripts" / "benchmark" / "compare_report.py"
)
REPORT = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(REPORT)


def row(task, name, round_no, success, *, status=200, cached=0, input_tokens=100, output=10):
    steps = [{"status": status, "input": input_tokens, "cached": cached, "output": output, "ttft": 1.0}]
    return {
        "task": task,
        "name": name,
        "round": round_no,
        "success": success,
        "failure_type": None if success else ("infrastructure" if status >= 500 else "task"),
        "wall_s": 2.0,
        "active_s": 1.0,
        "requests": 1,
        "uncached": input_tokens - cached,
        "steps": steps,
    }


def test_reliability_means_all_repeated_attempts_for_one_task():
    rows = [row("mcp", "after", 1, True), row("mcp", "after", 2, True), row("mcp", "after", 3, False)]
    result = REPORT.reliability(rows)[0]
    assert result["successes"] == 2
    assert result["pass_all"] == 0
    assert result["pass_any"] == 100


def test_infrastructure_failure_is_reported_separately():
    rows = [row("mcp", "after", 1, False, status=503)]
    assert REPORT.infra_failures(rows) == [("mcp", "after", 1)]
    assert REPORT.reliability(rows)[0]["infra"] == [("mcp", "after", 1)]


def test_paired_bootstrap_compares_shared_tasks():
    rows = [
        row("mcp", "after", 1, True), row("mcp", "v2", 1, False),
        row("fetch", "after", 1, True), row("fetch", "v2", 1, True),
    ]
    result = REPORT.paired_bootstrap(rows, ("after", "v2"), samples=200)
    assert result["n_tasks"] == 2
    assert result["mean_diff_pp"] == 50
    assert result["tied"]


def test_cost_estimate_uses_the_runtime_price_table():
    rows = [row("mcp", "after", 1, True, input_tokens=1000, cached=500, output=100)]
    estimate = list(REPORT.cost_estimates(rows, REPORT.load_pricing()))[0]
    assert estimate["cost_per_pass"] > 0
    assert estimate["tokens_per_pass"] == 600


def test_quota_totals_include_unsuccessful_attempts_and_round_each_request():
    rows = [row("code", "oppi", 1, True, input_tokens=4000, cached=1000, output=10),
            row("trace", "oppi", 1, False, input_tokens=4000, cached=1000, output=10)]
    for attempt in rows:
        attempt["steps"][0]["model"] = "deepseek-v4.1-flash-1214"
    report = REPORT.deepseek_totals(rows)
    assert report["passed"] == 1 and report["requests"] == 2
    assert report["uncached"] == 6000 and report["cache_pct"] == 25
    assert abs(report["units"] - 0.81702) < 1e-8
    assert report["rounded_units"] == 0


def test_matched_usage_drops_the_same_incomplete_block_for_every_harness():
    rows = [row("ttl", name, i, name == "after") for i in (1, 2) for name in ("after", "oppi")]
    rows[1].update(uncached=None, failure_type="infrastructure")
    matched, missing = REPORT.matched_usage(rows)
    assert missing == [("ttl", 1)]
    assert matched == rows[2:]  # The billed failure in round 2 is included.


def test_streamed_argument_counts_exclude_raw_values():
    spec = importlib.util.spec_from_file_location("compare_harness", ROOT / "scripts/benchmark/compare_harness.py")
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    parts = {0: ['{"command":"echo ', '123","description":"Run"}'],
             1: ['{"edits":[{"content":"abc"},{"newText":"xyz"}]}'], 2: ['{"content":']}
    counts = harness.output_stats(parts, 4)
    assert counts["label_chars"] == 3 and counts["command_chars"] == 8
    assert counts["edit_chars"] == 6 and counts["text_chars"] == 4
    assert counts["arg_chars"] == sum(len(part) for group in parts.values() for part in group)
    assert all(isinstance(v, int) for v in counts.values())


def test_repeat_metric_uses_complete_commands_and_resets_on_edit():
    from types import SimpleNamespace
    spec = importlib.util.spec_from_file_location("compare_harness", ROOT / "scripts/benchmark/compare_harness.py")
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    run = SimpleNamespace(last_command=None)
    parts = {0: ['{"command":"echo 1"}']}
    assert harness.output_stats(parts, 0, run=run)["repeat_commands"] == 0
    assert harness.output_stats({0: ['{"command":"echo ', '1"}']}, 0, run=run)["repeat_commands"] == 1
    assert harness.output_stats({0: ['{"action":"edit"}'], 1: parts[0]}, 0, run=run)["repeat_commands"] == 0
    assert harness.output_stats({0: ['{"command":"echo  1"}']}, 0, run=run)["repeat_commands"] == 0


def test_edit_and_check_counter_requires_an_ordered_mutation_and_real_test_command():
    spec = importlib.util.spec_from_file_location("compare_harness", ROOT / "scripts/benchmark/compare_harness.py")
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)

    def paired(*calls):
        names = {i: name for i, (name, _) in enumerate(calls)}
        parts = {i: [args] for i, (_, args) in enumerate(calls)}
        return harness.output_stats(parts, 0, names=names)["edit_then_check"]

    edit = ("file_edit", '{"action":"edit"}')
    check = ("bash", '{"command":"python3 check.py"}')
    assert paired(edit, check) == 1
    assert paired(edit, edit, check, check) == 1
    assert paired(("write", '{}'), ("shell", '{"command":"node check.cjs"}')) == 1
    assert paired(check, edit) == 0
    assert paired(("file_edit", '{"action":"read"}'), check) == 0
    assert paired(edit, ("bash", '{"command":"cat check.py"}')) == 0
    assert paired(edit, ("bash", '{"command":"echo python3 check.py"}')) == 0


def test_batch_totals_separate_attempts_from_repeated_checks():
    step = dict(edits=1, checks=1, edit_then_check=1)
    runs = [dict(steps=[step, step]), dict(steps=[dict(edits=0, checks=1, edit_then_check=0)])]
    assert REPORT.batch_totals(runs) == dict(runs=2, edited=1, paired=1, replies=2, checks=3)
    assert REPORT.batch_totals([dict(steps=[{}])]) is None


def test_flash_response_alias_requires_requested_route():
    import pytest
    sample = row("chunks", "after", 1, True)
    step = sample["steps"][0]
    step.update(model="deepseek-v4-1-flash-261214")
    with pytest.raises(ValueError):
        REPORT.deepseek_totals([sample])
    step.update(requested_model="deepseek-v4.1-flash-1214")
    assert REPORT.deepseek_totals([sample])["runs"] == 1
    step.update(model="unpriced")
    with pytest.raises(ValueError):
        REPORT.deepseek_totals([sample])
