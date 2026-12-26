"""Filesystem layout for AutoClip artifacts.

AutoClip's database and work files live under one root (``~/.autoclip`` by
default), resolved through ``AUTOCLIP_HOME``. Source copies and exports may
instead use independently configured directories.

Layout::

    <root>/
      media/            source videos, one directory per source id
      work/<job_id>/    stage intermediates (audio, transcript, crop path)
      exports/          finished clips
      autoclip.db       SQLite database
      config.json       settings (secrets live in the OS keyring)
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

ENV_HOME = "AUTOCLIP_HOME"

DEFAULT_DIR_NAME = ".autoclip"

#: The project was called ClipForge before release. An install that predates the
#: rename has its media, database, and settings under the old name, and media
#: files are far too large to copy silently — so the old directory is adopted in
#: place when the new one doesn't exist yet.
LEGACY_DIR_NAME = ".clipforge"


def root() -> Path:
    """Return the AutoClip home directory.

    Resolved fresh on every call rather than cached at import time, so tests
    that patch ``AUTOCLIP_HOME`` take effect without reloading the module.
    """
    override = os.environ.get(ENV_HOME)
    if override:
        return Path(override).expanduser().resolve()

    default = Path.home() / DEFAULT_DIR_NAME
    marker = default / "location.json"
    if marker.exists():
        try:
            target = Path(json.loads(marker.read_text(encoding="utf-8"))["root"]).expanduser()
            if not target.is_absolute() or not target.is_dir():
                raise ValueError("the configured data directory is not an existing absolute path")
            return target.resolve()
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise RuntimeError(f"Invalid AutoClip data location in {marker}: {exc}") from exc
    if not default.exists():
        legacy = Path.home() / LEGACY_DIR_NAME
        if legacy.is_dir():
            log.info(
                "Using the pre-rename data directory %s. Rename it to %s when "
                "convenient; AutoClip will use whichever it finds.",
                legacy,
                default,
            )
            return legacy.resolve()

    return default.resolve()


def media_dir() -> Path:
    return root() / "media"


def work_dir() -> Path:
    return root() / "work"


def exports_dir() -> Path:
    return root() / "exports"


def export_root(directory: str = "") -> Path:
    """Resolve a custom export root without placing exports in disposable storage."""
    if not directory.strip():
        return exports_dir()
    value = Path(os.path.expandvars(directory.strip())).expanduser()
    if not value.is_absolute():
        raise ValueError("The export folder must be an absolute path.")
    value = value.resolve()
    if any(value.is_relative_to(base.resolve()) for base in (work_dir(), media_dir())):
        raise ValueError("The export folder cannot be inside AutoClip's work or media folders.")
    if value.exists() and not value.is_dir():
        raise ValueError("The export folder must be a directory.")
    return value


def media_root(directory: str = "") -> Path:
    if not directory.strip():
        return media_dir()
    value = Path(os.path.expandvars(directory.strip())).expanduser()
    if not value.is_absolute():
        raise ValueError("The download folder must be an absolute path.")
    value = value.resolve()
    if any(value.is_relative_to(base.resolve()) for base in (work_dir(), exports_dir())):
        raise ValueError("The download folder cannot be inside AutoClip's work or exports folders.")
    if value.exists() and not value.is_dir():
        raise ValueError("The download folder must be a directory.")
    return value


def validate_storage_roots(download_directory: str, output_directory: str) -> None:
    media = media_root(download_directory).resolve()
    output = export_root(output_directory).resolve()
    if media.is_relative_to(output) or output.is_relative_to(media):
        raise ValueError("Download and export folders must not overlap.")


DB_NAME = "autoclip.db"
LEGACY_DB_NAME = "clipforge.db"


def db_path() -> Path:
    """Return the SQLite database path.

    Adopts a pre-rename database in place rather than starting an empty one
    beside it, which would silently orphan every job the user already has.
    """
    base = root()
    current = base / DB_NAME
    if not current.exists():
        legacy = base / LEGACY_DB_NAME
        if legacy.is_file():
            return legacy
    return current


def config_path() -> Path:
    return root() / "config.json"


def job_work_dir(job_id: str) -> Path:
    """Return the per-job scratch directory for pipeline stage artifacts."""
    return work_dir() / job_id


def source_media_dir(source_id: str, directory: str = "") -> Path:
    """Return the directory holding a source's downloaded/uploaded media."""
    return media_root(directory) / source_id


def ensure_layout() -> Path:
    """Create the directory tree if absent and return the root.

    Safe to call repeatedly; used on startup and at the top of each CLI command.
    """
    base = root()
    for path in (base, media_dir(), work_dir(), exports_dir()):
        path.mkdir(parents=True, exist_ok=True)
    return base
