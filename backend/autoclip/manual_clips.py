"""Import externally selected clips and render them as a separate job."""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import time
import unicodedata
from datetime import datetime
from pathlib import Path

from . import db, paths
from .config import Settings, load
from .db import store
from .db.models import Job, new_id
from .db.models import Transcript as TranscriptRow
from .pipeline import highlights
from .pipeline.prepare import Silence
from .pipeline.runner import PipelineRunner
from .pipeline.transcript import Transcript
from .providers import ClipCandidates, detection_config


def _normalized(text: str) -> str:
    return " ".join(
        "".join(
            ch.casefold() if ch.isalnum() else " " for ch in unicodedata.normalize("NFC", text)
        ).split()
    )


def validate_candidates(text: str, transcript: Transcript) -> ClipCandidates:
    payload = json.loads(text)
    if not isinstance(payload, dict) or not isinstance(payload.get("clips"), list):
        raise ValueError('Expected a JSON object with a "clips" array.')
    result = ClipCandidates.model_validate(payload)
    if not result.clips:
        raise ValueError("The clips array must not be empty.")
    for candidate in result.clips:
        if not (0 <= candidate.start_word_index < candidate.end_word_index < len(transcript.words)):
            raise ValueError(
                f"Invalid word range {candidate.start_word_index}-{candidate.end_word_index}; "
                f"valid indices are 0-{len(transcript.words) - 1}."
            )
    return result


def prepare_job(original_id: str, text: str) -> tuple[Job, Settings, dict]:
    original = store.get_job(original_id)
    if original is None:
        raise ValueError(f"Job {original_id} was not found.")
    source = store.get_source(original.source_id)
    if source is None:
        raise ValueError("The original source was not found.")

    original_dir = paths.job_work_dir(original.id)
    transcript_path = original_dir / "transcript.json"
    audio_path = original_dir / "audio.wav"
    if not transcript_path.is_file() or not audio_path.is_file():
        raise ValueError("The original job must have a completed transcript and prepared audio.")
    transcript = Transcript.load(transcript_path)
    candidates = validate_candidates(text, transcript)
    settings = Settings.model_validate(original.settings) if original.settings else load()
    silence_path = original_dir / "silences.json"
    silences = (
        [Silence(**item) for item in json.loads(silence_path.read_text(encoding="utf-8"))]
        if silence_path.exists()
        else []
    )
    job_id = new_id()
    clips = highlights.build_clips(
        transcript, candidates.clips, detection_config(settings), job_id=job_id, silences=silences
    )
    if not clips:
        raise ValueError("No candidates remained after duration and boundary validation.")

    checks = []
    for candidate in candidates.clips:
        start = candidate.start_word_index
        end = candidate.end_word_index
        opening = transcript.text_between(start, min(end, start + 24))
        checks.append(
            {
                "title": candidate.title,
                "start_word_index": start,
                "end_word_index": end,
                "duration_seconds": round(
                    transcript.words[end].end - transcript.words[start].start, 2
                ),
                "claimed_hook": candidate.hook,
                "transcript_opening": opening,
                "hook_matches_opening": bool(candidate.hook)
                and _normalized(opening).startswith(_normalized(candidate.hook)),
            }
        )
    for clip in clips:
        clip.hook = transcript.text_between(
            clip.start_word, min(clip.end_word, clip.start_word + 11)
        )

    destination = paths.job_work_dir(job_id)
    destination.mkdir(parents=True, exist_ok=False)
    shutil.copy2(audio_path, destination / "audio.wav")
    shutil.copy2(transcript_path, destination / "transcript.json")
    if silence_path.exists():
        shutil.copy2(silence_path, destination / "silences.json")
    thumbnails = original_dir / "thumbnails"
    if thumbnails.is_dir():
        shutil.copytree(thumbnails, destination / "thumbnails")
    (destination / "manual-candidates.json").write_text(text, encoding="utf-8")

    # Running jobs are not picked up by the web server's queue.
    job = Job(
        id=job_id,
        source_id=source.id,
        status="running",
        provider=original.provider,
        settings=settings.model_dump(mode="json"),
    )
    store.create_job(job)
    store.replace_clips(job.id, clips)
    store.upsert_transcript(
        TranscriptRow(
            job_id=job.id,
            json_path=str(destination / "transcript.json"),
            language=transcript.language,
            model=transcript.model,
            has_diarization=transcript.has_diarization,
            word_count=len(transcript.words),
            source=transcript.source,
        )
    )
    details = {
        "original_job_id": original.id,
        "manual_job_id": job.id,
        "submitted_candidates": len(candidates.clips),
        "accepted_clips": len(clips),
        "hook_matches_opening": sum(check["hook_matches_opening"] for check in checks),
        "candidate_checks": checks,
    }
    return job, settings, details


