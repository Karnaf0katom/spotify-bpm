"""Config / cache locations. Honors SPOTIFY_BPM_CONFIG_DIR and XDG_* variables."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional


def config_dir() -> Path:
    env = os.environ.get("SPOTIFY_BPM_CONFIG_DIR")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "spotify-bpm"


def cache_dir() -> Path:
    env = os.environ.get("SPOTIFY_BPM_CACHE_DIR")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "spotify-bpm"


def config_file() -> Path:
    return config_dir() / "config.json"


def token_file() -> Path:
    return config_dir() / "token.json"


def pending_file() -> Path:
    return config_dir() / "pkce_pending.json"


def cache_file() -> Path:
    return cache_dir() / "bpm-cache.json"


def read_json(path: Path) -> Optional[Any]:
    try:
        return json.loads(Path(path).read_text())
    except (FileNotFoundError, ValueError):
        return None


def write_secret_json(path: Path, obj: Any) -> None:
    """Atomic write, mode 600 from creation (no world-readable window)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def write_json(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True))
    os.replace(tmp, path)


def load_config() -> dict:
    cfg = read_json(config_file())
    return cfg if isinstance(cfg, dict) else {}


def save_config(cfg: dict) -> None:
    write_secret_json(config_file(), cfg)
