# Security

## Reporting a vulnerability

Please **don't** open a public issue for a security problem. Use GitHub's
[private vulnerability reporting](https://github.com/oscarzamora/autoclip/security/advisories/new)
instead, and I'll respond as quickly as I can.

## What AutoClip does with your data

Worth stating plainly, because "local-first" is easy to claim and easy to get wrong:

- **Video and audio are processed locally.** Automatic cloud LLM providers receive transcript text, not video or audio. Ollama runs locally; if you use the manual Copilot Cowork workflow, you choose whether to share a transcript with that service. Video downloads and model downloads also require network access.
- **API keys live in your OS keyring** (Credential Manager, Keychain, Secret Service), not in `config.json`. If no keyring backend exists, AutoClip falls back to a file **and tells you so** in the UI and in `autoclip doctor`. It will not silently downgrade.
- **No telemetry, no analytics, no phone-home.** There is no code that contacts a server AutoClip's authors control.
- **Data is stored under `~/.autoclip/` by default**, including the database, settings, and working files. `AUTOCLIP_HOME`, a relocated data folder, custom download or export folders, the legacy `~/.clipforge/` directory, and shared model caches can place data elsewhere. Deleting the default directory does not necessarily remove those files or credentials stored in the OS keyring.

## Before publishing a Git repository

Review the changes and untracked files you intend to commit, as well as commit
history and author email addresses. Git ignore rules do not protect files that
are already tracked, files added with `git add -f`, or data already present in
history. Keep transcripts, media, cookie exports, credentials, and local
configuration out of commits, including data stored in custom directories.

## Running it safely

AutoClip **has no authentication**. It binds to `127.0.0.1` by default, and it should stay that way.

Serving it on `0.0.0.0`, or publishing the Docker port beyond loopback, exposes an unauthenticated API that can read any file path the process can reach and execute ffmpeg against it. If you genuinely need remote access, put it behind a reverse proxy that terminates TLS and handles authentication.

## Scope

In scope: anything that lets a third party read your media, exfiltrate your API keys, or execute code through a crafted input file, URL, or API request.

Out of scope: the consequences of deliberately binding to a public interface, and anything requiring an attacker who already has local access to your user account.

## Supported versions

AutoClip is pre-1.0. Fixes land on `main`; there are no backported release branches yet.
