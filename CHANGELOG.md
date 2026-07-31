# Changelog

## 1.1.0 — 2026-07-31

Customization and reliability release.

- **Voice aliases** (`tts.fishaudio.voices`): friendly names for
  reference_ids, usable anywhere a voice is accepted.
- **Presets** (`tts.fishaudio.presets`): named voice/model/prosody
  bundles, selectable via `preset=` including from a `text_to_speech`
  tool call (safe — a preset is a pre-defined config object, a tool
  call only selects one by name).
- **Zero-shot cloning from a local sample** (`tts.fishaudio.clone`):
  sends Fish Audio's `references` field from a local audio file +
  transcript. Config-only, never reachable from a tool call.
- **Opt-in local response cache** (`tts.fishaudio.cache`): skips the
  API call for a repeated exact text+voice+model combination. Uses an
  explicit append-only order index for LRU eviction rather than
  filesystem mtime — some filesystems (overlayfs especially) don't
  have the resolution to order fast successive writes correctly, which
  silently broke naive mtime-based eviction during testing.
- **Daily character budget** (`tts.fishaudio.daily_char_budget`):
  optional local spend guard, independent of any cap on the account
  itself.
- **Automatic retry with backoff** (`tts.fishaudio.max_retries`,
  default 2) on transient network errors and 5xx responses; 4xx never
  retries.
- `stream()` now shares all validation/resolution logic with
  `synthesize()` via a common `_prepare()` step, and — unlike the
  initial release — genuinely streams incrementally again (an early
  draft of the caching support accidentally made it buffer the full
  response first, which would have defeated the point of streaming).
- 85 unit tests (up from 47), all still mocked, no network/API key
  required.

## 1.0.0 — 2026-07-31

Initial release.

- `TTSProvider` implementation: `synthesize()` and `stream()` against
  Fish Audio's `/v1/tts` endpoint.
- Models: `s1`, `s2-pro`, `s2.1-pro`, `s2.1-pro-free`.
- Formats: mp3, wav, opus, pcm — validated against Fish Audio's own
  format set (not Hermes core's, which lacks pcm).
- Voice cloning via `reference_id` (config keys `voice`/`reference_id`/
  `voice_id` all accepted).
- Voice listing via `GET /model?self_only=true`.
- Config-driven defaults for temperature, top_p, sample_rate,
  mp3_bitrate, latency, language, chunk_length, normalize, speed,
  volume — all overridable per tool call through an explicit allow-list.
- API key/endpoint isolation: never settable from a tool call, only
  from env/config. See `SECURITY.md`.
- Error message redaction (API key, configured voice id).
- Local input validation (non-empty text, ~5000-char limit) before any
  network call.
- Output file extension auto-corrected to match the resolved format.
- 47 unit tests, no network/API key required to run them.
