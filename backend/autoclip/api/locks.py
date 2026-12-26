"""Coordinate source deletion and re-export within the local web server."""

import asyncio

_jobs: dict[str, asyncio.Lock] = {}
_sources: dict[str, asyncio.Lock] = {}


def job_lock(job_id: str) -> asyncio.Lock:
    return _jobs.setdefault(job_id, asyncio.Lock())


def source_lock(source_id: str) -> asyncio.Lock:
    return _sources.setdefault(source_id, asyncio.Lock())
