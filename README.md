# hermes-fishaudio-plugin

A [Hermes Agent](https://github.com/NousResearch/hermes-agent)-native
[Fish Audio](https://fish.audio) text-to-speech provider, implemented
entirely through Hermes's public `TTSProvider` plugin API
(`agent/tts_provider.py`). No Hermes core files are patched or
monkey-patched.

Tracked in [NousResearch/hermes-agent#70068](https://github.com/NousResearch/hermes-agent/issues/70068).

## What it provides

| Capability | Description |
|---|---|
| TTS provider | Registers `fishaudio` via `PluginContext.register_tts_provider()`. |
| Voice cloning | Supports Fish Audio `reference_id` (accepted under `voice`, `reference_id`, or `voice_id` in config — pick whichever name you're already used to). |
| Models | `s1`, `s2-pro`, `s2.1-pro`, `s2.1-pro-free`, with `max_text_length` exposed per model. |
| Formats | MP3, WAV, Opus, **PCM**. Validated against Fish Audio's own format set rather than Hermes core's `resolve_output_format()`, which doesn't know about `pcm` and would silently downgrade it to mp3. Output file extension is corrected to match the resolved format if the caller's path doesn't already match. |
| Controls | temperature, top_p, sample_rate, mp3_bitrate, latency, speed/volume (via prosody), language, chunk_length, normalize. |
| Streaming | Implements `TTSProvider.stream()` for live/streaming consumers, in addition to the standard file-based `synthesize()`. |
| Voice listing | `list_voices()` calls Fish Audio's `/model` endpoint (`self_only=true` — your own saved voices, not the full public catalog). |
| Input validation | Empty text and text over Fish Audio's ~5000-char limit are rejected locally with a clear error, before any network call. |

## Install

```bash
hermes plugins install Ryvexam/hermes-fishaudio-plugin
```

Add your key to the active Hermes profile's `.env`:

```env
FISH_AUDIO_API_KEY=your_key_here
```

(Get one at https://fish.audio/app/api-keys.)

Then configure it in `~/.hermes/config.yaml`:

```yaml
tts:
  provider: fishaudio
  fishaudio:
    model: s1              # s1 | s2-pro | s2.1-pro | s2.1-pro-free
    voice: ""               # your Fish Audio reference_id — blank = model default
    temperature: 0.7
    top_p: 0.7
    mp3_bitrate: 128        # 64 | 128 | 192
    latency: normal         # low | balanced | normal
    # api_base: https://api.fish.audio   # override only for a self-hosted/proxy endpoint
    # timeout: 60
```

Or select it interactively via `hermes tools` → Text-to-Speech → Fish Audio.

## Security model

| Concern | Handling |
|---|---|
| API key | Only `FISH_AUDIO_API_KEY` (env) is ever used for auth. A `text_to_speech` tool call cannot supply or override it. |
| Tool-call override | `**extra` from a tool call is **allow-listed** (`temperature`, `top_p`, `sample_rate`, `mp3_bitrate`, `opus_bitrate`, `latency`, `chunk_length`, `normalize`, `volume`, `language` — nothing else passes through, deny-by-default) — `authorization`, `api_base`, `headers`, and the `model` header can never be set from a tool call, only from env/config. See `test_malicious_extra_does_not_reach_headers_or_url` in the test suite. |
| Error reporting | API error messages are redacted (`_redact()`) before being raised — the API key and configured voice/reference id are stripped so they can't leak into agent-visible tool output or logs. |
| Private voice data | Don't commit private voice/reference IDs or generated private audio samples. |

## Testing

```bash
pip install pytest requests
pytest tests/
```

No API key or network access needed — all HTTP calls are mocked.
`tests/conftest.py` stubs Hermes's `agent.tts_provider` module (mirrors
the real ABC's contract) so the suite doesn't need a full hermes-agent
install; if that ABC's contract changes upstream, the stub needs a
matching update.

## Repo layout

`plugin.yaml` and `__init__.py` sit at the repo root (not in a
subfolder) — this matches how `hermes plugins install <ref>` resolves
a plugin when no subdirectory is specified in the install identifier.

## License

MIT — see [LICENSE](LICENSE).
