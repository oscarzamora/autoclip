"""REST API contract tests.

Exercised through the real app with its lifespan running, so the database
migration, event broker binding, and job queue startup are all covered too.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from autoclip import app as app_module
from autoclip import config, paths
from autoclip.app import create_app
from autoclip.db import store
from autoclip.db.models import WAITING_HIGHLIGHTS_STAGE, Clip, Export, Job, Source, new_id
from autoclip.pipeline.runner import HighlightsPending, PipelineRunner
from autoclip.pipeline.transcribe import TranscriptionError
from autoclip.pipeline.transcript import Transcript, Word
from fastapi.testclient import TestClient


@pytest.fixture
def client(autoclip_home, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    # The background worker is off here so queued jobs stay queued: these tests
    # are about the HTTP contract, and a worker racing to pick jobs up would
    # make every status assertion flaky. The worker has its own tests.
    monkeypatch.setenv(app_module.ENV_NO_WORKER, "1")
    with TestClient(create_app()) as test_client:
        yield test_client


@pytest.fixture
def source(tmp_path) -> Source:
    source_path = tmp_path / "source.mp4"
    source_path.write_bytes(b"fixture")
    return store.create_source(
        Source(
            id=new_id(),
            type="upload",
            path=str(source_path),
            title="Test source",
            duration_s=600.0,
            width=1920,
            height=1080,
            fps=30.0,
        )
    )


class TestHealthAndSystem:
    def test_health(self, client: TestClient) -> None:
        response = client.get("/api/health")

        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    def test_system_reports_this_machine(self, client: TestClient) -> None:
        body = client.get("/api/system").json()

        # Compared against the running interpreter, not a hardcoded version:
        # the project supports 3.11 and 3.12, and pinning the assertion to one
        # of them made the test contradict the CI matrix it runs under.
        running = f"{sys.version_info.major}.{sys.version_info.minor}"
        assert body["python_version"].startswith(running)
        assert (3, 11) <= sys.version_info[:2] < (3, 13)

        assert body["accel"] in ("cuda", "mps", "cpu")
        assert isinstance(body["nvenc_works"], bool)

    def test_unknown_api_route_is_404_not_the_spa(self, client: TestClient) -> None:
        # The SPA catch-all must never swallow a mistyped API path — that turns
        # a clear 404 into an HTML page the client can't parse.
        assert client.get("/api/does-not-exist").status_code == 404


@pytest.mark.parametrize("cached", [False, True])
def test_no_detected_speech_stops_pipeline_and_is_visible(
    client: TestClient, source: Source, monkeypatch: pytest.MonkeyPatch, cached: bool
) -> None:
    job = store.create_job(Job(id=new_id(), source_id=source.id, provider="manual"))
    runner = PipelineRunner(job, source)
    runner.workspace.audio.write_bytes(b"already prepared")
    if cached:
        Transcript().save(runner.workspace.transcript)
    monkeypatch.setattr("autoclip.pipeline.runner.prepare.generate_thumbnails", lambda *a: None)
    monkeypatch.setattr("autoclip.cuda.ensure_cuda_libraries", lambda: None)
    monkeypatch.setattr("autoclip.pipeline.transcribe.resolve_compute", lambda *a: ("cpu", "int8"))

    class EmptyModel:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, *args, **kwargs):
            return iter(()), SimpleNamespace(duration=600.0, language="en")

    monkeypatch.setattr("faster_whisper.WhisperModel", EmptyModel)
    monkeypatch.setattr(
        runner,
        "_load_or_detect_silences",
        lambda *a: pytest.fail("downstream processing must not run"),
    )
    with pytest.raises(TranscriptionError, match="No speech was detected"):
        asyncio.run(runner.run())

    result = client.get(f"/api/jobs/{job.id}").json()
    assert result["status"] == "failed"
    assert result["current_stage"] == "transcribe"
    assert "Processing stopped" in result["error"]
    assert "no highlights or clips were produced in this run" in result["error"]
    assert store.list_clips(job.id) == []
    assert runner.workspace.transcript.exists() is cached
    events = client.get(f"/api/jobs/{job.id}/events").text
    assert '"status":"failed"' in events
    assert "No speech was detected" in events


def test_detected_speech_continues_to_manual_highlights(
    client: TestClient, source: Source, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = store.create_job(Job(id=new_id(), source_id=source.id, provider="manual"))
    runner = PipelineRunner(job, source)
    runner.workspace.audio.write_bytes(b"already prepared")
    runner.workspace.silences.write_text("[]", encoding="utf-8")
    monkeypatch.setattr("autoclip.pipeline.runner.prepare.generate_thumbnails", lambda *a: None)
    monkeypatch.setattr("autoclip.cuda.ensure_cuda_libraries", lambda: None)
    monkeypatch.setattr("autoclip.pipeline.transcribe.resolve_compute", lambda *a: ("cpu", "int8"))

    class SpeechModel:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, *args, **kwargs):
            word = SimpleNamespace(word="Hello", start=0.0, end=0.5)
            segment = SimpleNamespace(words=[word], text="Hello", start=0.0, end=0.5)
            return iter([segment]), SimpleNamespace(duration=600.0, language="en")

    monkeypatch.setattr("faster_whisper.WhisperModel", SpeechModel)
    with pytest.raises(HighlightsPending):
        asyncio.run(runner.run())

    result = client.get(f"/api/jobs/{job.id}").json()
    assert result["status"] == "awaiting_highlights"
    assert result["error"] is None
    assert Transcript.load(runner.workspace.transcript).words[0].text == "Hello"


class TestCaptionStyles:
    def test_lists_all_four(self, client: TestClient) -> None:
        styles = client.get("/api/caption-styles").json()

        assert {s["key"] for s in styles} == {
            "bold_pop",
            "karaoke_fill",
            "clean_lower",
            "boxed",
        }

    def test_includes_preview_metadata(self, client: TestClient) -> None:
        styles = client.get("/api/caption-styles").json()
        preview = next(s for s in styles if s["key"] == "bold_pop")["preview"]

        assert preview["accent"]
        assert preview["allCaps"] is True
        assert preview["maxWords"] > 0


class TestSettings:
    def test_get_returns_defaults(self, client: TestClient) -> None:
        body = client.get("/api/settings").json()

        assert body["active_provider"] == "anthropic"
        assert body["whisper"]["model"] == "small"

    def test_partial_update_leaves_other_sections_alone(self, client: TestClient) -> None:
        client.put("/api/settings", json={"whisper": {"model": "large-v3"}})

        body = client.get("/api/settings").json()
        assert body["whisper"]["model"] == "large-v3"
        assert body["clips"]["max_clips"] == 10

    def test_provider_switch(self, client: TestClient) -> None:
        response = client.put("/api/settings", json={"active_provider": "ollama"})

        assert response.status_code == 200
        assert response.json()["active_provider"] == "ollama"

    def test_unknown_provider_is_rejected(self, client: TestClient) -> None:
        response = client.put("/api/settings", json={"active_provider": "skynet"})

        assert response.status_code == 400

    def test_inverted_clip_lengths_are_rejected(self, client: TestClient) -> None:
        response = client.put(
            "/api/settings", json={"clips": {"min_duration_s": 90, "max_duration_s": 20}}
        )

        assert response.status_code == 400

    def test_storage_folders_are_configurable_and_cannot_overlap(
        self, client: TestClient, tmp_path
    ) -> None:
        downloads = tmp_path / "Downloads"
        exports = tmp_path / "Exports"
        response = client.put(
            "/api/settings",
            json={
                "ingest": {"media_directory": str(downloads)},
                "export": {"output_directory": str(exports), "cleanup_temporary": True},
            },
        )
        assert response.status_code == 200
        assert response.json()["ingest"]["media_directory"] == str(downloads)
        assert response.json()["export"]["output_directory"] == str(exports)
        assert (
            client.put(
                "/api/settings", json={"export": {"output_directory": "relative-folder"}}
            ).status_code
            == 400
        )
        assert (
            client.put(
                "/api/settings", json={"export": {"output_directory": str(downloads / "nested")}}
            ).status_code
            == 400
        )
        assert client.get("/api/settings").json()["export"]["output_directory"] == str(exports)

    def test_secrets_are_never_returned(self, client: TestClient, fake_keyring) -> None:
        client.put("/api/settings/secrets", json={"key": "anthropic", "value": "sk-secret-value"})

        body = client.get("/api/settings").json()

        assert "sk-secret-value" not in str(body)
        assert body["keys_present"]["anthropic"] is True

    def test_empty_secret_is_rejected(self, client: TestClient, fake_keyring) -> None:
        response = client.put("/api/settings/secrets", json={"key": "anthropic", "value": "   "})

        assert response.status_code == 400

    def test_unknown_secret_key_is_rejected(self, client: TestClient) -> None:
        response = client.put("/api/settings/secrets", json={"key": "aws", "value": "x"})

        assert response.status_code == 400

    def test_secret_can_be_deleted(self, client: TestClient, fake_keyring) -> None:
        client.put("/api/settings/secrets", json={"key": "openai", "value": "sk-x"})
        client.delete("/api/settings/secrets/openai")

        assert client.get("/api/settings").json()["keys_present"]["openai"] is False


class TestSources:
    def test_empty_initially(self, client: TestClient) -> None:
        assert client.get("/api/sources").json() == []

    def test_lists_a_created_source(self, client: TestClient, source: Source) -> None:
        body = client.get("/api/sources").json()

        assert len(body) == 1
        assert body[0]["title"] == "Test source"

    def test_never_exposes_the_filesystem_path(self, client: TestClient, source: Source) -> None:
        body = client.get(f"/api/sources/{source.id}").json()

        assert "path" not in body
        assert "C:/media" not in str(body)

    def test_missing_source_is_404(self, client: TestClient) -> None:
        assert client.get("/api/sources/nope").status_code == 404

    def test_non_youtube_url_is_rejected(self, client: TestClient) -> None:
        response = client.post("/api/sources/youtube", json={"url": "https://vimeo.com/12345"})

        assert response.status_code == 400

    def test_unsupported_upload_type_is_rejected(self, client: TestClient) -> None:
        response = client.post(
            "/api/sources/upload",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )

        assert response.status_code == 415
        assert "supported" in response.json()["detail"]["message"]


class TestJobs:
    def test_create_and_fetch(self, client: TestClient, source: Source) -> None:
        created = client.post("/api/jobs", json={"source_id": source.id})

        assert created.status_code == 201
        job_id = created.json()["id"]

        fetched = client.get(f"/api/jobs/{job_id}").json()
        assert fetched["status"] == "queued"
        assert fetched["source"]["title"] == "Test source"

    def test_overrides_are_applied(self, client: TestClient, source: Source) -> None:
        response = client.post(
            "/api/jobs",
            json={
                "source_id": source.id,
                "settings": {"provider": "ollama", "max_clips": 3},
            },
        )

        assert response.json()["provider"] == "ollama"

    def test_missing_source_is_404(self, client: TestClient) -> None:
        response = client.post("/api/jobs", json={"source_id": "nope"})

        assert response.status_code == 404

    def test_inverted_durations_are_rejected(self, client: TestClient, source: Source) -> None:
        response = client.post(
            "/api/jobs",
            json={
                "source_id": source.id,
                "settings": {"min_duration_s": 90, "max_duration_s": 20},
            },
        )

        assert response.status_code == 400

    def test_cancel_a_queued_job(self, client: TestClient, source: Source) -> None:
        job_id = client.post("/api/jobs", json={"source_id": source.id}).json()["id"]

        response = client.post(f"/api/jobs/{job_id}/cancel")

        assert response.status_code == 200
        assert client.get(f"/api/jobs/{job_id}").json()["status"] == "cancelled"

    def test_cancelling_a_finished_job_conflicts(self, client: TestClient, source: Source) -> None:
        job = store.create_job(Job(id=new_id(), source_id=source.id, status="done"))

        assert client.post(f"/api/jobs/{job.id}/cancel").status_code == 409

    def test_retry_requeues_a_failed_job(self, client: TestClient, source: Source) -> None:
        job = store.create_job(Job(id=new_id(), source_id=source.id, status="failed", error="boom"))

        response = client.post(f"/api/jobs/{job.id}/retry")

        assert response.status_code == 200
        assert response.json()["status"] == "queued"
        assert response.json()["error"] is None

    def test_retrying_a_running_job_conflicts(self, client: TestClient, source: Source) -> None:
        job = store.create_job(Job(id=new_id(), source_id=source.id, status="running"))

        assert client.post(f"/api/jobs/{job.id}/retry").status_code == 409

    def test_missing_job_is_404(self, client: TestClient) -> None:
        assert client.get("/api/jobs/nope").status_code == 404
        assert client.post("/api/jobs/nope/cancel").status_code == 404
        assert client.post("/api/jobs/nope/retry").status_code == 404


class TestManualHighlights:
    @pytest.fixture
    def waiting_job(self, client: TestClient, source: Source, monkeypatch) -> Job:
        response = client.post(
            "/api/jobs",
            json={
                "source_id": source.id,
                "settings": {
                    "provider": "manual",
                    "language": "es",
                    "max_clips": 3,
                    "min_duration_s": 20,
                    "max_duration_s": 60,
                },
            },
        )
        assert response.status_code == 201
        job = store.get_job(response.json()["id"])
        workspace = paths.job_work_dir(job.id)
        workspace.mkdir(parents=True)
        (workspace / "audio.wav").write_bytes(b"already prepared")
        (workspace / "silences.json").write_text("[]", encoding="utf-8")
        Transcript(
            words=[Word(text=f"word{i}.", start=i * 3.0, end=i * 3.0 + 1) for i in range(25)],
            language="es",
            model="small",
        ).save(workspace / "transcript.json")
        monkeypatch.setattr("autoclip.pipeline.runner.prepare.generate_thumbnails", lambda *a: None)
        monkeypatch.setattr(
            "autoclip.pipeline.runner.build_provider",
            lambda *a: pytest.fail("manual jobs must not contact a provider"),
        )
        runner = PipelineRunner(job, source)
        assert runner.settings.whisper.language == "es"
        assert runner.settings.clips.max_clips == 3
        with pytest.raises(HighlightsPending):
            asyncio.run(runner.run())
        return store.get_job(job.id)

    @staticmethod
    def payload(end: int = 12) -> str:
        return json.dumps(
            {
                "clips": [
                    {
                        "start_word_index": 1,
                        "end_word_index": end,
                        "title": "Title",
                        "hook": "Invented hook",
                        "reason": "Good moment",
                        "score": 90,
                        "description": "Draft description",
                    }
                ]
            }
        )

    def test_waits_durably_and_provides_transcript(self, client: TestClient, waiting_job: Job):
        assert waiting_job.awaiting_highlights
        assert store.next_queued_job() is None
        assert client.get(f"/api/jobs/{waiting_job.id}").json()["status"] == "awaiting_highlights"
        instructions = client.get(f"/api/jobs/{waiting_job.id}/manual-highlights").json()
        assert "zero-based" in instructions["prompt"]
        assert len(client.get(instructions["download_url"]).json()["words"]) == 25
        events = client.get(f"/api/jobs/{waiting_job.id}/events")
        assert '"status":"awaiting_highlights"' in events.text

    def test_invalid_submission_keeps_waiting(self, client: TestClient, waiting_job: Job):
        response = client.post(
            f"/api/jobs/{waiting_job.id}/manual-highlights", json={"json_text": self.payload(50)}
        )
        assert response.status_code == 400
        assert "Invalid word range" in response.json()["detail"]
        assert store.get_job(waiting_job.id).awaiting_highlights
        assert not store.list_clips(waiting_job.id)

    def test_submit_once_and_resume_without_provider(
        self, client: TestClient, waiting_job: Job, source: Source, monkeypatch
    ):
        text = self.payload()
        response = client.post(
            f"/api/jobs/{waiting_job.id}/manual-highlights", json={"json_text": text}
        )
        assert response.json() == {"submitted": 1, "accepted": 1}
        assert (
            client.post(
                f"/api/jobs/{waiting_job.id}/manual-highlights", json={"json_text": text}
            ).status_code
            == 409
        )
        job = store.get_job(waiting_job.id)
        assert job.status == "queued" and job.current_stage == "highlights"
        clips = client.get(f"/api/jobs/{job.id}/clips").json()
        assert clips[0]["hook"].startswith("word")
        assert clips[0]["hook"] != "Invented hook"
        assert clips[0]["description"] == "Draft description"
        assert (paths.job_work_dir(job.id) / "manual-candidates.json").read_text(
            encoding="utf-8"
        ) == text

        runner = PipelineRunner(job, source)
        monkeypatch.setattr(runner, "_stage_reframe", lambda *_: {})
        monkeypatch.setattr(runner, "_stage_export", lambda *_: None)
        assert len(asyncio.run(runner.run())) == 1
        assert store.get_job(job.id).status == "done"

    def test_cancel_and_retry_waiting_job(self, client: TestClient, waiting_job: Job):
        assert client.post(f"/api/jobs/{waiting_job.id}/cancel").json()["status"] == "cancelled"
        assert client.post(f"/api/jobs/{waiting_job.id}/retry").json()["status"] == "queued"
        retried = store.get_job(waiting_job.id)
        assert retried.current_stage != WAITING_HIGHLIGHTS_STAGE
        assert store.next_queued_job().id == waiting_job.id

    def test_simultaneous_submissions_only_resume_once(self, client: TestClient, waiting_job: Job):
        def submit():
            return client.post(
                f"/api/jobs/{waiting_job.id}/manual-highlights",
                json={"json_text": self.payload()},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(lambda _: submit(), range(2)))
        assert sorted(statuses) == [200, 409]
        assert len(store.list_clips(waiting_job.id)) == 1

    def test_job_settings_preserve_fallback_secrets(
        self, client: TestClient, source: Source, no_keyring
    ):
        config.set_secret("anthropic", "test-secret")
        job = Job(id=new_id(), source_id=source.id, settings=config.Settings().model_dump())
        runner = PipelineRunner(job, source)
        assert config.get_secret("anthropic", runner.settings) == "test-secret"


class TestCleanup:
    @pytest.fixture
    def finished(self, client: TestClient, tmp_path):
        downloads = tmp_path / "Downloads"
        outputs = tmp_path / "Exports"
        settings = config.Settings()
        settings.ingest.media_directory = str(downloads)
        settings.export.output_directory = str(outputs)
        source_id = new_id()
        managed = downloads / source_id / "source.mp4"
        managed.parent.mkdir(parents=True)
        managed.write_bytes(b"managed copy")
        original = tmp_path / "original.mp4"
        original.write_bytes(b"original")
        source = store.create_source(Source(id=source_id, type="upload", path=str(managed)))
        job = store.create_job(
            Job(
                id=new_id(),
                source_id=source.id,
                status="done",
                settings=settings.model_dump(mode="json"),
            )
        )
        clip = Clip(id=new_id(), job_id=job.id, start_s=0, end_s=30, title="Example")
        store.replace_clips(job.id, [clip])
        output = outputs / job.id / "clip.mp4"
        output.parent.mkdir(parents=True)
        output.write_bytes(b"finished clip")
        store.create_export(
            Export(id=new_id(), clip_id=clip.id, path=str(output), size_bytes=output.stat().st_size)
        )
        workspace = paths.job_work_dir(job.id)
        (workspace / "captions").mkdir(parents=True)
        (workspace / "captions" / "temp.ass").write_text("temp", encoding="utf-8")
        (workspace / "audio.wav").write_bytes(b"temporary")
        (workspace / "transcript.json").write_text("{}", encoding="utf-8")
        return job, source, managed, original, output, workspace, clip

    def test_cleanup_keeps_outputs_and_original_then_removes_managed_copy(
        self, client: TestClient, finished
    ):
        job, _, managed, original, output, workspace, _ = finished
        response = client.post(f"/api/jobs/{job.id}/cleanup", json={"delete_source": False})
        assert response.status_code == 200
        assert not (workspace / "audio.wav").exists()
        assert not (workspace / "captions").exists()
        assert (workspace / "transcript.json").exists()
        assert managed.exists() and output.exists() and original.exists()
        response = client.post(f"/api/jobs/{job.id}/cleanup", json={"delete_source": True})
        assert response.json()["source_removed"] is True
        assert not managed.exists()
        assert output.read_bytes() == b"finished clip"
        assert original.read_bytes() == b"original"
        assert client.get(f"/api/jobs/{job.id}/cleanup").json()["source_available"] is False
        assert client.post("/api/jobs", json={"source_id": job.source_id}).status_code == 409

    def test_cleanup_removes_readonly_caption_file(self, client: TestClient, finished):
        job, _, _, _, _, workspace, _ = finished
        caption = workspace / "captions" / "temp.ass"
        os.chmod(caption, stat.S_IREAD)
        try:
            response = client.post(f"/api/jobs/{job.id}/cleanup", json={"delete_source": False})
            assert response.status_code == 200
            assert "captions" in response.json()["removed"]
            assert response.json()["skipped"] == []
            assert not caption.exists()
        finally:
            if caption.exists():
                os.chmod(caption, stat.S_IREAD | stat.S_IWRITE)

    def test_inaccessible_scratch_directory_is_skipped(
        self, client: TestClient, finished, monkeypatch: pytest.MonkeyPatch
    ):
        job, _, _, _, _, workspace, _ = finished
        scandir = os.scandir

        def inaccessible(path):
            if Path(path) == workspace / "captions":
                raise PermissionError("cannot scan captions")
            return scandir(path)

        monkeypatch.setattr(os, "scandir", inaccessible)
        response = client.post(f"/api/jobs/{job.id}/cleanup", json={"delete_source": False})
        assert response.status_code == 200
        assert any("cannot scan captions" in item for item in response.json()["skipped"])
        assert (workspace / "captions" / "temp.ass").exists()

    @pytest.mark.skipif(os.name == "nt", reason="Unix directory permissions are required")
    def test_cleanup_removes_restricted_directories(self, client: TestClient, finished):
        job, _, _, _, _, workspace, _ = finished
        captions = workspace / "captions"
        nested = captions / "nested"
        nested.mkdir()
        (nested / "temp.ass").write_text("nested", encoding="utf-8")
        os.chmod(nested, stat.S_IREAD | stat.S_IEXEC)
        os.chmod(captions, stat.S_IREAD)
        try:
            response = client.post(f"/api/jobs/{job.id}/cleanup", json={"delete_source": False})
            assert response.status_code == 200
            assert response.json()["skipped"] == []
            assert response.json()["removed_bytes"] == len(b"temporary") + len(b"tempnested")
            assert not captions.exists()
        finally:
            if captions.exists():
                os.chmod(captions, stat.S_IRWXU)
            if nested.exists():
                os.chmod(nested, stat.S_IRWXU)

    @pytest.mark.skipif(os.name == "nt", reason="Creating symlinks may require privileges")
    def test_cleanup_rejects_symlink_in_restricted_directory(self, client: TestClient, finished):
        job, _, _, original, _, workspace, _ = finished
        captions = workspace / "captions"
        (captions / "link").symlink_to(original)
        os.chmod(captions, stat.S_IREAD)
        try:
            response = client.post(f"/api/jobs/{job.id}/cleanup", json={"delete_source": False})
            assert response.status_code == 200
            assert any("symbolic link" in entry for entry in response.json()["skipped"])
            assert original.read_bytes() == b"original"
            assert captions.exists()
        finally:
            os.chmod(captions, stat.S_IRWXU)

    def test_shared_source_is_never_deleted(self, client: TestClient, finished):
        job, source, managed, _, output, _, _ = finished
        store.create_job(Job(id=new_id(), source_id=source.id, status="failed"))
        response = client.post(f"/api/jobs/{job.id}/cleanup", json={"delete_source": True})
        assert response.json()["source_removed"] is False
        assert "Another job" in response.json()["source_message"]
        assert managed.exists() and output.exists()

    def test_unmanaged_source_and_export_inside_scratch_are_protected(
        self, client: TestClient, finished, tmp_path
    ):
        job, source, managed, original, output, workspace, clip = finished
        outside_source = store.create_source(Source(id=new_id(), type="upload", path=str(original)))
        outside_job = store.create_job(Job(id=new_id(), source_id=outside_source.id, status="done"))
        outside_clip = Clip(id=new_id(), job_id=outside_job.id, start_s=0, end_s=10)
        store.replace_clips(outside_job.id, [outside_clip])
        store.create_export(Export(id=new_id(), clip_id=outside_clip.id, path=str(output)))
        response = client.post(f"/api/jobs/{outside_job.id}/cleanup", json={"delete_source": True})
        assert response.json()["source_removed"] is False
        assert original.exists()

        nested_export = workspace / "captions" / "saved.mp4"
        nested_export.write_bytes(b"protected")
        store.create_export(Export(id=new_id(), clip_id=clip.id, path=str(nested_export)))
        response = client.post(f"/api/jobs/{job.id}/cleanup", json={"delete_source": False})
        assert response.json()["skipped"]
        assert nested_export.read_bytes() == b"protected"
        assert managed.exists() and output.exists()

    def test_cannot_clean_unfinished_job(self, client: TestClient, finished):
        job, _, managed, _, _, workspace, _ = finished
        store.update_job(job.id, status="running")
        assert (
            client.post(f"/api/jobs/{job.id}/cleanup", json={"delete_source": True}).status_code
            == 409
        )
        assert managed.exists() and (workspace / "audio.wav").exists()


class TestClips:
    @pytest.fixture
    def job_with_clips(self, source: Source) -> Job:
        job = store.create_job(Job(id=new_id(), source_id=source.id, status="done"))
        store.replace_clips(
            job.id,
            [
                Clip(
                    id=new_id(),
                    job_id=job.id,
                    rank=rank,
                    start_s=rank * 60.0,
                    end_s=rank * 60.0 + 40.0,
                    start_word=rank * 100,
                    end_word=rank * 100 + 80,
                    title=f"Clip {rank}",
                    score=90 - rank,
                )
                for rank in (1, 2, 3)
            ],
        )
        return job

    def test_list_clips_for_a_job(self, client: TestClient, job_with_clips: Job) -> None:
        clips = client.get(f"/api/jobs/{job_with_clips.id}/clips").json()

        assert len(clips) == 3
        assert [c["rank"] for c in clips] == [1, 2, 3]
        assert clips[0]["duration_s"] == pytest.approx(40.0)

    def test_reexport_uses_current_configured_folder(
        self, client: TestClient, job_with_clips: Job, tmp_path, monkeypatch
    ) -> None:
        from autoclip.api import clips as clips_api
        from autoclip.api.schemas import WordOut

        output = tmp_path / "chosen-output"
        assert (
            client.put(
                "/api/settings", json={"export": {"output_directory": str(output)}}
            ).status_code
            == 200
        )
        clip = store.list_clips(job_with_clips.id)[0]

        async def words(_clip_id):
            return [WordOut(text="Hello", start=clip.start_s, end=clip.start_s + 0.5)]

        def render(request, **_kwargs):
            request.destination.parent.mkdir(parents=True, exist_ok=True)
            request.destination.write_bytes(b"finished")

        monkeypatch.setattr(clips_api, "clip_words", words)
        monkeypatch.setattr(clips_api, "_crop_path_for", lambda *_args: None)
        monkeypatch.setattr(clips_api.export_module, "export_clip", render)
        response = client.post(
            f"/api/clips/{clip.id}/export",
            json={"ratio": "9:16", "style": "bold_pop", "write_srt": False},
        )
        assert response.status_code == 201
        assert Path(store.get_export(response.json()["id"]).path).is_relative_to(output)
        assert client.get(response.json()["download_url"]).content == b"finished"

    def test_patch_title_and_status(self, client: TestClient, job_with_clips: Job) -> None:
        clip_id = client.get(f"/api/jobs/{job_with_clips.id}/clips").json()[0]["id"]

        response = client.patch(
            f"/api/clips/{clip_id}", json={"title": "Renamed", "status": "kept"}
        )

        assert response.status_code == 200
        assert response.json()["title"] == "Renamed"
        assert response.json()["status"] == "kept"

    def test_inverted_trim_is_rejected(self, client: TestClient, job_with_clips: Job) -> None:
        clip_id = client.get(f"/api/jobs/{job_with_clips.id}/clips").json()[0]["id"]

        response = client.patch(f"/api/clips/{clip_id}", json={"start_s": 90.0, "end_s": 30.0})

        assert response.status_code == 400

    def test_caption_style_is_persisted(self, client: TestClient, job_with_clips: Job) -> None:
        clip_id = client.get(f"/api/jobs/{job_with_clips.id}/clips").json()[0]["id"]

        response = client.patch(
            f"/api/clips/{clip_id}/captions", json={"caption_style": "karaoke_fill"}
        )

        assert response.status_code == 200
        assert response.json()["caption_style"] == "karaoke_fill"

    def test_unknown_caption_style_is_rejected(
        self, client: TestClient, job_with_clips: Job
    ) -> None:
        clip_id = client.get(f"/api/jobs/{job_with_clips.id}/clips").json()[0]["id"]

        response = client.patch(
            f"/api/clips/{clip_id}/captions", json={"caption_style": "explosion"}
        )

        assert response.status_code == 400

    def test_missing_clip_is_404(self, client: TestClient) -> None:
        assert client.get("/api/clips/nope").status_code == 404
        assert client.patch("/api/clips/nope", json={"title": "x"}).status_code == 404
        assert client.get("/api/clips/nope/crop-path").status_code == 404

    def test_crop_path_is_404_before_reframe(self, client: TestClient, job_with_clips: Job) -> None:
        # The review player treats this as "fall back to a centre crop", which
        # is what the renderer does for these clips too.
        clip_id = client.get(f"/api/jobs/{job_with_clips.id}/clips").json()[0]["id"]

        assert client.get(f"/api/clips/{clip_id}/crop-path").status_code == 404

    def test_crop_path_is_served_when_present(
        self, client: TestClient, job_with_clips: Job, autoclip_home
    ) -> None:
        from autoclip.pipeline.reframe.croppath import centre_crop
        from autoclip.pipeline.runner import JobWorkspace

        clip = client.get(f"/api/jobs/{job_with_clips.id}/clips").json()[0]
        path = centre_crop(1920, 1080, clip["duration_s"])
        path.save(JobWorkspace(job_with_clips.id).crop_path(clip["id"]))

        body = client.get(f"/api/clips/{clip['id']}/crop-path").json()

        assert body["source_width"] == 1920
        assert body["source_height"] == 1080
        assert len(body["segments"]) == 1
        # The client needs these to position the video; a missing field means a
        # silently centre-cropped preview that disagrees with the export.
        segment = body["segments"][0]
        assert {"start_s", "end_s", "width", "height", "keyframes", "fit"} <= segment.keys()

    def test_words_need_a_transcript(self, client: TestClient, job_with_clips: Job) -> None:
        # The job has clips but no transcript on disk, which is exactly the
        # state a partially-restored workspace would be in.
        clip_id = client.get(f"/api/jobs/{job_with_clips.id}/clips").json()[0]["id"]

        assert client.get(f"/api/clips/{clip_id}/words").status_code == 404


class TestProviderStatus:
    def test_reports_every_provider(self, client: TestClient, fake_keyring) -> None:
        statuses = client.get("/api/providers/status").json()

        assert {s["name"] for s in statuses} == {
            "anthropic",
            "openai",
            "gemini",
            "ollama",
        }

    def test_missing_key_is_reported_as_unavailable(self, client: TestClient, fake_keyring) -> None:
        statuses = {s["name"]: s for s in client.get("/api/providers/status").json()}

        assert statuses["anthropic"]["has_key"] is False
        assert statuses["anthropic"]["available"] is False

    def test_ollama_never_requires_a_key(self, client: TestClient) -> None:
        statuses = {s["name"]: s for s in client.get("/api/providers/status").json()}

        assert statuses["ollama"]["requires_key"] is False


class TestEventStream:
    def test_finished_job_streams_a_snapshot_and_closes(
        self, client: TestClient, source: Source
    ) -> None:
        job = store.create_job(Job(id=new_id(), source_id=source.id, status="done", progress=1.0))

        with client.stream("GET", f"/api/jobs/{job.id}/events") as response:
            assert response.status_code == 200
            body = "".join(response.iter_text())

        # A client opening the stream after completion must still learn the
        # final state rather than hanging on an empty connection.
        assert "snapshot" in body
        assert "done" in body

    def test_missing_job_is_404(self, client: TestClient) -> None:
        assert client.get("/api/jobs/nope/events").status_code == 404


class TestSecretsNeverLeak:
    def test_settings_response_has_no_secret_values(self, client: TestClient, fake_keyring) -> None:
        for key in ("anthropic", "openai", "gemini"):
            client.put("/api/settings/secrets", json={"key": key, "value": f"sk-{key}-DEADBEEF"})

        payload = str(client.get("/api/settings").json())

        assert "DEADBEEF" not in payload

    def test_config_file_has_no_secrets_when_keyring_works(
        self, client: TestClient, fake_keyring, autoclip_home
    ) -> None:
        client.put("/api/settings/secrets", json={"key": "anthropic", "value": "sk-DEADBEEF"})
        client.put("/api/settings", json={"whisper": {"model": "medium"}})

        from autoclip import paths

        assert "DEADBEEF" not in paths.config_path().read_text(encoding="utf-8")
        assert config.get_secret("anthropic") == "sk-DEADBEEF"
