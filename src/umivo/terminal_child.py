"""Acquire the PTY in a fresh interpreter, not a preexec_fn inside the threaded web server."""
from __future__ import annotations

import os
import sys


def main() -> None:
    import fcntl
    import termios
    from umivo.runtime import shellenv
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    shell = sys.argv[-1]
    # PyInstaller's bootloader re-prepends _internal when this frozen child starts; only the shell must not
    # inherit it.
    env = shellenv.clean_bundle_env(dict(os.environ))
    os.execve(shell, [shell, "-i"], env)


if __name__ == "__main__":
    main()
