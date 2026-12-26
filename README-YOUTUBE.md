# YouTube to Shorts with Copilot Cowork

This Windows walkthrough uses **Copilot Cowork manually for highlight selection**.
AutoClip downloads the video, transcribes it, pauses for a JSON response, then
reframes and exports the clips. The same handoff can be used with another tool
that accepts the transcript and returns the requested JSON; results vary. The UI
currently labels the option “Copilot Cowork (manual)”. Automatic providers are
also available; see the [main README](README.md). Use videos you have permission
to process.

**No automatic provider such as Phi, Foundry Local, or Ollama is required for
this manual workflow.**
Faster-Whisper and MediaPipe are still AI models: they run locally for
transcription and visual tracking. Cowork is a separate service: attaching the
transcript shares its contents with that service and is subject to its own
access, privacy, and cost terms. YouTube downloads and first-time model
downloads need Internet.

## 1. Start AutoClip

After installing as described below, open PowerShell in the project root:

```powershell
.\AutoClip.ps1
```

Open <http://127.0.0.1:8000>. Leave the terminal open while processing. If the
app is already running on that port, open the existing page instead of starting
another server. Stop a server started in the terminal with `Ctrl+C` after its
jobs finish.

The launcher finds the project relative to its own location. If dependencies
do not load after a move, see **Installation or repair** below.

### Folders and disk space

By default, files are stored under `%USERPROFILE%\.autoclip`. You can optionally
configure a OneDrive setup such as:

- **YouTube downloads and copies of uploads:**
  `%USERPROFILE%\OneDrive\Videos\AutoClip\Downloads\<source-id>\`
- **Finished MP4 and SRT exports:**
  `%USERPROFILE%\OneDrive\Videos\AutoClip\Exports\<job-id>\`

In **Settings > Ingest**, change **Download and source folder**; in
**Settings > Export**, change **Export folder**. Enter an absolute path and
press Enter or click outside the field to save. Leave either field empty to use
AutoClip's default under `%USERPROFILE%\.autoclip`. Folders must not overlap.
Each new job retains the export folder configured when it started; a manual
re-export uses the current export folder. Existing files are not moved.

**Delete temporary processing files after successful export** is enabled by
default. It removes the job's extracted WAV, silence map, temporary caption
files and thumbnails, but preserves the source copy, transcript, crop data,
metadata, and finished exports so review and re-export still work. Cleanup is
not run for failed or interrupted jobs, so they can be retried.

When you finish reviewing and exporting, open the job's review page and use
**Clean this job**. Optionally select **Also delete AutoClip's source copy** and
confirm. This deletes the managed copy, not your original uploaded file; it
keeps finished exports. Preview and re-export will no longer work after the
source copy is removed. If another job uses that source, AutoClip keeps it.
The cleanup result shows reclaimed space and any skipped files. Existing
exports, including clips you later discard, are not automatically deleted.

By default, working files, the database, and AutoClip-managed models are under
`%USERPROFILE%\.autoclip`. If a local `location.json` in that directory points
to a relocated data folder, AutoClip uses that folder instead. `AUTOCLIP_HOME`
takes precedence. Shared model caches used by other software may remain elsewhere.
If you select folders inside OneDrive, OneDrive may sync their contents to the
cloud and may use additional storage.

## 2. Start a video

1. Paste your YouTube link into **Paste a link**, or drop a local video file.
2. Open **Options**. Leave **Highlight selection** set to **Copilot Cowork
   (manual)**. Select **Spanish**, **English**, or **Auto-detect** for the
   spoken language. The saved setting is used if you do not select one.
3. Optionally adjust clip count and duration. Click **Start** and wait while
   AutoClip downloads/prepares the video and transcribes it locally.
4. The job pauses at **awaiting highlights**. You can close the page or restart
   the app; the transcript and waiting job are retained. The next job can run
   while this one waits.

The initial download happens before the job progress screen and can take time.
Transcription may also take several minutes or longer, depending on the video
and hardware.

## 3. Ask Cowork for highlights

On the waiting job page:

1. Click **Download transcript**. Alternatively, use the displayed local path;
   the file is `transcript.json` under that job's work folder.
2. Attach the transcript in Cowork. Click **Copy prompt**, paste it into Cowork,
   and submit. The prompt requests clip titles, exact opening words, and short
   YouTube description drafts in the video's language.
3. Paste Cowork's **complete JSON object**, without Markdown code fences, into
   **Paste Cowork JSON** and click **Continue to render**. Click **View
   progress**.

Cowork must use zero-based, inclusive positions in the original `words` array,
not timestamps as indices. AutoClip checks that ranges exist, then adjusts
boundaries and removes overlaps, unsuitable durations, or excess suggestions.
The acceptance message shows how many remain. AutoClip replaces submitted
hooks with the actual transcript opening; the original response is saved as
`manual-candidates.json`. Index validation cannot prove that a clip's title,
description, or meaning is accurate: review the actual video.

If Cowork returns invalid JSON or out-of-range indices, the job stays paused.
Ask Cowork to correct the JSON using the attached transcript and paste it again.
You can cancel a waiting job and retry it later.

## 4. Review, export, and publish

After processing finishes, the app opens the review page. Select each clip and:

1. Watch and listen to it; check the context, opening, ending, framing, and
   captions. Transcription and AI suggestions can be wrong.
2. Review the title in the ranked list and the **YouTube description draft**
   in the editor when Cowork supplied one. Copy and edit the description for
   YouTube. Drafts are not embedded into the MP4 or uploaded automatically;
   clips from older jobs or responses without descriptions have no draft.
3. Adjust trims, captions, style, or aspect ratio if needed. Changes require a
   new export. Mark the desired clips **keep** and click **Export kept**.
   Leave **Include SRT** checked to write matching subtitle files on re-export.
4. Download the MP4 from the review page or find the files in the configured
   export folder, under `<job-id>`. The original automatic render also writes
   SRT when **Settings > Export > Write SRT** is enabled.
5. Upload the reviewed MP4 and enter the title and description in YouTube
   Studio yourself. AutoClip does not publish to YouTube.

Clips are initially rendered before review; exporting again is necessary after
editing. The transcript, original Cowork JSON, descriptions, and other
intermediates are under the data root's `work\<job-id>\`. The default data root
is `%USERPROFILE%\.autoclip`; a `location.json` marker can relocate it, and
`AUTOCLIP_HOME` takes precedence over that marker.
Existing exports remain in their original location until explicitly moved.

## Installation or repair

Open PowerShell in the root of a project checkout containing this guide and
`AutoClip.ps1`. Existing user data and exports are stored separately by default.

Required: Windows, Python 3.11 or 3.12, Node.js 20+, `uv`, and full FFmpeg
with `ffprobe`, `libass`, and `libx264`. Install only missing tools, for example:

```powershell
winget install Git.Git
winget install Python.Python.3.11
winget install OpenJS.NodeJS.LTS
winget install Gyan.FFmpeg
winget install astral-sh.uv
```

Reopen PowerShell after installation. Clone the repository, enter its folder,
check the tools and build the app:

```powershell
git clone https://github.com/oscarzamora/autoclip.git
Set-Location .\autoclip
py -3.11 --version
node --version
ffmpeg -version
ffprobe -version
ffmpeg -hide_banner -filters | Select-String '\bass\b'
ffmpeg -hide_banner -encoders | Select-String '\blibx264\b'
uv venv --python 3.11
uv pip install -e ".[dev]"
Set-Location .\frontend
npm ci
npm run build
Set-Location ..
.\AutoClip.ps1 doctor
.\AutoClip.ps1
```

Open `http://127.0.0.1:8000` and keep PowerShell open. If you already have a
checkout, enter its folder instead of cloning again.