def _seconds_between(start: str | None, end: str | None) -> float | None:
    if not start or not end:
        return None
    try:
        return round(
            (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds(), 1
        )
    except ValueError:
        return None


def write_comparison(details: dict, phi_start: str | None, cowork_seconds: float | None) -> bool:
    original = store.get_job(details["original_job_id"])
    manual = store.get_job(details["manual_job_id"])
    if original is None or manual is None:
        raise ValueError("A benchmark job was not found.")
    phi_clips = store.list_clips(original.id)
    manual_clips = store.list_clips(manual.id)
    terminal = original.status in ("done", "cancelled", "failed")
    report = {
        **details,
        "copilot_selection_seconds_user_reported": cowork_seconds,
        "phi_highlight_start_approximate": phi_start,
        "phi_highlight_elapsed_seconds_approximate": _seconds_between(
            phi_start, original.finished_at
        )
        if terminal
        else None,
        "phi_status": original.status,
        "phi_error": original.error,
        "phi_accepted_clips": len(phi_clips),
        "phi_clips": [
            {"title": c.title, "start_s": c.start_s, "end_s": c.end_s, "score": c.score}
            for c in phi_clips
        ],
        "manual_status": manual.status,
        "manual_error": manual.error,
        "manual_clips": [
            {"title": c.title, "start_s": c.start_s, "end_s": c.end_s, "score": c.score}
            for c in manual_clips
        ],
        "quality_note": (
            "Hook checks compare the claimed quote with the transcript opening; "
            "model scores are not comparable ground truth. Review video and captions manually."
        ),
    }
    destination = paths.job_work_dir(manual.id) / "comparison.json"
    temp = destination.with_suffix(".tmp")
    temp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(destination)
    from .benchmark_clips import write_report

    write_report(manual.id)
    return terminal


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_id", help="Original job with a completed transcript")
    parser.add_argument(
        "--file", type=Path, help="JSON file; omit to paste JSON and finish with END"
    )
    parser.add_argument("--copilot-seconds", type=float, help="Reported selection time in seconds")
    args = parser.parse_args()
    if args.copilot_seconds is not None and args.copilot_seconds < 0:
        parser.error("--copilot-seconds must not be negative")

    if args.file:
        text = args.file.read_text(encoding="utf-8")
    else:
        print("Paste the JSON, then enter END on a line by itself:", flush=True)
        lines = []
        while True:
            line = input()
            if line.strip() == "END":
                break
            lines.append(line)
        text = "\n".join(lines)

    db.init()
    original = store.get_job(args.job_id)
    if original is None:
        raise SystemExit("Original job not found.")
    # At 40% the original has just entered highlights; otherwise this timestamp
    # may describe a later update and must not be presented as a start time.
    phi_start = (
        original.updated_at
        if original.status == "running"
        and original.current_stage == "highlights"
        and original.progress == 0.4
        else None
    )
    job, settings, details = prepare_job(args.job_id, text)
    print(f"Manual job: {job.id}", flush=True)
    print(f"Review: http://127.0.0.1:8000/jobs/{job.id}", flush=True)
    print(f"Benchmark: {paths.job_work_dir(job.id) / 'comparison.json'}", flush=True)
    print(
        f"Accepted {details['accepted_clips']} of {details['submitted_candidates']} candidates; "
        f"{details['hook_matches_opening']} claimed hooks match the transcript opening.",
        flush=True,
    )
    write_comparison(details, phi_start, args.copilot_seconds)
    source = store.get_source(job.source_id)
    assert source is not None
    try:
        cancel_path = paths.job_work_dir(job.id) / "manual-cancel"
        asyncio.run(
            PipelineRunner(job, source, settings=settings, is_cancelled=cancel_path.exists).run()
        )
    except Exception as exc:
        print(f"Manual job failed: {exc}", flush=True)
    print(f"Manual job status: {store.get_job(job.id).status}", flush=True)
    while not write_comparison(details, phi_start, args.copilot_seconds):
        time.sleep(20)
    print("Final comparison saved.", flush=True)


if __name__ == "__main__":
    main()
