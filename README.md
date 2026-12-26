# AutoClip

**Open-source, local-first AI video clipper.** Turn long videos into captioned,
reframed short clips for review.

[![CI](https://github.com/oscarzamora/autoclip/actions/workflows/ci.yml/badge.svg)](https://github.com/oscarzamora/autoclip/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11 | 3.12](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue.svg)](https://www.python.org/)

## About this fork

This project is a fork of [artbyjazi/autoclip](https://github.com/artbyjazi/autoclip),
building on its local-first video clipping pipeline. The original project's MIT
copyright and license are retained.

Enhancements in this version include:

- **Manual AI-assisted highlights:** pause after transcription, share the
  transcript and prompt with Copilot Cowork or another compatible tool, and
  paste its JSON response back. Cowork is not a direct API integration.
- **More choice:** manual selection is the web UI default; automatic selection
  with Ollama, Anthropic, Gemini, and OpenAI-compatible providers remains available.
- **YouTube review workflow:** optional description drafts and a
  [step-by-step Windows guide](README-YOUTUBE.md).
- **Storage controls:** choose separate source and export folders, clean up
  temporary files, and optionally remove managed source copies.
- **Easier setup and review:** Windows launcher, language options, expanded
  configuration and privacy documentation, and additional tests.

Paste a YouTube link or drop a file. AutoClip transcribes it, helps select highlights with your choice of tool, reframes the clips, burns in captions, and exports MP4s for review.

AutoClip currently needs speech with word-level timestamps to select clips; it
does not rank instrumental music. If transcription finds no usable words, the
job stops before highlight selection. Recognition can miss speech or singing:
try a larger Whisper model or check the audio track if needed. Detection may
take time on long recordings.

The fully local provider option needs no uploads or subscription. Cowork and
hosted provider options have their own account, privacy, and pricing terms.

---

## Why this exists

Existing open-source clippers stop at "works on my machine" — no UI, janky reframing, ugly captions. AutoClip ships the whole loop: ingest → clips → review → export.

Ways to run it:

- **Manual handoff** — the web UI calls this **Copilot Cowork (manual)**.
  Download the transcript, use the supplied prompt with Copilot Cowork or another
  tool that can process it and return the requested JSON, then paste the response
  back. No Cowork account is required by AutoClip itself. See
  [the Windows walkthrough](README-YOUTUBE.md).
- **Automatic, local** — select the configured Ollama provider for local
  highlight selection.
- **Automatic, hosted** — configure Anthropic, Gemini, or an OpenAI-compatible
  endpoint such as OpenAI, OpenRouter, Groq, DeepSeek, or a local LM Studio server.

Automatic cloud providers receive transcript text, not video or audio. With the
manual handoff, you choose what to share and where; service terms and costs
depend on the tool. A locally hosted provider processes selection locally, but
downloading videos or models still requires network access. Use only material
you have permission to process.

## Status

Working end to end: ingest, transcription, highlight detection across four providers, speaker-tracked reframing, four caption styles, export at three aspect ratios, and the full review UI. Verified on real footage — see [what "verified" means](#what-has-and-hasnt-been-verified).

Pre-1.0. The reframe quality bar hasn't been validated against a fixed golden set yet, which is the gate for tagging v0.1.0.

## Requirements

| | |
|---|---|
| **Git** | To clone the source checkout. Alternatively, download the repository ZIP from GitHub and extract it. |
| **Python** | 3.11 or 3.12 — **not 3.13.** MediaPipe publishes no 3.13 wheels and the reframe stage needs it. |
| **ffmpeg** | A *full* build with `libass` and `libx264`. Both `ffmpeg` and `ffprobe` on PATH. See below — the default package is the wrong one on macOS and Windows. |
| **Node** | 20+, to build the UI. Not needed at runtime. |
| **uv** | The Python environment and package manager used below. A standard virtual environment and pip are an alternative. |
| **GPU** | Optional. A supported NVIDIA GPU may accelerate transcription and encoding; CPU works too. |
| **Disk and network** | Space for source videos, exports, working files and models. First-time model downloads and YouTube downloads require Internet access. |

`autoclip doctor` checks all of this and tells you exactly what to fix. Run it before anything else.

### Installing ffmpeg correctly

Captions are burned in with **libass**, and on two platforms the obvious package doesn't include it. It installs cleanly, then fails to burn a single caption.

**macOS** — Homebrew split the formula; the plain one is a reduced build:

```bash
brew install ffmpeg-full
```

If you already installed the plain one: `brew unlink ffmpeg && brew link --force --overwrite ffmpeg-full`.

**Windows** — install the *full* build, not `Gyan.FFmpeg.Essentials`:

```bash
winget install Gyan.FFmpeg
```

**Linux** — the distro package is fine:

```bash
sudo apt install ffmpeg
```

## Quickstart

Install Git, [Python 3.11 or 3.12](https://www.python.org/downloads/),
[Node.js 20+](https://nodejs.org/), [uv](https://docs.astral.sh/uv/getting-started/installation/),
and FFmpeg with `ffprobe`, `libass`, and `libx264` as above. Reopen your
terminal after installation so the commands are on `PATH`.

In a terminal, clone the repository and build the frontend:

```bash
git clone https://github.com/oscarzamora/autoclip.git
cd autoclip
uv venv --python 3.11
uv pip install -e ".[dev]"
cd frontend
npm ci
npm run build
cd ..
uv run --no-sync autoclip doctor
uv run --no-sync autoclip serve
```

Open `http://127.0.0.1:8000`; leave the terminal running and stop the server
with Ctrl+C when finished. On Windows, after installation you can also start
from the project root using `.\AutoClip.ps1`. See the
[Windows setup and YouTube walkthrough](README-YOUTUBE.md) for detailed steps.

If you don't use uv, create and activate a Python 3.11/3.12 virtual environment
with `python -m venv .venv`, then run `pip install -e ".[dev]"`. On Windows,
activate it with `.\.venv\Scripts\Activate.ps1`; on macOS/Linux, use
`source .venv/bin/activate`. With that environment active, use `autoclip doctor`
and `autoclip serve` instead of the `uv run --no-sync` commands above.

### Add a provider

For automatic selection, configure a provider in **Settings** and select
**Automatic (configured provider)** when starting a job. For a hosted provider,
paste a key in **Settings → Keys**, or:

```bash
uv run --no-sync autoclip config set-secret anthropic
```

Keys normally go into your OS keyring — Credential Manager, Keychain, or Secret
Service. If no keyring backend exists, AutoClip falls back to storing them in
`config.json` and warns in the UI and `doctor`. Never share or commit that file.

For a fully local setup, install [Ollama](https://ollama.com) and pull a model instead:

```bash
ollama pull llama3.1:8b
```

Clip quality tracks model quality closely. A 7B model returns valid JSON full of mediocre picks; a frontier model is noticeably better at spotting a real hook. That's the honest trade for running offline.

### Optional extras

```bash
uv pip install -e ".[gpu]"
```

CUDA runtime libraries for NVIDIA GPUs. Install these if `doctor` reports that CTranslate2 can't see your GPU — pip puts them somewhere the OS loader doesn't search, and AutoClip registers the location itself. On macOS this deliberately installs nothing: there's no CUDA there, and Apple Silicon takes the CPU path.

```bash
uv pip install -e ".[diarization]"
```

Speaker diarization via WhisperX — what lets the reframe stage cut to whoever is talking in a multi-person video. Pulls PyTorch (large), and needs a HuggingFace token plus acceptance of the gated pyannote model licences.

### Docker

An alternative installation using Docker, which builds the UI and installs
the runtime dependencies in an image:

```bash
docker compose -f docker/compose.yaml up --build
```

```bash
docker compose -f docker/compose.yaml --profile gpu up --build autoclip-gpu
```

The GPU variant needs a compatible NVIDIA driver and container runtime. Select
one service at a time; both publish the same port. Docker Compose keeps job
data in its `autoclip-data` volume.

## Make your first YouTube clip

1. Start AutoClip and open `http://127.0.0.1:8000`. In **Settings**, choose
   download and export folders if you don't want the defaults. For automatic
   selection, also configure and check a provider; the manual workflow does not
   need one.
2. On the home page, paste a YouTube URL you have permission to process. Open
   **Options**, choose **Copilot Cowork (manual)** or **Automatic (configured
   provider)**, set language and clip limits, and start the job.
3. For manual selection, wait for **awaiting highlights**, download the
   transcript, copy the supplied prompt into your chosen tool, and paste its
   complete JSON response back into AutoClip. The transcript is shared with any
   external service you choose. Automatic jobs do not need this handoff.
4. Review the rendered clips and captions. Adjust trims and mark clips to keep;
   export again to apply changes. MP4s are saved to the configured export
   directory, in a job-specific folder. Publishing is manual.

YouTube can block downloads or require a signed-in browser; see
[troubleshooting](#troubleshooting). For a detailed manual example, see
[the Windows walkthrough](README-YOUTUBE.md).

## CLI

The CLI supports automatic-provider jobs. The manual transcript handoff is
available in the web UI:

| command | does |
|---|---|
| `autoclip doctor` | check this machine and explain what's missing |
| `autoclip serve` | start the web app |
| `autoclip clip <url\|file>` | run the whole pipeline and export |
| `autoclip jobs` | list recent jobs |
| `autoclip providers` | check which providers are reachable |
| `autoclip styles` | list caption presets |
| `autoclip config show` | print settings |
| `autoclip update-ytdlp` | update yt-dlp after a YouTube change |

### Caption styles

| style | look |
|---|---|
| `bold_pop` | chunky white, heavy outline, spoken word grows and turns yellow |
| `karaoke_fill` | words fill with colour exactly as they're spoken |
| `clean_lower` | minimal lower third, no animation |
| `boxed` | high-contrast text on a solid block |

Fonts are bundled under the SIL Open Font License, so nothing is fetched at runtime.

## Troubleshooting

Everything here is a real failure hit during development, not hypothetical.

**`autoclip doctor` says Python is wrong.** You're on 3.13. MediaPipe has no wheels for it. `uv venv --python 3.11`.

**Transcription fails with "Library cublas64_12.dll is not found".** The CUDA runtime libraries aren't installed. `uv pip install -e ".[gpu]"`. AutoClip registers their location itself — pip installs them somewhere the OS loader doesn't search, which is why the error is so unhelpful.

**"Requested int8_float16 compute type, but the target device does not support..."** Clear `whisper.compute_type` in `~/.autoclip/config.json` and let AutoClip choose. It queries the backend for what's actually supported rather than guessing from your GPU model.

**Captions don't appear in exports, or ffmpeg says "No such filter: ass".** Your ffmpeg has no libass. `doctor` reports this and prints the right command for your platform. On macOS that means `brew install ffmpeg-full`, not `brew install ffmpeg`; on Windows the full Gyan build, not "essentials".

**YouTube downloads fail with a bot check.** As of 2026, YouTube blocks most anonymous downloads and proof-of-origin tokens no longer clear it. Set **Settings → Ingest → cookies from browser** to a browser you're signed into, and **close that browser** first — it locks its cookie database while running. Uploading a file always works and needs none of this.

**Exports are slower than expected.** Check `doctor` for GPU encoding. A build can list `h264_nvenc` and still be unusable if your driver is older than the NVENC API it was compiled against; AutoClip probes this and falls back to CPU encoding, which is identical quality and just slower.

**No sound in the review player.** Click **Test audio** under the player. It measures the actual signal leaving the video element and tells you whether the problem is in AutoClip or between your browser and your speakers.

**Captions appear twice.** The MP4 has captions burned into the picture. If a
player automatically loads the matching optional SRT, disable its subtitle
track; on a publishing platform, check whether automatic captions are also
enabled. Uncheck **Include SRT** when re-exporting if a sidecar is not needed.
Existing SRT files are not removed automatically.

## Data and privacy

By default, AutoClip keeps its database, configuration, source copies, working
files and exports under `~/.autoclip/`. `AUTOCLIP_HOME` can change this root;
download and export folders can also be configured independently. Retained
transcripts, crop paths and job metadata support review and retries. Successful
jobs can remove temporary audio and captions without deleting those records.
Syncing any of these folders to a cloud service shares their contents with that
service. See [the architecture](docs/ARCHITECTURE.md#data-and-resumption) and
[security guidance](SECURITY.md).

### Configuration

The app creates `config.json` under the data root when settings are saved; no
configuration file needs to be downloaded or created before first use. Open
**Settings** in the UI to set the transcription language, clip duration and
count, the YouTube cookie browser, folders, export options, and any automatic
provider or key. Folder fields require absolute paths and are saved when you
press Enter or leave the field.

To find or inspect the configuration from the project root:

```bash
uv run --no-sync autoclip config path
uv run --no-sync autoclip config show
```

For reference, these are example settings; prefer the UI to edit them, and do
not replace an existing configuration with this partial example:

```json
{
  "whisper": { "model": "small", "language": "" },
  "clips": { "min_duration_s": 20, "max_duration_s": 90, "max_clips": 10 },
  "ingest": { "media_directory": "", "cookies_from_browser": "" },
  "export": { "output_directory": "", "write_srt": false }
}
```

An empty language enables detection, and empty folder values use the defaults.
Set the cookie browser only when needed and only for content you are authorized
to access. See the [Windows walkthrough](README-YOUTUBE.md#folders-and-disk-space)
for folder behavior and [provider setup](#add-a-provider) for automatic models.

`config show` omits secrets, but the file itself can contain plaintext fallback
keys if an OS keyring is unavailable. Treat configuration files and transcripts
as private. On Windows the default data root is `%USERPROFILE%\.autoclip`; on
macOS/Linux it is `~/.autoclip`. `AUTOCLIP_HOME` takes precedence over the
optional local location marker. Existing job paths are not automatically
relocated when you change folder settings.

## How it works

```
ingest → prepare → transcribe → highlights → reframe → captions → export
```

The pipeline caches reusable artifacts under the data root's `work/{job_id}/`.
Retries reuse available artifacts; missing ones may need to be regenerated.
Two decisions carry most of the design:

**Highlight detection returns word indices, not timestamps.** Timing is looked up from measured word timings afterwards. Model output is validated, but can still be wrong and needs review.

**Crop paths never interpolate across a cut.** Shots are detected first and framed independently. Panning through an edit is the most obvious sign of an auto-reframed video.

[ARCHITECTURE.md](docs/ARCHITECTURE.md) covers the rest, including why several odd-looking choices exist.

## What has and hasn't been verified

**Has been:** the full pipeline on real talking-head footage, asserted end to end — 1080×1920 h264/yuv420p output, AAC at −14 LUFS, crop segments tiling each clip without gaps, captions burned in, framing correctly following a cut to a second speaker. Run it yourself:

```bash
AUTOCLIP_E2E_MEDIA=/path/to/clip.mp4 pytest -m e2e
```

**Hasn't been:** the §6.4 reframe acceptance bar — no visible jitter, no cut-off faces, speaker on screen ≥95% of speaking time — against a fixed three-video golden set. The mechanics have unit coverage, but "looks right on footage I picked" isn't the bar. This is the gate for v0.1.0.

Also unverified: whether the clip *picks* are good. That's a judgement call about your material and your model, and no test settles it.

## Non-goals

Deliberate, not oversights:

- **No direct posting** to TikTok/Instagram/YouTube. Their APIs are approval-gated; AutoClip exports files.
- **No cloud version, no accounts, no telemetry.**
- **No timeline editor** beyond trim handles and caption edits.
- **No DRM circumvention**, ever.

## Contributing

Prompts and caption styles are the highest-leverage places to start, and neither needs deep knowledge of the codebase — `backend/autoclip/prompts/highlight_v1.txt` is plain text and affects output quality more than most code changes. See [CONTRIBUTING.md](docs/CONTRIBUTING.md).

## Legal

AutoClip depends on [yt-dlp](https://github.com/yt-dlp/yt-dlp). **Only download content you own or have the rights to process.** AutoClip contains no workarounds for DRM or paywalled content and never will.

## License

Project code is MIT — see [LICENSE](LICENSE). Bundled Anton, Inter, Archivo,
and Instrument Serif fonts are separately licensed under the SIL Open Font
License; see their [copyright notices and license](backend/autoclip/assets/fonts/OFL.txt).
Dependencies, downloaded models, external services and content have their own
licenses and terms.

This project builds on [artbyjazi/autoclip](https://github.com/artbyjazi/autoclip);
the original copyright notice is retained in the MIT license.
