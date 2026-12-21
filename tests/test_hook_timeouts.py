"""A hook timeout must also stop its unfinished background work."""
from __future__ import annotations

import os
import shlex
import sys
import time

import pytest

from umivo import hooks


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX process groups")
@pytest.mark.parametrize("blocking", [False, True])
def test_timed_out_hook_cannot_finish_background_work(tmp_path, monkeypatch, blocking):
    marker = tmp_path / "finished"
    child = tmp_path / "child.py"
    child.write_text("import time\nfrom pathlib import Path\ntime.sleep(1)\n"
                     f"Path({str(marker)!r}).write_text('done')\n")
    command = f"{shlex.quote(sys.executable)} {shlex.quote(str(child))} & wait"
    monkeypatch.setattr(hooks, "configured", lambda event: [{"command": command, "timeout_s": 0.1}])
    result = hooks.run_event("pre_bash" if blocking else "post_turn", {}, tmp_path, blocking=blocking)
    assert result == ("hook timed out after 0.1s" if blocking else None)
    time.sleep(1.2)
    assert not marker.exists()
