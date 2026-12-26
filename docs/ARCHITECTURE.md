# AutoClip architecture

A single Python process serving a REST API and a compiled React bundle on one
port, with a pipeline that turns long video into short clips.

```
                     ┌──────────────────────────────────────┐
  browser  ◀────────▶│ FastAPI (backend/autoclip/app.py)   │
                     │  · /api/*        REST + SSE          │
                     │  · /*            built React bundle  │
                     └───────────────┬──────────────────────┘
                                     │
                     ┌───────────────▼──────────────────────┐
                     │ JobQueue — one video at a time, FIFO │
                     └───────────────┬──────────────────────┘
                                     │
   ┌─────────────────────────────────▼─────────────────────────────────┐
   │ PipelineRunner                                                    │
   │                                                                   │
   │  prepare → transcribe → highlights → reframe → captions → export  │
   │                                                                   │
   │  each stage writes artifacts to work/{job_id}/                    │
   └───────────────────────────────────────────────────────────────────┘
                                     │
                     ┌───────────────▼──────────────────────┐
                     │ SQLite (~/.autoclip/autoclip.db)   │
                     └──────────────────────────────────────┘
```

For manual selection, the pipeline pauses after transcription. The user
downloads a transcript and prompt, uses an external tool such as Copilot
Cowork, and submits JSON containing zero-based inclusive word indices. The
backend validates the response, saves the accepted clips and resumes the job.
While a job is waiting, the queue can process another. The handoff is not a
Copilot API integration; other tools can be used if they follow the contract.
Automatic selection instead calls the configured provider adapter.

## Why one process

AutoClip is a local tool used by one person at a time. A queue broker, a worker
fleet, and a separate frontend server would each add an install step and a
failure mode in exchange for concurrency nobody needs. A source checkout builds
the frontend and installs the Python package before running `autoclip serve`.

The same reasoning drives the FIFO queue: transcription, face detection, and
encoding each want the entire GPU. Running two jobs at once on a 6 GB card makes
both slower than running them in sequence.

## Layout

```
backend/autoclip/
├── app.py            FastAPI application and static serving
├── cli.py            Typer CLI — doctor, clip, serve, config
├── paths.py          artifact layout under AUTOCLIP_HOME
├── config.py         settings + OS-keyring secrets
├── system.py         environment probing (ffmpeg, GPU, deps)
├── models.py         ML model bundle download and cache
├── cleanup.py        controlled cleanup of disposable job artifacts
├── manual_clips.py   manual response validation and helper workflow
├── api/              REST routers and wire schemas
├── db/               SQLite schema, migrations, row models, CRUD
├── jobs/             queue and SSE broker
├── providers/        LLM adapters behind one Protocol
├── prompts/          versioned prompt text
├── assets/fonts/     bundled OFL caption fonts
└── pipeline/
    ├── ffmpeg.py     probing, running, filtergraph escaping
    ├── transcript.py the shared word-level model
    ├── ingest.py     yt-dlp and file upload
    ├── prepare.py    audio extraction, thumbnails, silence map
    ├── transcribe.py faster-whisper + WhisperX diarization
    ├── boundaries.py sentence snap, duration clamp, silence alignment
    ├── highlights.py windowing, dedupe, ranking
    ├── captions.py   ASS generation and the four presets
    ├── export.py     the render
    ├── runner.py     stage orchestration and resume
    └── reframe/      scenes, faces, tracker, speaker, smoothing, croppath
```

## Load-bearing decisions

### Word indices, not seconds

Highlight detection returns `start_word_index` / `end_word_index`. Timing is
then looked up from measured word timestamps.

Language models can make mistakes with both timestamps and indices. The backend
validates index ranges and looks up timing in the transcript, but users must
still review the selected content.

### Stages are resumable because artifacts are files

Retries reuse available audio, transcript, selected clips and crop paths for
the same job. Missing artifacts are regenerated as needed. Successful cleanup
can remove audio, silence maps, temporary captions and thumbnails while keeping
transcripts and crop paths. New jobs have separate workspaces.

## Data and resumption

The default data root is `~/.autoclip`; `AUTOCLIP_HOME` overrides it, and a
local `location.json` marker can point to a relocated root when the environment
variable is unset. The legacy `~/.clipforge` directory may be adopted.