Use the full FFmpeg build if either filter/encoder is missing. `doctor` may
report that an automatic LLM provider is unavailable; that does not block the
manual Cowork workflow. Do fix missing FFmpeg or transcription dependencies.
On the first use, local model assets may download. The launcher sets the backend
path relative to its own location. If your
Python environment itself does not run, recreate it with the commands above;
install `uv pip install -e ".[gpu]"` as well if you use the NVIDIA extras.

## Troubleshooting

- **Transcription fails with `cublas64_12.dll` missing:** the GPU runtime is
  incomplete. From the project root, install the project's GPU dependencies
  with `uv pip install -e ".[gpu]"`, then restart AutoClip. GPU support depends
  on compatible drivers and libraries; CPU transcription is an alternative.
- **Cowork returns no usable clips:** check its indices and the selected
  duration range, then request corrected JSON. AutoClip can refine or discard
  clips; inspect the acceptance count and the finished videos.
- **The app offers an automatic provider instead of the handoff:** select
  **Copilot Cowork (manual)** in Options, and make sure the current server is
  running this updated project build. Automatic providers are optional and
  retain their own setup requirements.
- **YouTube download fails:** check the link and network access. Some videos
  require browser cookies or cannot be downloaded; the Settings page has
  YouTube cookie options. Alternatively, use a permitted local video.
- **Slow or failed export:** check `ffmpeg`, free disk space, and the job error.
  Hardware encoding is optional; AutoClip can use CPU H.264. Retry a failed job
  from its progress page; completed intermediate stages are reused.

The CLI `autoclip clip` uses the configured automatic provider; it is **not**
the manual Cowork workflow described above. Use the web interface for this
pause/paste/resume flow.
