"""Delete only known disposable artifacts from a completed job."""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path

from . import paths
from .db import store
from .db.models import Job


def _reparse(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _protected(target: Path, protected: list[Path]) -> bool:
    resolved = target.resolve()
    return any(path == resolved or path.is_relative_to(resolved) for path in protected)


def _tree_size(path: Path) -> int:
    if _reparse(path):
        raise ValueError("A symbolic link or junction was found.")
    if path.is_file():
        return path.stat().st_size

    def prepare_directory(directory: Path) -> None:
        if os.name != "nt" and not os.access(directory, os.R_OK | os.W_OK | os.X_OK):
            directory.chmod(stat.S_IMODE(directory.stat().st_mode) | stat.S_IRWXU)

    def raise_walk_error(error: OSError) -> None:
        raise error

    prepare_directory(path)
    total = 0
    for current, dirs, files in os.walk(path, followlinks=False, onerror=raise_walk_error):
        for name in (*dirs, *files):
            entry = Path(current) / name
            if _reparse(entry):
                raise ValueError("A symbolic link or junction was found.")
            if entry.is_dir():
                prepare_directory(entry)
            if entry.is_file():
                total += entry.stat().st_size
    return total


def _remove_readonly(function, path, error) -> None:
    if not isinstance(error[1], PermissionError):
        raise error[1]
    os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    function(path)


def _unlink_file(path: Path) -> None:
    try:
        path.unlink()
    except PermissionError:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
        path.unlink()


def clean_temporary(job: Job) -> dict:
    """Remove only known scratch artifacts; retain transcript, crops and metadata."""
    workspace = paths.job_work_dir(job.id)
    result: dict = {"removed_bytes": 0, "removed": [], "skipped": []}
    if not workspace.exists():
        return result
    if _reparse(workspace) or workspace.resolve().parent != paths.work_dir().resolve():
        raise ValueError("The job workspace is not a safe managed directory.")

    protected = [Path(p).resolve() for p in store.export_paths() + store.source_paths()]
    for name in ("audio.wav", "silences.json", "thumbnails", "captions"):
        target = workspace / name
        if not target.exists() and not target.is_symlink():
            continue
        try:
            if _protected(target, protected):
                raise ValueError("The path contains a source or saved export.")
            size = _tree_size(target)
            if name in ("thumbnails", "captions") and target.is_dir():
                shutil.rmtree(target, onerror=_remove_readonly)
            elif name in ("audio.wav", "silences.json") and target.is_file():
                _unlink_file(target)
            else:
                raise ValueError("The artifact has an unexpected type.")
            result["removed_bytes"] += size
            result["removed"].append(name)
        except (OSError, ValueError) as exc:
            result["skipped"].append(f"{name}: {exc}")
    return result


def remove_source_copy(job: Job) -> dict:
    """Remove only this job's managed source file, never an original upload."""
    source = store.get_source(job.source_id)
    if source is None:
        return {"source_removed": False, "source_message": "Source record not found."}
    if store.source_has_other_jobs(source.id, job.id):
        return {"source_removed": False, "source_message": "Another job uses this source."}
    source_path = Path(source.path)
    if not source_path.exists():
        return {"source_removed": False, "source_message": "Source copy is already absent."}
    try:
        download_directory = job.settings.get("ingest", {}).get("media_directory", "")
        roots = [paths.media_dir(), paths.media_root(download_directory)]
        permitted = [
            root / source.id
            for root in roots
            if (root / source.id).resolve().parent == root.resolve()
        ]
        directory = next(
            (path for path in permitted if source_path.resolve().parent == path.resolve()), None
        )
        if (
            directory is None
            or _reparse(directory)
            or _reparse(source_path)
            or source_path.resolve().parent != directory.resolve()
        ):
            raise ValueError("The source is not a safe managed copy.")
        if _protected(source_path, [Path(p).resolve() for p in store.export_paths()]):
            raise ValueError("The source path is also a saved export.")
        size = source_path.stat().st_size
        _unlink_file(source_path)
        return {
            "source_removed": True,
            "source_bytes": size,
            "source_message": "The managed source copy was deleted.",
        }
    except (OSError, ValueError) as exc:
        return {"source_removed": False, "source_message": str(exc)}
