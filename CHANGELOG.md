# Changelog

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
