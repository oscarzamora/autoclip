"""Job lifecycle and the SSE progress stream."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from sse_starlette.sse import EventSourceResponse

from .. import cleanup, paths
from ..config import Settings
from ..config import load as load_settings
from ..db import store
from ..db.models import Job, new_id
from ..jobs.events import broker
from ..jobs.queue import queue
from ..manual_clips import validate_candidates
from ..pipeline.export import output_filename
from ..pipeline.highlights import build_clips
from ..pipeline.prepare import Silence
from ..pipeline.transcript import Transcript
from ..providers import detection_config
from .locks import job_lock, source_lock
from .schemas import CleanupIn, JobCreateIn, JobOut, JobSettingsIn, ManualHighlightsIn

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


def _apply_overrides(settings, overrides: JobSettingsIn):
    """Layer per-job overrides on top of saved settings."""
    merged = settings.model_copy(deep=True)

    if overrides.provider and overrides.provider != "manual":
        merged.active_provider = overrides.provider
    if overrides.whisper_model:
        merged.whisper.model = overrides.whisper_model
    if overrides.language is not None:
        merged.whisper.language = overrides.language
    if overrides.diarization is not None:
        merged.whisper.diarization = overrides.diarization
    if overrides.min_duration_s is not None:
        merged.clips.min_duration_s = overrides.min_duration_s
    if overrides.max_duration_s is not None:
        merged.clips.max_duration_s = overrides.max_duration_s
    if overrides.max_clips is not None:
        merged.clips.max_clips = overrides.max_clips
    if overrides.caption_style:
        merged.export.caption_style = overrides.caption_style
    if overrides.ratio:
        merged.export.ratio = overrides.ratio

    return merged


@router.post("", response_model=JobOut, status_code=201)
async def create_job(payload: JobCreateIn) -> JobOut:
    async with source_lock(payload.source_id):
        return await _create_job_locked(payload)


async def _create_job_locked(payload: JobCreateIn) -> JobOut:
    source = await asyncio.to_thread(store.get_source, payload.source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Source not found.")
    if not Path(source.path).is_file():
        raise HTTPException(status_code=409, detail="The source copy is no longer available.")

    settings = _apply_overrides(load_settings(), payload.settings)
    if settings.clips.min_duration_s >= settings.clips.max_duration_s:
        raise HTTPException(
            status_code=400, detail="Minimum clip length must be below the maximum."
        )

    job = Job(
        id=new_id(),
        source_id=source.id,
        provider="manual" if payload.settings.provider == "manual" else settings.active_provider,
        settings=settings.model_dump(mode="json"),
    )
    await asyncio.to_thread(store.create_job, job)
    queue.notify()

    return JobOut.of(job, source)


@router.post("/{job_id}/cleanup")
async def cleanup_job(job_id: str, payload: CleanupIn) -> dict:
    async with job_lock(job_id):
        job = await asyncio.to_thread(store.get_job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found.")
        if job.status != "done":
            raise HTTPException(status_code=409, detail="Only completed jobs can be cleaned.")
        async with source_lock(job.source_id):
            if payload.delete_source:
                clips = await asyncio.to_thread(store.list_clips, job.id)
                for clip in clips:
                    exports = await asyncio.to_thread(store.list_exports, clip.id)
                    if not any(Path(record.path).is_file() for record in exports):
                        raise HTTPException(
                            status_code=409,
                            detail="A clip has no saved export; source deletion was cancelled.",
                        )
                if not clips:
                    raise HTTPException(status_code=409, detail="No exported clips were found.")
            try:
                result = await asyncio.to_thread(cleanup.clean_temporary, job)
                if payload.delete_source:
                    result.update(await asyncio.to_thread(cleanup.remove_source_copy, job))
            except (OSError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return result


@router.get("/{job_id}/cleanup")
async def cleanup_status(job_id: str) -> dict:
    job = await asyncio.to_thread(store.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    source = await asyncio.to_thread(store.get_source, job.source_id)
    report_path = paths.job_work_dir(job.id) / "cleanup-report.json"
    report = None
    if report_path.is_file():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("Could not read cleanup report for job %s.", job.id)
    return {
        "source_available": bool(source and Path(source.path).is_file()),
        "source_shared": await asyncio.to_thread(
            store.source_has_other_jobs, job.source_id, job.id
        ),
        "automatic_cleanup": report,
    }


@router.get("", response_model=list[JobOut])
async def list_jobs(limit: int = 25) -> list[JobOut]:
    jobs = await asyncio.to_thread(store.list_jobs, limit)
    out: list[JobOut] = []
    for job in jobs:
        source = await asyncio.to_thread(store.get_source, job.source_id)
        out.append(JobOut.of(job, source))
    return out


@router.get("/{job_id}", response_model=JobOut)
async def get_job(job_id: str) -> JobOut:
    job = await asyncio.to_thread(store.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    source = await asyncio.to_thread(store.get_source, job.source_id)
    return JobOut.of(job, source)


@router.get("/{job_id}/events")
async def job_events(job_id: str, request: Request) -> EventSourceResponse:
    """Stream progress for a job as Server-Sent Events."""
    job = await asyncio.to_thread(store.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")

    async def stream():
        # Send the current state immediately: a client connecting mid-job (or
        # reconnecting) must not wait for the next progress tick to render.
        current = await asyncio.to_thread(store.get_job, job_id)
        if current is not None:
            source = await asyncio.to_thread(store.get_source, current.source_id)
            yield {
                "event": "snapshot",
                "data": JobOut.of(current, source).model_dump_json(),
            }
            if current.status in ("done", "failed", "cancelled") or current.awaiting_highlights:
                return

        async for event in broker.subscribe(job_id):
            if await request.is_disconnected():
                break
            yield {"event": event.type, "data": event.to_sse().split("data: ", 1)[-1].strip()}

    return EventSourceResponse(stream())


@router.post("/{job_id}/cancel", response_model=JobOut)
async def cancel_job(job_id: str) -> JobOut:
    job = await asyncio.to_thread(store.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")

    if not queue.cancel(job_id):
        raise HTTPException(
            status_code=409, detail=f"Job is already {job.status}; nothing to cancel."
        )

    updated = await asyncio.to_thread(store.get_job, job_id)
    return JobOut.of(updated or job)


@router.post("/{job_id}/retry", response_model=JobOut)
async def retry_job(job_id: str) -> JobOut:
    """Requeue a failed or cancelled job.

    Completed stages left their artifacts in ``work/{job_id}/``, so the retry
    resumes at the stage that failed rather than starting over.
    """
    job = await asyncio.to_thread(store.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job.status not in ("failed", "cancelled"):
        raise HTTPException(
            status_code=409,
            detail=f"Only failed or cancelled jobs can be retried (this one is {job.status}).",
        )

    await asyncio.to_thread(
        store.update_job, job_id, status="queued", current_stage="", error=None, progress=0.0
    )
    queue.notify()

    updated = await asyncio.to_thread(store.get_job, job_id)
    return JobOut.of(updated or job)


@router.get("/{job_id}/transcript")
async def download_transcript(job_id: str) -> FileResponse:
    job = await asyncio.to_thread(store.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    path = paths.job_work_dir(job.id) / "transcript.json"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The transcript is not ready yet.")
    return FileResponse(path, media_type="application/json", filename=f"transcript-{job.id}.json")


@router.get("/{job_id}/manual-highlights")
async def manual_highlights_instructions(job_id: str) -> dict:
    job = await asyncio.to_thread(store.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if not job.awaiting_highlights:
        raise HTTPException(status_code=409, detail="This job is not waiting for highlights.")
    path = paths.job_work_dir(job.id) / "transcript.json"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The transcript is not ready yet.")
    settings = Settings.model_validate(job.settings) if job.settings else load_settings()
    prompt = (
        "Analyze the attached transcript.json for short, self-contained video clips. "
        "The words array contains each word's text, start and end times. "
        f"Select at most {settings.clips.max_clips} clips, each "
        f"{settings.clips.min_duration_s:g}-{settings.clips.max_duration_s:g} seconds long. "
        "Use the language spoken in the transcript. Return ONLY JSON: "
        '{"clips":[{"start_word_index":0,"end_word_index":1,"title":"",'
        '"hook":"","score":80,"reason":"","description":""}]}. '
        "Indices must be zero-based, inclusive positions in the original words array; "
        "never renumber or guess. Use the timestamps to check duration. "
        "The hook must quote the exact opening words. Titles should be distinct and specific; "
        "write a short YouTube description grounded in the clip without invented claims."
    )
    return {
        "transcript_path": str(path),
        "download_url": f"/api/jobs/{job.id}/transcript",
        "prompt": prompt,
    }


def _submit_manual_highlights(job: Job, text: str) -> dict:
    workspace = paths.job_work_dir(job.id)
    transcript = Transcript.load(workspace / "transcript.json")
    candidates = validate_candidates(text, transcript)
    settings = Settings.model_validate(job.settings) if job.settings else load_settings()
    silence_path = workspace / "silences.json"
    silences = (
        [Silence(**item) for item in json.loads(silence_path.read_text(encoding="utf-8"))]
        if silence_path.exists()
        else []
    )
    clips = build_clips(
        transcript, candidates.clips, detection_config(settings), job_id=job.id, silences=silences
    )
    if not clips:
        raise ValueError("No clips remained after duration and boundary validation.")
    names = [output_filename(clip.title, settings.export.ratio) for clip in clips]
    if len(set(names)) != len(names):
        raise ValueError(
            "Some clips would use the same export filename. Give each clip a distinct title."
        )
    for clip in clips:
        clip.hook = transcript.text_between(
            clip.start_word, min(clip.end_word, clip.start_word + 11)
        )
    raw_candidates = json.loads(text)["clips"]
    descriptions = {}
    for clip in clips:
        matching = [
            (candidate, raw)
            for candidate, raw in zip(candidates.clips, raw_candidates, strict=True)
            if candidate.title.strip() == clip.title
            and candidate.start_word_index <= clip.end_word
            and candidate.end_word_index >= clip.start_word
            and isinstance(raw.get("description"), str)
        ]
        if matching:
            selected = max(
                matching,
                key=lambda item: (
                    min(item[0].end_word_index, clip.end_word)
                    - max(item[0].start_word_index, clip.start_word)
                ),
            )
            descriptions[clip.id] = selected[1]["description"].strip()
    if not store.submit_manual_clips(job.id, clips, text, descriptions):
        raise RuntimeError("The job is no longer waiting for highlights.")
    return {"submitted": len(candidates.clips), "accepted": len(clips)}


@router.post("/{job_id}/manual-highlights")
async def submit_manual_highlights(job_id: str, payload: ManualHighlightsIn) -> dict:
    job = await asyncio.to_thread(store.get_job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    if not job.awaiting_highlights:
        raise HTTPException(status_code=409, detail="This job is not waiting for highlights.")
    try:
        result = await asyncio.to_thread(_submit_manual_highlights, job, payload.json_text)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    queue.notify()
    return result


@router.get("/{job_id}/clips")
async def job_clips(job_id: str):
    from .clips import list_clips_for_job

    return await list_clips_for_job(job_id)
