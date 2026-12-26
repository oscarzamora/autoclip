"""Write a live, human-readable comparison of manual and Phi highlight jobs."""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime

from . import db, paths
from .db import store
from .manual_clips import _normalized, _seconds_between
from .pipeline.transcript import Transcript


def _overlap(a, b) -> float:
    intersection = max(0.0, min(a.end_s, b.end_s) - max(a.start_s, b.start_s))
    union = max(a.end_s, b.end_s) - min(a.start_s, b.start_s)
    return intersection / union if union > 0 else 0.0


def _clean(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def write_report(manual_id: str) -> bool:
    directory = paths.job_work_dir(manual_id)
    data = json.loads((directory / "comparison.json").read_text(encoding="utf-8"))
    submitted = json.loads((directory / "manual-candidates.json").read_text(encoding="utf-8"))
    manual = store.get_job(manual_id)
    phi = store.get_job(data["original_job_id"])
    if manual is None or phi is None:
        raise ValueError("A benchmark job was not found.")
    transcript = Transcript.load(directory / "transcript.json")
    manual_clips = store.list_clips(manual.id)
    phi_clips = store.list_clips(phi.id)
    failures_path = paths.job_work_dir(phi.id) / "phi-window-failures.json"
    failures = (
        json.loads(failures_path.read_text(encoding="utf-8")) if failures_path.exists() else None
    )
    terminal = {"cancelled", "done", "failed"}
    phi_end = phi.finished_at if phi.status in terminal else datetime.now().astimezone().isoformat()
    elapsed = _seconds_between(data.get("phi_highlight_start_approximate"), phi_end)
    elapsed_text = "unknown" if elapsed is None else f"{elapsed:.0f} seconds"
    if elapsed is not None and phi.status not in terminal:
        elapsed_text += " so far"
    cowork_seconds = data.get("copilot_selection_seconds_user_reported")
    cowork_time = "not supplied" if cowork_seconds is None else f"~{cowork_seconds:g} seconds"
    phi_hooks = 0
    for clip in phi_clips:
        opening = transcript.text_between(clip.start_word, min(clip.end_word, clip.start_word + 24))
        if clip.hook and _normalized(opening).startswith(_normalized(clip.hook)):
            phi_hooks += 1
    overlap_count = sum(
        any(_overlap(manual_clip, phi_clip) >= 0.5 for phi_clip in phi_clips)
        for manual_clip in manual_clips
    )
    phi_summary = (
        f"{len(phi_clips)} saved suggestions; "
        f"{phi_hooks} claimed hooks match their transcript openings"
        if phi.status in terminal
        else "highlight analysis still running; suggestions not yet available"
    )
    overlap_summary = (
        str(overlap_count)
        if phi.status in terminal and phi_clips
        else ("not comparable" if phi.status in terminal else "not yet available")
    )
    comparison_note = (
        "Phi results are unavailable until its highlight stage completes. "
        if phi.status not in terminal
        else (
            "Phi produced no saved suggestions, so a clip-quality comparison is not possible. "
            if not phi_clips
            else ""
        )
    )
    lines = [
        "# Highlight selection comparison",
        "",
        f"- Copilot selection time: {cowork_time} (user-reported, not measured).",
        f"- Phi highlight time: {elapsed_text} (approximate stage start; not total job time).",
        f"- Phi job: {phi.status}; error: {_clean(phi.error or 'none')}.",
        f"- Copilot render job: {manual.status}; error: {_clean(manual.error or 'none')}.",
        f"- Copilot: {data['submitted_candidates']} submitted; "
        f"{data['accepted_clips']} survived boundary and duration validation.",
        f"- Phi: {phi_summary}.",
        (
            f"- Phi window failures recorded: {len(failures['failures'])} of "
            f"{failures['total_windows']} (at least; {failures['source']})."
            if failures
            else "- Phi window failure details: not recorded; inspect the server log."
        ),
        f"- Copilot: {data['hook_matches_opening']} submitted hooks exactly match their "
        "transcript openings, ignoring punctuation and case.",
        f"- Copilot clips overlapping a Phi clip by at least 50% intersection-over-union: "
        f"{overlap_summary}.",
        "",
        comparison_note
        + "Both systems' scores are self-reported, not a measure of actual quality. "
        "Review context, cuts, captions, and accuracy in the video.",
        "",
        "## Copilot suggestions",
        "",
        "| Title | Submitted range | Seconds | Claimed hook matches opening |",
        "| --- | --- | ---: | --- |",
    ]
    for item in data["candidate_checks"]:
        match = "yes" if item["hook_matches_opening"] else "no"
        lines.append(
            f"| {_clean(item['title'])} | {item['start_word_index']}-{item['end_word_index']} "
            f"| {item['duration_seconds']:.1f} | {match} |"
        )
    lines.extend(["", "### Copilot explanations and actual openings", ""])
    for candidate, check in zip(submitted["clips"], data["candidate_checks"], strict=True):
        lines.extend(
            [
                f"**{_clean(check['title'])}** (model score: {candidate.get('score', 'unknown')})",
                f"- Claimed hook: {_clean(check['claimed_hook'])}",
                f"- Actual opening: {_clean(check['transcript_opening'])}",
                f"- Model explanation: {_clean(str(candidate.get('reason') or 'not supplied'))}",
                "",
            ]
        )
    lines.extend(["", "## Phi suggestions", ""])
    if phi_clips:
        for clip in phi_clips:
            opening = transcript.text_between(
                clip.start_word, min(clip.end_word, clip.start_word + 24)
            )
            lines.extend(
                [
                    f"**{_clean(clip.title)}** ({clip.start_s:.1f}-{clip.end_s:.1f} seconds; "
                    f"model score: {clip.score})",
                    f"- Claimed hook: {_clean(clip.hook or 'not supplied')}",
                    f"- Actual opening: {_clean(opening)}",
                    f"- Model explanation: {_clean(clip.reason or 'not supplied')}",
                    "",
                ]
            )
    else:
        lines.append("No saved Phi suggestions.")
    lines.extend(
        [
            "",
            "For claimed hooks and transcript openings, see `comparison.json`. "
            "The rendered Copilot clips use the actual opening words.",
            "",
        ]
    )
    destination = directory / "comparison.md"
    temp = destination.with_suffix(".md.tmp")
    temp.write_text("\n".join(lines), encoding="utf-8")
    temp.replace(destination)
    return manual.status in terminal and phi.status in terminal


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manual_job_id")
    parser.add_argument("--poll", type=float, default=20)
    args = parser.parse_args()
    if args.poll <= 0:
        parser.error("--poll must be positive")
    db.init()
    while True:
        done = write_report(args.manual_job_id)
        if done:
            print(f"Final benchmark: {paths.job_work_dir(args.manual_job_id) / 'comparison.md'}")
            return
        time.sleep(args.poll)


if __name__ == "__main__":
    main()
