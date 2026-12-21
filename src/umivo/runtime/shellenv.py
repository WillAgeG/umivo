"""Subprocess environment filtering (`shell_environment_policy` and sandbox secret scrubbing). Standard library only."""
from __future__ import annotations

import fnmatch
import os
import sys
from typing import Any

CORE_ENV = frozenset({
    "HOME", "LANG", "LC_ALL", "LC_CTYPE", "LOGNAME", "PATH", "SHELL", "TERM", "TMPDIR", "USER", "TZ",
    "UMIVO_HOME", "UMIVO_SESSION",
})
WINDOWS_CORE_ENV = CORE_ENV | frozenset({
    "APPDATA", "COMPUTERNAME", "COMSPEC", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "NUMBER_OF_PROCESSORS",
    "OS", "PATHEXT", "PROCESSOR_ARCHITECTURE", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PSMODULEPATH", "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "USERDOMAIN", "USERNAME", "USERPROFILE", "WINDIR",
})
DEFAULT_ENV_EXCLUDES = (
    "*KEY*", "*SECRET*", "*TOKEN*",
    "*PASSWORD*", "*PASSWD*", "*_PWD", "*CREDENTIAL*",
    "*_AUTH", "*_AUTH_*", "AUTH_*", "*COOKIE*", "*PRIVATE*", "*_PAT",
    "*DATABASE_URL*", "*REDIS_URL*", "*POSTGRES*URL*", "*MYSQL_URL*", "*MONGO*URI*", "*MONGO*URL*", "*AMQP_URL*",
)


def _patterns(raw: Any) -> list[str]:
    if isinstance(raw, str):
        s = raw.strip()
        return [s.upper()] if s else []
    if isinstance(raw, (list, tuple, set, frozenset)):
        return [p.upper() for p in raw if isinstance(p, str) and p]
    return []


def _inside(path: str, root: str) -> bool:
    # A relative entry is resolved by the loader against cwd, not against the bundle root. Bare LD_PRELOAD names
    # such as libfoo.so must survive even when the process happens to run inside a bundle.
    if not os.path.isabs(path):
        return False
    try:
        return os.path.commonpath((os.path.realpath(path), root)) == root
    except ValueError:
        return False


def _bundle_roots(env: dict[str, str]) -> list[str]:
    roots: list[str] = []
    appdir = env.get("APPDIR")
    if appdir:
        roots.append(os.path.realpath(appdir))
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if isinstance(meipass, str) and meipass:
            root = os.path.realpath(meipass)
            if root not in roots:
                roots.append(root)
    return roots


def clean_bundle_env(env: dict[str, str]) -> dict[str, str]:
    """Drop library paths that belong to a mounted AppImage or a frozen Python bundle.

    An AppImage prepends its payload to LD_LIBRARY_PATH, and PyInstaller prepends ``sys._MEIPASS`` in every frozen
    Linux build (AppImage, deb, rpm and unpacked). A system binary started from that environment then loads the
    bundle's older libraries; only entries inside a bundle root are removed, so a person's own library paths survive.

    LD_LIBRARY_PATH_ORIG is cleaned too: nested frozen processes overwrite it with the already-polluted value, so
    restoring it would reintroduce the bundle path, while filtering its absolute entries works at every depth.
    """
    out = dict(env)
    roots = _bundle_roots(out)
    if not roots:
        return out
    for key in ("LD_LIBRARY_PATH", "LD_LIBRARY_PATH_ORIG", "LD_PRELOAD", "LD_AUDIT"):
        value = out.get(key)
        if not value:
            continue
        if key == "LD_PRELOAD":
            parts = value.replace(os.pathsep, " ").split()
            separator = " "
        else:
            parts = value.split(os.pathsep)
            separator = os.pathsep
        kept = [part for part in parts if part and not any(_inside(part, root) for root in roots)]
        if kept:
            out[key] = separator.join(kept)
        else:
            out.pop(key, None)
    return out


def filter_env(env: dict[str, str], env_policy: dict[str, Any] | None = None) -> dict[str, str]:
    """Subprocess environment filtering according to `shell_environment_policy`.

    Defaults to inherit="all" with ignore_default_excludes=True so user workflows keep working out of the box;
    setting ignore_default_excludes=False scrubs credential/secret variables matching DEFAULT_ENV_EXCLUDES.
    """
    cleaned = clean_bundle_env(env)
    if not isinstance(env_policy, dict) or not env_policy:
        return cleaned
    raw_inherit = env_policy.get("inherit")
    inherit = str(raw_inherit).strip().lower() if raw_inherit is not None else "all"
    if not inherit:
        inherit = "all"
    if inherit == "none":
        out: dict[str, str] = {}
    elif inherit == "core":
        if os.name == "nt":
            out = {k: v for k, v in cleaned.items() if k.upper() in WINDOWS_CORE_ENV}
        else:
            out = {k: v for k, v in cleaned.items() if k in CORE_ENV}
    elif inherit == "all":
        out = dict(cleaned)
    else:
        raise ValueError(f"shell_environment_policy.inherit must be 'all', 'core', or 'none', got {raw_inherit!r}")

    ignore_defaults = env_policy.get("ignore_default_excludes", True)
    use_defaults = not (True if ignore_defaults is None else bool(ignore_defaults))
    pats = ([p.upper() for p in DEFAULT_ENV_EXCLUDES] if use_defaults else []) + _patterns(env_policy.get("exclude"))
    if pats:
        out = {k: v for k, v in out.items() if not any(fnmatch.fnmatchcase(k.upper(), p) for p in pats)}
    only = _patterns(env_policy.get("include_only"))
    if only:
        out = {k: v for k, v in out.items() if any(fnmatch.fnmatchcase(k.upper(), p) for p in only)}
    raw_set = env_policy.get("set")
    if isinstance(raw_set, dict):
        for k, v in raw_set.items():
            if isinstance(k, str) and v is not None:
                if os.name == "nt":
                    # Avoid case-duplicate keys (e.g. Path and PATH) in the Windows environment block.
                    for existing in [e for e in out if e.upper() == k.upper() and e != k]:
                        del out[existing]
                out[k] = str(v)
    return out
