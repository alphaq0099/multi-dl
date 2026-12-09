# MULTI_DOWNLOADER Roadmap

## Done — AnyPic hardening (v4.9.0 / engine 1.2.0)

- Config isolation (`load_config(read_config=False)`), portable gallery-dl paths.
- System Edge → Chrome → bundled Chromium browser channels; cached launch checks.
- Optional browser engines: Moli (CDP), Camoufox, Scrapling (all opt-in).
- WAL + busy-timeout state DB; missing-file re-download; all-skipped pages archived.
- Homepages → yt-dlp unless `claim_homepages`; direct images → anypic consistently.
- Ranged-GET probing (no second HEAD), quiet embedding, HTML cap, `.part` cleanup.
- Container archive rows (`<slug> (N files)`) plus additive per-file `download_files`
  rows, searchable with `archive --files`.
- CI test matrix: Windows, Linux and macOS.

## Next

- Real-world validation of the optional browser engines on 20–30 JS/lazy-load/protected
  image pages; keep `auto` (Edge/Chromium) as the default.
- Per-file archive UI in the TUI if the CLI/DB rows prove useful in practice.
- Optional per-file archive rows in the Archived tab.

## Later — deferred

### Telegram bot + VPS control

A private, allowlisted Telegram bot that accepts links, enqueues them on a VPS,
runs one worker process, and uploads the finished files back to the chat.

- Bot: commands, allowlist, per-user quotas, status/cancel.
- Worker: reuse `QueueManager` + `QueueDispatcher`; one process, engine limits,
  persistent `data/` and temp `downloads/`.
- Upload: Bot API for small files; Telethon user account or a local Bot API
  server for files above the Bot API limit.
- Security/deployment: systemd/Docker, non-root, secrets in env, URL guard,
  SSRF protection, cleanup, privacy/ToS review (especially for NSFW content).
- Keep the TUI for manual use; the bot is a separate control layer.

### Other

- More aggressive cache/scheduling work if real workloads show a need.
