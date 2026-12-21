"""Check the reference outside the agent benchmark, without calling a model."""
import importlib.util
import itertools
from pathlib import Path
import re


source = Path(__file__).resolve().parents[1] / "scripts/benchmark/reference/stream_util.py"
spec = importlib.util.spec_from_file_location("stream_reference", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
read_lines = module.read_lines


def test_all_short_inputs_and_chunk_boundaries():
    for length in range(7):
        for chars in itertools.product("я\r\n", repeat=length):
            text = "".join(chars)
            expected = re.split(r"\r?\n", text)
            if not expected[-1]:
                expected.pop()
            for left in range(length + 1):
                for right in range(left, length + 1):
                    chunks = [text[:left], "", text[left:right], "", text[right:]]
                    assert list(read_lines(iter(chunks))) == expected, chunks


def test_lines_are_lazy_even_before_eof():
    def chunks():
        yield "first\r"
        yield ""
        yield "\n\nnext"
        raise AssertionError("read ahead")

    lines = read_lines(chunks())
    assert next(lines) == "first"
    assert next(lines) == ""


def test_fragmented_long_line_unicode_and_final_cr():
    assert list(read_lines(iter("a" * 100000 + "\r\n\x00\u2028\r"))) == ["a" * 100000, "\x00\u2028\r"]
    assert list(read_lines(iter(()))) == []


def test_reference_and_failure_diagnostics_use_the_real_fixture(tmp_path):
    import os
    import sys

    spec = importlib.util.spec_from_file_location("compare_harness", source.parents[1] / "compare_harness.py")
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    assert all(len(entry[3:]) == 2 for entry in harness.CODE_TASKS.values())
    harness.setup(tmp_path, "chunks")
    runner = [sys.executable, "-B", "-c"]
    checks = harness.CODE_TASKS["chunks"][3:]
    target = tmp_path / "stream_util.py"
    assert harness.check_code(runner, checks, tmp_path, os.environ) == "public_check"
    # This plausible eager implementation passes the sample and fails the hidden checks.
    target.write_text('def read_lines(chunks):\n    yield from "".join(chunks).splitlines()\n')
    assert harness.check_code(runner, checks, tmp_path, os.environ) == "hidden_check"
    target.write_bytes(source.read_bytes())
    assert harness.check_code(runner, checks, tmp_path, os.environ) is None
