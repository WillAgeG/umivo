"""Opening a session or exporting it must not read a whole multi-GB output file into memory."""
from __future__ import annotations

import tracemalloc
from pathlib import Path

from umivo import export


def _entry(path: Path, command: str = "seq") -> dict:
    return {"args": {"command": command}, "result": {"output": str(path)}}


def test_bash_output_reads_a_bounded_head_and_tail_of_a_large_file(tmp_path):
    path = tmp_path / "out.txt"
    line = b"1234567890\n"
    path.write_bytes(b"$ seq\n" + line * 2_000_000)          # ~20 MB, as a killed `seq` leaves behind

    tracemalloc.start()
    text = export.bash_output(_entry(path))
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert text.startswith("1234567890\n")
    assert text.endswith("1234567890\n")
    assert "bytes not read" in text
    assert peak < path.stat().st_size // 2, f"peak {peak} bytes: the whole file was read"


def test_bash_output_returns_a_small_file_whole(tmp_path):
    path = tmp_path / "out.txt"
    path.write_text("$ echo hi\nhi\n", encoding="utf-8")

    assert export.bash_output(_entry(path, "echo hi")) == "hi\n"


def test_oversized_image_is_not_read_before_the_size_check(tmp_path, monkeypatch):
    path = tmp_path / "0001.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * (export.IMAGE_MAX_BYTES + 1))

    def fail(*_args, **_kwargs):
        raise AssertionError("an oversized image must not be read")

    monkeypatch.setattr(Path, "read_bytes", fail)

    assert export._img(path) == ""
