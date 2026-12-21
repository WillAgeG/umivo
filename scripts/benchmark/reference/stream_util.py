"""Offline reference for the line-stream fixture. Never copied into an agent workspace."""

from collections.abc import Iterable, Iterator


def read_lines(chunks: Iterable[str]) -> Iterator[str]:
    """Yield LF- and CRLF-terminated lines and a nonempty tail, preserving other CRs."""
    pending = []
    for chunk in chunks:
        start = 0
        while (end := chunk.find("\n", start)) != -1:
            pending.append(chunk[start:end])
            line = "".join(pending)
            pending.clear()
            yield line.removesuffix("\r")
            start = end + 1
        if start < len(chunk):
            pending.append(chunk[start:])
    if pending:
        yield "".join(pending)
