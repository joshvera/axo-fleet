"""Keep the listener lock and inbox together, scoped to the launch directory."""
import hashlib
import os
from pathlib import Path
import sys


def default_state() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", ""))
        if not base.is_absolute():
            base = Path.home() / ".local" / "state"
    key = hashlib.sha256(os.fsencode(Path.cwd().resolve())).hexdigest()
    return base / "codex-fleet" / key


def inbox_path(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit
    current = default_state()
    legacy = Path.cwd() / ".codex-fleet"
    if (legacy / "watch.db").exists():
        if (current / "watch.db").exists():
            raise ValueError("two inboxes found; choose one explicitly with --state")
        return legacy
    return current
