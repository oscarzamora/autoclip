import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'

import { api, formatDuration } from '../api'
import { ErrorNote } from '../components/ErrorNote'
import { useJobStream } from '../useJobStream'

/** Stage order and labels, mirroring autoclip.pipeline.Stage. */
const STAGES = [
  { key: 'prepare', label: 'Prepare', note: 'Extracting audio and thumbnails' },
  { key: 'transcribe', label: 'Transcribe', note: 'Word-level timing' },
  { key: 'highlights', label: 'Highlights', note: 'Choosing the moments worth cutting' },
  { key: 'reframe', label: 'Reframe', note: 'Tracking the speaker into vertical' },
  { key: 'captions', label: 'Captions', note: 'Building subtitle timing' },
  { key: 'export', label: 'Export', note: 'Rendering clips' },
] as const

export function JobProgress() {
  const { jobId } = useParams()
  const navigate = useNavigate()
  const { job, progress, setJob } = useJobStream(jobId)
  const [cancelling, setCancelling] = useState(false)
  const [actionError, setActionError] = useState<Error | null>(null)

  useEffect(() => {
    if (job?.status === 'done') {
      // A short hold so the completed state is legible rather than a flash.
      const timer = setTimeout(() => navigate(`/jobs/${job.id}/clips`), 900)
      return () => clearTimeout(timer)
    }
  }, [job?.status, job?.id, navigate])

  if (!job) {
    return <p className="pt-24 text-sm text-ink-500">Loading…</p>
  }

  const activeIndex = STAGES.findIndex(
    (s) => s.key === (job.current_stage === 'awaiting_highlights' ? 'highlights' : job.current_stage),
  )
  const percent = Math.round((job.status === 'running' ? (progress?.overall ?? job.progress) : job.progress) * 100)

  const cancel = async () => {
    setCancelling(true)
    setActionError(null)
    try {
      setJob(await api.cancelJob(job.id))
    } catch (err) {
      setActionError(err as Error)
    } finally {
      setCancelling(false)
    }
  }

  const retry = async () => {
    setActionError(null)
    try {
      await api.retryJob(job.id)
      window.location.reload()
    } catch (err) {
      setActionError(err as Error)
    }
  }

  return (
    <div className="pt-14">
      <div className="rise flex flex-wrap items-baseline justify-between gap-6 border-b border-ink-800 pb-6">
        <div className="min-w-0">
          <p className="eyebrow">{job.status}</p>
          <h1 className="mt-2 max-w-3xl truncate font-display text-[clamp(1.75rem,4vw,3rem)] leading-tight text-ink-100">
            {job.source?.title || 'Untitled'}
          </h1>
          {job.source && (
            <p className="numeric mt-2 text-xs text-ink-500">
              {formatDuration(job.source.duration_s)}
              {job.source.width ? ` · ${job.source.width}×${job.source.height}` : ''} ·{' '}
              {job.provider}
            </p>
          )}
        </div>

        <div className="flex items-baseline gap-8">
          <span className="numeric font-display text-[clamp(2.5rem,6vw,4rem)] leading-none text-sodium-500">
            {percent}
            <span className="text-2xl text-ink-600">%</span>
          </span>
          {(job.status === 'running' || job.status === 'queued' || job.status === 'awaiting_highlights') && (
            <button onClick={cancel} disabled={cancelling} className="btn btn-ghost">
              {cancelling ? 'Cancelling…' : 'Cancel'}
            </button>
          )}
          {(job.status === 'failed' || job.status === 'cancelled') && (
            <button onClick={retry} className="btn btn-primary">
              Retry
            </button>
          )}
          {job.status === 'done' && (
            <button onClick={() => navigate(`/jobs/${job.id}/clips`)} className="btn btn-primary">
              Review clips
            </button>
          )}
        </div>
      </div>

      {job.error && (
        <div className="mt-8 max-w-3xl">
          {job.status === 'failed' && (
            <p className="mb-3 text-sm font-medium text-ink-100">
              Processing stopped. No further stages will run.
            </p>
          )}
          <ErrorNote error={new Error(job.error)} />
          <p className="mt-3 text-xs text-ink-500">
            Retrying resumes from the stage that failed — finished stages are not redone.
          </p>
        </div>
      )}

      {actionError && (
        <div className="mt-8 max-w-3xl">
          <ErrorNote error={actionError} onDismiss={() => setActionError(null)} />
        </div>
      )}

      {job.status === 'awaiting_highlights' && <ManualHighlights jobId={job.id} />}

      <ol className="mt-12 max-w-3xl">
        {STAGES.map((stage, index) => {
          // A failed job stopped *at* current_stage, so that stage must read as
          // failed rather than as still running — otherwise the checklist claims
          // work is in progress while the banner says it died.
          const failedHere =
            (job.status === 'failed' || job.status === 'cancelled') && index === activeIndex

          const state =
            job.status === 'done' || (activeIndex >= 0 && index < activeIndex)
              ? 'done'
              : failedHere
                ? 'stopped'
                : index === activeIndex && job.status === 'running'
                  ? 'active'
                  : 'pending'

          const fraction =
            state === 'done' ? 1 : state === 'active' ? (progress?.stageProgress ?? 0) : 0

          return (
            <li
              key={stage.key}
              className="rise grid grid-cols-[2.5rem_1fr] items-start gap-x-5 border-b border-ink-850 py-5"
              style={{ animationDelay: `${index * 55}ms` }}
            >
              <span
                className={[
                  'numeric pt-0.5 text-xs',
                  state === 'done'
                    ? 'text-signal-good'
                    : state === 'stopped'
                      ? 'text-signal-bad'
                      : state === 'active'
                        ? 'text-sodium-500'
                        : 'text-ink-600',
                ].join(' ')}
              >
                {state === 'done' ? '✓' : state === 'stopped' ? '✕' : String(index + 1).padStart(2, '0')}
              </span>

              <div>
                <div className="flex flex-wrap items-baseline justify-between gap-x-4">
                  <span
                    className={[
                      'text-[0.9375rem]',
                      state === 'pending' ? 'text-ink-600' : 'text-ink-100',
                    ].join(' ')}
                  >
                    {stage.label}
                  </span>
                  <span
                    className={`text-xs ${state === 'stopped' ? 'text-signal-bad' : 'text-ink-500'}`}
                  >
                    {state === 'stopped'
                      ? job.status === 'cancelled'
                        ? 'cancelled here'
                        : 'failed here'
                      : state === 'active'
                        ? (progress?.message ?? stage.note)
                        : stage.note}
                  </span>
                </div>

                {/* A hairline that fills. No track chrome — the rule below the
                    row already provides the container. */}
                <div className="mt-3 h-px w-full bg-ink-800">
                  <div
                    className="h-px origin-left bg-sodium-500 transition-transform duration-500 ease-[cubic-bezier(0.16,1,0.3,1)]"
                    style={{ transform: `scaleX(${fraction})` }}
                  />
                </div>
              </div>
            </li>
          )
        })}
      </ol>
    </div>
  )
}

