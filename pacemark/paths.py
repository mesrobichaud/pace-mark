"""Where marking data lives (issue #4).

Data goes in the operating system's per-user app-data folder, never inside the code folder.
That keeps it out of any git working copy, so nobody can commit it by accident. It also keeps
it out of Python's install directory after ``pip install``.

Lookup order: ``--data-dir``, then the ``PACEMARK_DATA_DIR`` environment variable, then the
OS default. Standard library only.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Mapping, Optional, Union

APP_NAME = "PaceMark"
ENV_VAR = "PACEMARK_DATA_DIR"


def default_data_dir(platform: Optional[str] = None, environ: Optional[Mapping[str, str]] = None,
                     home: Optional[Path] = None) -> Path:
    """The OS's per-user app-data folder for PaceMark."""
    platform = sys.platform if platform is None else platform
    env = os.environ if environ is None else environ
    home = Path.home() if home is None else Path(home)
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    if platform == "win32":
        appdata = env.get("APPDATA", "")
        return (Path(appdata) if appdata else home / "AppData" / "Roaming") / APP_NAME
    # Linux and other POSIX systems follow the XDG base directory spec. Relative values are ignored.
    xdg = env.get("XDG_DATA_HOME", "")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else home / ".local" / "share"
    return base / APP_NAME


def resolve_data_dir(cli: Optional[Union[str, Path]] = None, environ: Optional[Mapping[str, str]] = None,
                     platform: Optional[str] = None, home: Optional[Path] = None) -> Path:
    """``--data-dir`` if given, else ``PACEMARK_DATA_DIR``, else the OS default."""
    env = os.environ if environ is None else environ
    if cli is not None and str(cli).strip():
        return Path(cli).expanduser()
    from_env = env.get(ENV_VAR, "").strip()
    if from_env:
        return Path(from_env).expanduser()
    return default_data_dir(platform, env, home)


def has_data(folder: Path) -> bool:
    """True if `folder` holds PaceMark data, meaning an index or any assignment event log."""
    return (folder / "assignments.csv").is_file() or any(folder.glob("*/*_events.csv"))


def legacy_data_notice(legacy: Path, chosen: Path) -> Optional[str]:
    """A one-line notice when the old in-repo ``./data`` folder holds data that is not in use.

    PaceMark never moves data itself.
    """
    try:
        if legacy.resolve() == chosen.resolve() or not legacy.is_dir() or not has_data(legacy):
            return None
    except OSError:
        return None
    return (f"Note: earlier data found in {legacy}. Data is now kept in {chosen}. "
            f"Move the contents of {legacy} there, or keep using it with --data-dir {legacy}")


def nested_data_notice(chosen: Path) -> Optional[str]:
    """A notice when the data was moved as a ``data`` folder *into* the data folder.

    PaceMark only reads assignments directly inside the data folder, so it doesn't find nested data.
    """
    nested = chosen / "data"
    try:
        if not nested.is_dir() or not has_data(nested) or has_data(chosen):
            return None
    except OSError:
        return None
    return (f"Note: data found in {nested}, one level too deep, so it is not loaded. "
            f"Stop PaceMark, move the contents of {nested} up into {chosen}, and start it again")
