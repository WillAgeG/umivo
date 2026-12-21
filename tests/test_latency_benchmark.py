"""Keep background titles and foreground HTTP attempts separate in the Chrome benchmark."""

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def bench(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "scripts/benchmark/latency_ab.py"
    spec = importlib.util.spec_from_file_location("bench_latency", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.syspath_prepend(str(path.parent))
    spec.loader.exec_module(module)
    return module


def test_titles_do_not_steal_the_second_turn(bench):
    data = {
        "turns": [{"t_py_enter": 10}, {"t_py_enter": 20}],
        "calls": [
            dict(role="turn", start=11, attempts=[11], sockets=[False]),
            dict(role="title", start=15, attempts=[15], sockets=[True]),
            dict(role="turn", start=21, attempts=[21], sockets=[False]),
        ],
    }
    bench.tag_turns(data, {"11": 11.1, "15": 15.1, "21": 21.1})
    assert "turn" not in data["calls"][1]
    assert data["turns"][1]["reused"] is False
    assert data["turns"][1]["enter_to_api_ms"] == 1100


def test_ambiguous_measurements_are_rejected(bench):
    call = dict(role="turn", start=11, attempts=[11], sockets=[False])
    data = {"turns": [{"t_py_enter": 10}], "calls": [call, call]}
    bench.tag_turns(data)
    assert data["error"] == "ambiguous model calls"


def test_offline_two_turns_with_streamed_title(bench, tmp_path, chrome_binary):
    mock = bench.StreamingMockServer()
    try:
        result = bench.trial("ds", 0, "on", tmp_path, mock)
    finally:
        mock.close()
    assert not result.get("error")
    assert result["browser_errors"] == 0
    assert len(result["calls"]) == 3
    assert [c.get("turn") for c in result["calls"] if c["role"] == "turn"] == [1, 2]
    for turn in result["turns"]:
        assert 0 <= turn["enter_to_post_ms"] <= turn["enter_to_api_ms"] <= turn["enter_to_first_dom_ms"]
