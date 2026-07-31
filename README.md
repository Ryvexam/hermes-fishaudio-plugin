# hermes-fishaudio-plugin

[![test](https://github.com/Ryvexam/hermes-fishaudio-plugin/actions/workflows/test.yml/badge.svg)](https://github.com/Ryvexam/hermes-fishaudio-plugin/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![Hermes Agent plugin](https://img.shields.io/badge/Hermes%20Agent-plugin-6f42c1)](https://github.com/NousResearch/hermes-agent)
[![No core patches](https://img.shields.io/badge/core%20files-not%20patched-brightgreen)](SECURITY.md)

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
| Streaming | Implements `TTSProvider.stream()` for live/streaming consumers, in addition to the standard file-based `synthesize()`. Both share one code path (`_prepare()`) so behavior never drifts between them. |
| Voice listing | `list_voices()` calls Fish Audio's `/model` endpoint (`self_only=true` — your own saved voices) and merges in any configured voice aliases. |
| Input validation | Empty text and text over Fish Audio's ~5000-char limit are rejected locally with a clear error, before any network call. |
| **Voice aliases** | Name a `reference_id` once (`tts.fishaudio.voices.<alias>`), then use the friendly name everywhere — `voice=`, inside a preset, or from a tool call. |
| **Presets** | Named bundles of voice/model/temperature/prosody (`tts.fishaudio.presets.<name>`) — e.g. one per agent personality. Selected via `preset=`; explicit call-time args still win over a preset's own defaults. |
| **Zero-shot voice cloning** | Point `tts.fishaudio.clone.audio_path` at a local sample (+ optional transcript) to clone a voice without a pre-uploaded Fish Audio voice ID. Config-only — never settable from a tool call. |
| **Response cache** | Opt-in local cache (`tts.fishaudio.cache`) keyed by the exact request body — skips the API call entirely for repeated text+voice+model combos (e.g. standard greetings). Explicit-order LRU eviction (not filesystem-mtime-based — some filesystems, overlayfs especially, don't have the resolution to order fast successive writes correctly). |
| **Daily character budget** | Optional local spend guard (`tts.fishaudio.daily_char_budget`), independent of whatever cap you set on the Fish Audio account itself. |
| **Automatic retry** | Transient network errors and 5xx responses retry with backoff (`tts.fishaudio.max_retries`, default 2); a 4xx never retries. |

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
    voice: ""               # your Fish Audio reference_id, or a name from `voices:` below
    temperature: 0.7
    top_p: 0.7
    mp3_bitrate: 128        # 64 | 128 | 192
    latency: normal         # low | balanced | normal
    # api_base: https://api.fish.audio   # override only for a self-hosted/proxy endpoint
    # timeout: 60
    # max_retries: 2

    # Friendly names for reference_ids — use these anywhere a voice is
    # accepted (voice=, inside a preset, or a tool call's voice=).
    voices:
      jarvis: "<fish-audio-reference-id>"
      martin: "<fish-audio-reference-id>"

    # Named bundles — one per agent personality, for example. Selected
    # via preset= (config default, synthesize()/stream() kwarg, or a
    # text_to_speech tool call's **extra). Explicit call-time args
    # (voice=, model=, ...) still win over a preset's own values.
    presets:
      jarvis:
        voice: jarvis
        model: s2.1-pro
        temperature: 0.6
      martin:
        voice: martin
        model: s1
        temperature: 0.5
        latency: low

    # Zero-shot cloning from a local sample instead of a pre-uploaded
    # Fish Audio voice — config-only (see Security model).
    # clone:
    #   audio_path: ~/.hermes/tts/jarvis-sample.wav
    #   text: "transcript of the sample, improves cloning quality"

    # Opt-in local response cache — skips the API call for a repeated
    # exact text+voice+model combination.
    # cache:
    #   enabled: true
    #   dir: ~/.hermes/tts_cache/fishaudio
    #   max_entries: 500

    # Optional local spend guard, independent of any cap set on the
    # Fish Audio account itself. 0 = unlimited (default).
    # daily_char_budget: 20000
```

Or select it interactively via `hermes tools` → Text-to-Speech → Fish Audio.

### Example: per-agent voices via a tool call

Once `voices`/`presets` are configured, an agent can request its own
personality's voice without touching config:

```
text_to_speech(text="...", preset="jarvis")
```

## Security model

| Concern | Handling |
|---|---|
| API key | Only `FISH_AUDIO_API_KEY` (env) is ever used for auth. A `text_to_speech` tool call cannot supply or override it. |
| Tool-call override | `**extra` from a tool call is **allow-listed** (`temperature`, `top_p`, `sample_rate`, `mp3_bitrate`, `opus_bitrate`, `latency`, `chunk_length`, `normalize`, `volume`, `language`, `preset` — nothing else passes through, deny-by-default) — `authorization`, `api_base`, `headers`, and the `model` header can never be set from a tool call, only from env/config. See `test_malicious_extra_does_not_reach_headers_or_url` in the test suite. |
| Preset selection is safe | `preset` only *selects* a named object the operator already defined in config — a tool call can't invent or modify a preset's contents. |
| Clone sample path is config-only | `tts.fishaudio.clone.audio_path` is never reachable from `**extra` — a tool call can't make this plugin read an arbitrary local file. See `test_extra_cannot_supply_audio_path`. |
| Error reporting | API error messages are redacted (`_redact()`) before being raised — the API key and configured voice/reference id are stripped so they can't leak into agent-visible tool output or logs. |
| Private voice data | Don't commit private voice/reference IDs, clone samples, or generated private audio samples. The cache dir contains synthesized audio — treat it like any other local data if it might include sensitive text. |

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

MIT — see [LICENSE](LICENSE). Free to use, modify, and redistribute
(including commercially), as long as the copyright notice — crediting
**Ryvexam** as the original author — stays in copies and substantial
portions of the software.
