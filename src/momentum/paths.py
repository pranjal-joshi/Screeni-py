"""Per-user storage. Nothing here lives in the repo, so tokens and trades cannot be committed."""
import os
from pathlib import Path


def home() -> Path:
    path = Path(os.environ.get("SCREENIPY_HOME", Path.home() / ".screenipy"))
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def cache_dir() -> Path:
    path = home() / "cache"
    path.mkdir(exist_ok=True)
    return path