```
<data-root>/
  autoclip.db       jobs, clips, edits, exports and paths
  config.json       settings; may contain fallback secrets if no keyring exists
  media/            default managed source copies
  work/<job-id>/    transcripts, crop paths and other job artifacts
  exports/          default rendered clips and optional SRT files
  models/           AutoClip-managed model assets
```

Download and export folders may be configured separately. The database stores
paths, so moving data requires accounting for those references; copying only the
MP4s does not restore editable jobs. The optional SRT is a separate subtitle
file: some players can overlay it on already burned-in captions.

### Crop paths never interpolate across a cut

The reframe stage detects shots first and computes a crop path per shot. Panning
through an edit is the single most obvious sign of an auto-reframed video.

### Per-shot segments, concatenated in one filtergraph

ffmpeg filtergraphs cannot change frame size mid-stream, so a clip containing
both a wide two-shot and a tight single can't use one crop. Each shot is trimmed,
cropped independently, scaled to a common output size, and concatenated — all in
a single pass.

Panning within a segment is a piecewise-linear expression over `t` rather than a
`sendcmd` script: it stays in one filtergraph, survives seeking, and can be read
in a log when a render looks wrong.

### Filtergraph paths use bare relative names

Filter option values pass through two unescaping rounds, so a Windows drive
letter needs `C\\:`, not `C\:`. Quoting interacts badly with apostrophes.

Rather than out-escaping this, renders run with ffmpeg's working directory set to
the render workspace and reference `captions.ass` and `fonts` by bare name.
Nothing needs escaping because nothing has a special character in it. Input and
output paths stay absolute — they are ordinary argv arguments, not filtergraph
values.

### Probe capabilities, don't assume them

Two checks look redundant and are not:

- `nvidia-smi` seeing a GPU does not mean CTranslate2 can use it. Missing cuDNN
  is common, and the failure appears at first transcribe.
- `h264_nvenc` appearing in `ffmpeg -encoders` does not mean it encodes. A build
  can require a newer NVENC API than the installed driver provides, and that
  also only surfaces mid-render.

Both are probed functionally, and `autoclip doctor` reports what it actually
tried.

### Compute type follows the hardware

`system.py` queries CTranslate2 for the compute types supported by the selected
device rather than assuming that every GPU supports the same precision.

## Data model

Six tables (`db/schema.py`), migrated by SQLite's `user_version` pragma. Each
migration is append-only: once a user's database is at v3, editing migration 2
silently diverges their schema from a fresh install's.

| table        | holds                                              |
| ------------ | -------------------------------------------------- |
| `sources`    | ingested media and probed metadata                 |
| `jobs`       | pipeline runs, status, progress, settings snapshot |
| `transcripts`| pointer to the transcript JSON, model, diarization  |
| `clips`      | detected clips with boundaries and scores           |
| `clip_edits` | user caption edits, style, ratio                    |
| `exports`    | rendered files                                      |

## Provider abstraction

`providers/base.py` defines an abstract base class. Four adapters implement it; the
OpenAI-compatible one is the widest, because a configurable `base_url` also
covers OpenRouter, Groq, DeepSeek, Together, and any local server.

The retry-with-feedback loop lives in the base class: a schema violation is
retried once with the validation error appended to the prompt. Small local
models fail the contract often enough that this converts most failures into
successes, and it costs nothing when the first response is already valid.

## Concurrency

The pipeline is blocking work (ffmpeg, Whisper, MediaPipe) with one async stage.
It runs in a worker thread with its own event loop, so the web server stays
responsive during a job.

That thread boundary is why the SSE broker marshals every publish through
`call_soon_threadsafe` — calling `put_nowait` on the loop's queues from a worker
thread would corrupt them.

SQLite uses WAL so the pipeline can commit progress while the UI reads.
Connections are per-thread, because `sqlite3` objects cannot be shared.

## Testing

- **Unit** — boundary refinement, ASS generation, crop-path expressions,
  provider JSON handling, escaping.
- **Render** (`-m slow`) — real ffmpeg encodes, asserting on probed output and
  frame hashes. These catch what unit tests cannot: a filtergraph that parses but
  produces the wrong thing, a font libass can't resolve, an encoder flag the
  local build rejects.
- **API** — the real app with its lifespan running, so migrations, broker
  binding, and queue startup are covered.
- **Golden** (`-m golden`) — the §6.4 reframe acceptance bar on a fixed
  three-video set. A release gate.