function ManualHighlights({ jobId }: { jobId: string }) {
  const [instructions, setInstructions] = useState<Awaited<ReturnType<typeof api.manualInstructions>> | null>(null)
  const [text, setText] = useState('')
  const [error, setError] = useState<Error | null>(null)
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)
  const [result, setResult] = useState<{ submitted: number; accepted: number } | null>(null)

  useEffect(() => {
    api.manualInstructions(jobId).then(setInstructions).catch(setError)
  }, [jobId])

  const submit = async () => {
    setBusy(true)
    setError(null)
    try {
      setResult(await api.submitManualHighlights(jobId, text))
    } catch (err) {
      setError(err as Error)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="mt-10 max-w-3xl border border-ink-700 p-6">
      <h2 className="font-display text-2xl text-ink-100">Choose highlights with Copilot Cowork</h2>
      {result ? (
        <div className="mt-4 space-y-3 text-sm text-ink-200">
          <p>
            Accepted {result.accepted} of {result.submitted} suggestions. Overlapping, excess, or
            unsuitable-duration clips may be dropped; boundaries can be adjusted. Hooks use the
            actual transcript opening. Rendering continues automatically.
          </p>
          <button className="btn btn-primary" onClick={() => window.location.reload()}>
            View progress
          </button>
        </div>
      ) : (
        <>
          <p className="mt-4 text-sm leading-relaxed text-ink-300">
            1. Download the transcript and attach it in Cowork. 2. Copy the prompt below into
            Cowork. 3. Paste its JSON response here and continue. Sharing the transcript with
            Cowork sends its contents to that service; transcription and rendering stay local.
          </p>
          {instructions && (
            <>
              <a className="btn btn-ghost mt-4" href={instructions.download_url} download>
                Download transcript
              </a>
              <p className="mt-3 break-all text-xs text-ink-500">
                Local file: {instructions.transcript_path}
              </p>
              <label className="mt-5 block text-sm text-ink-200">
                Cowork prompt
                <textarea className="field mt-2 min-h-32 w-full text-sm" readOnly value={instructions.prompt} />
              </label>
              <button
                className="btn btn-ghost mt-2"
                onClick={() => {
                  void navigator.clipboard.writeText(instructions.prompt).then(() => setCopied(true))
                    .catch(() => setError(new Error('Select and copy the prompt above manually.')))
                }}
              >
                {copied ? 'Copied' : 'Copy prompt'}
              </button>
            </>
          )}
          <label className="mt-5 block text-sm text-ink-200">
            Paste Cowork JSON
            <textarea
              className="field mt-2 min-h-48 w-full font-mono text-xs"
              value={text}
              onChange={(event) => setText(event.target.value)}
              placeholder={'{"clips": [...]}'}
            />
          </label>
          {error && <div className="mt-4"><ErrorNote error={error} /></div>}
          <button className="btn btn-primary mt-4" disabled={busy || !text.trim()} onClick={submit}>
            {busy ? 'Validating…' : 'Continue to render'}
          </button>
        </>
      )}
    </section>
  )
}
