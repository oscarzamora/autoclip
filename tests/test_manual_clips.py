import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from autoclip import paths
from autoclip.api.jobs import _submit_manual_highlights
from autoclip.benchmark_clips import write_report
from autoclip.config import Settings
from autoclip.db import store
from autoclip.db.models import Job, Source
from autoclip.jobs.queue import JobQueue
from autoclip.manual_clips import prepare_job, validate_candidates, write_comparison
from autoclip.pipeline import export, ingest
from autoclip.pipeline.ffmpeg import probe
from autoclip.pipeline.runner import HighlightsPending, PipelineRunner
from autoclip.pipeline.transcript import Transcript, Word


def _transcript():
    return Transcript(
        words=[Word(text=f"word{i}.", start=i * 4.0, end=i * 4.0 + 1) for i in range(30)],
        language="es",
        model="small",
    )


def _payload(start=1, end=12):
    return json.dumps(
        {
            "clips": [
                {
                    "start_word_index": start,
                    "end_word_index": end,
                    "title": "Example",
                    "hook": "invented opening",
                    "score": 90,
                    "reason": "A reason",
                }
            ]
        }
    )


def test_candidate_indices_are_not_silently_clamped():
    with pytest.raises(ValueError, match="Invalid word range"):
        validate_candidates(_payload(1, 50), _transcript())
    with pytest.raises(ValueError, match="Invalid word range"):
        validate_candidates(_payload(5, 5), _transcript())


def test_manual_job_preserves_original_and_uses_real_hook(initialised_db):
    source = store.create_source(Source(id="source", type="upload", path="test.mp4"))
    original = store.create_job(
        Job(
            id="original",
            source_id=source.id,
            status="running",
            current_stage="highlights",
            progress=0.4,
            provider="openai",
            settings=Settings().model_dump(mode="json"),
        )
    )
    original_dir = paths.job_work_dir(original.id)
    original_dir.mkdir(parents=True)
    (original_dir / "audio.wav").write_bytes(b"audio")
    _transcript().save(original_dir / "transcript.json")

    job, _, details = prepare_job(original.id, _payload())

    assert job.id != original.id
    assert store.get_job(original.id).status == "running"
    assert store.list_clips(original.id) == []
    assert store.get_transcript(job.id).language == "es"
    clip = store.list_clips(job.id)[0]
    assert clip.hook.startswith("word1.")
    assert details["hook_matches_opening"] == 0
    assert details["accepted_clips"] == 1
    assert (paths.job_work_dir(job.id) / "audio.wav").read_bytes() == b"audio"
    assert JobQueue().cancel(job.id)
    assert (paths.job_work_dir(job.id) / "manual-cancel").is_file()
    assert not (original_dir / "manual-cancel").exists()
    assert not write_comparison(details, original.updated_at, 60)
    report = json.loads(
        (paths.job_work_dir(job.id) / "comparison.json").read_text(encoding="utf-8")
    )
    assert report["phi_status"] == "running"
    assert report["copilot_selection_seconds_user_reported"] == 60
    (original_dir / "phi-window-failures.json").write_text(
        json.dumps(
            {
                "total_windows": 5,
                "source": "observed in log",
                "failures": [{"error": "Request timed out"}],
            }
        ),
        encoding="utf-8",
    )
    assert not write_report(job.id)
    summary = (paths.job_work_dir(job.id) / "comparison.md").read_text(encoding="utf-8")
    assert "Copilot selection time: ~60 seconds" in summary
    assert "0 submitted hooks" in summary
    assert "Phi window failures recorded: 1 of 5" in summary
    store.update_job(original.id, status="failed", error="Model failed")
    store.update_job(job.id, status="done")
    assert write_report(job.id)
    assert "Model failed" in (paths.job_work_dir(job.id) / "comparison.md").read_text(
        encoding="utf-8"
    )


@pytest.mark.slow
def test_manual_pause_resume_real_render(initialised_db, tmp_path, monkeypatch):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and ffprobe are required for the render test.")
    video = tmp_path / "synthetic.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=320x180:r=8:d=8",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=8",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            "-shortest",
            str(video),
        ],
        check=True,
    )
    settings = Settings()
    settings.ingest.media_directory = str(tmp_path / "Downloads")
    settings.export.output_directory = str(tmp_path / "Exports")
    settings.clips.min_duration_s = 5
    settings.clips.max_duration_s = 7
    settings.export.prefer_hardware_encoder = False
    settings.export.write_srt = True
    source = store.create_source(ingest.ingest_file(video, settings=settings.ingest))
    assert Path(source.path).is_relative_to(tmp_path / "Downloads")
    job = store.create_job(
        Job(
            id="manual-e2e",
            source_id=source.id,
            provider="manual",
            settings=settings.model_dump(mode="json"),
        )
    )
    workspace = paths.job_work_dir(job.id)
    workspace.mkdir(parents=True)
    Transcript(
        words=[Word(text=f"word{i}.", start=i * 0.4, end=i * 0.4 + 0.3) for i in range(19)],
        language="es",
        model="fixture",
    ).save(workspace / "transcript.json")
    monkeypatch.setitem(export.RATIOS, "9:16", (180, 320))
    monkeypatch.setattr(
        "autoclip.pipeline.runner.build_provider",
        lambda *args: pytest.fail("manual workflow contacted an LLM provider"),
    )
    with pytest.raises(HighlightsPending):
        asyncio.run(PipelineRunner(job, source).run())
    waiting = store.get_job(job.id)
    assert waiting.awaiting_highlights
    assert _submit_manual_highlights(waiting, _payload(1, 15))["accepted"] == 1
    clips = asyncio.run(PipelineRunner(store.get_job(job.id), source).run())
    assert store.get_job(job.id).status == "done"
    records = store.list_exports(clips[0].id)
    assert len(records) == 1
    assert Path(records[0].path).is_relative_to(tmp_path / "Exports")
    output = probe(Path(records[0].path))
    assert output.has_video and output.has_audio
    assert (output.width, output.height) == (180, 320)
    assert Path(records[0].path).with_suffix(".srt").is_file()
    assert not (workspace / "audio.wav").exists()
    assert not (workspace / "captions").exists()
    assert (workspace / "transcript.json").is_file()
    assert Path(source.path).is_file()
