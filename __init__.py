"""Fish Audio TTS backend.

A Hermes-native `TTSProvider` plugin for Fish Audio (https://fish.audio) —
implemented purely through the public plugin API described in
``agent/tts_provider.py``. No Hermes core files are patched.

API reference: https://docs.fish.audio/api-reference/endpoint/openapi-v1/text-to-speech
  POST https://api.fish.audio/v1/tts
  Headers: Authorization: Bearer <key>, model: <s1|s2-pro|s2.1-pro|s2.1-pro-free>
  Body (JSON): {text, reference_id, format, temperature, top_p, prosody,
                sample_rate, mp3_bitrate, latency, references, ...}
  Formats: mp3, wav, opus, pcm — validated against this plugin's own
  set, not Hermes core's resolve_output_format() (which doesn't know
  about pcm and would silently downgrade it to mp3).
  Response: chunked binary audio stream in the requested format.

Voice listing: GET https://api.fish.audio/model (paginated; self_only
restricts to the account's own saved/liked voices instead of the entire
public catalog).

Customization surfaces (all config-driven, see README for the full
schema)
--------------------------------------------------------------------
- **Voice aliases** (``tts.fishaudio.voices``): give a Fish Audio
  ``reference_id`` a friendly name once, use the name everywhere after
  — in ``voice=``, in a preset, or from a tool call.
- **Presets** (``tts.fishaudio.presets``): named bundles of
  voice/model/temperature/prosody, e.g. one per agent personality.
  Selected via ``preset=`` — from config, ``synthesize()``/``stream()``
  kwargs, or a ``text_to_speech`` tool call's ``**extra`` (safe: a
  preset is a pre-defined config object the operator wrote, a tool
  call only *selects* one by name, it can't invent one).
- **Zero-shot cloning from a local sample** (``tts.fishaudio.clone``):
  point at a local audio file + its transcript; sent as Fish Audio's
  ``references`` field. Config-only (a file path is not something a
  tool call should ever supply — see Security model).
- **Response cache** (``tts.fishaudio.cache``): skips a real API call
  (and its cost) for text+voice+model combinations already synthesized
  recently — handy for repeated phrases (greetings, standard replies).
- **Daily character budget** (``tts.fishaudio.daily_char_budget``):
  optional local spend guard, independent of whatever cap you set on
  the Fish Audio account itself.
- **Automatic retry**: transient network errors and 5xx responses are
  retried with backoff (``tts.fishaudio.max_retries``); 4xx is not
  (a bad request won't fix itself by retrying).

Security model
---------------
- The credential lives only in ``FISH_AUDIO_API_KEY`` (env, with two
  accepted aliases). It is never accepted from a tool call.
- ``**extra`` (forwarded from the ``text_to_speech`` tool call — i.e.
  agent- or user-influenced input) is explicitly allow-listed in
  :func:`_sanitize_extra`. It can never set/override the Authorization
  header, the API base URL, or the local cache/clone-sample file paths
  — those come only from env/config, never from a tool call, so a
  prompt-injected "extra" argument cannot redirect requests to an
  attacker-controlled endpoint, smuggle a different key, or make the
  plugin read an arbitrary local file.
- Error messages are passed through :func:`_redact` before being
  raised, stripping the API key and the configured reference/voice id
  so they can't leak into agent-visible tool output or logs.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import requests

from agent.tts_provider import TTSProvider

logger = logging.getLogger(__name__)

_API_BASE_DEFAULT = "https://api.fish.audio"
_DEFAULT_MODEL = "s1"
_VALID_MODELS = {"s1", "s2-pro", "s2.1-pro", "s2.1-pro-free"}
_VALID_LATENCY = {"low", "balanced", "normal"}
_VALID_MP3_BITRATE = {64, 128, 192}
_SUPPORTED_FORMATS = {"mp3", "wav", "opus", "pcm"}
_MAX_TEXT_LENGTH = 5000
_DEFAULT_CACHE_DIR = "~/.hermes/tts_cache/fishaudio"
_DEFAULT_MAX_RETRIES = 2

# Keys a `text_to_speech` tool call is allowed to influence. Anything
# outside this set (notably `authorization`, `api_base`, `headers`,
# `model` header override, any local file path) is dropped before it
# ever reaches the outgoing request — see module docstring, "Security
# model". `preset` is safe to allow: it only *selects* a named config
# object the operator already defined, it can't create one.
_ALLOWED_EXTRA_KEYS = frozenset({
    "temperature", "top_p", "sample_rate", "mp3_bitrate", "opus_bitrate",
    "latency", "chunk_length", "normalize", "volume", "language", "preset",
})


def _load_config() -> Dict[str, Any]:
    """Read ``tts.fishaudio`` from config.yaml. Never raises."""
    try:
        from hermes_cli.config import load_config

        cfg = load_config()
        tts = cfg.get("tts") if isinstance(cfg, dict) else None
        section = tts.get("fishaudio") if isinstance(tts, dict) else None
        return section if isinstance(section, dict) else {}
    except Exception as exc:
        logger.debug("Fish Audio: could not load tts.fishaudio config: %s", exc)
        return {}


def _api_key() -> str:
    # FISH_AUDIO_API_KEY is the primary name. FISHAUDIO_API_KEY (no
    # underscore) and FISH_API_KEY (shortened) are accepted as aliases
    # for anyone coming from a different Fish Audio plugin/config.
    for var in ("FISH_AUDIO_API_KEY", "FISHAUDIO_API_KEY", "FISH_API_KEY"):
        value = os.environ.get(var, "").strip()
        if value:
            return value
    return ""


def _config_value(cfg: Dict[str, Any], *names: str, default: Any = None) -> Any:
    """First non-None value among several accepted key aliases in *cfg*."""
    for name in names:
        if cfg.get(name) is not None:
            return cfg[name]
    return default


def _api_base() -> str:
    # Deliberately env/config only — never settable via a tool call's
    # `**extra`, so a prompt-injected argument can't redirect requests.
    override = os.environ.get("FISH_AUDIO_API_BASE", "").strip()
    if override:
        return override.rstrip("/")
    cfg_base = _load_config().get("api_base")
    if isinstance(cfg_base, str) and cfg_base.strip():
        return cfg_base.strip().rstrip("/")
    return _API_BASE_DEFAULT


def _timeout() -> float:
    cfg = _load_config()
    value = cfg.get("timeout")
    try:
        return float(value) if value is not None else 60.0
    except (TypeError, ValueError):
        return 60.0


def _max_retries(cfg: Dict[str, Any]) -> int:
    value = cfg.get("max_retries", _DEFAULT_MAX_RETRIES)
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return _DEFAULT_MAX_RETRIES


def _redact(message: str) -> str:
    """Strip the API key and configured voice/reference id from a string."""
    key = _api_key()
    text = message
    if key:
        text = text.replace(key, "<redacted-api-key>")
    ref = _config_value(_load_config(), "voice", "reference_id", "voice_id")
    if isinstance(ref, str) and ref:
        text = text.replace(ref, "<redacted-voice-id>")
    return text


def _sanitize_extra(extra: Dict[str, Any]) -> Dict[str, Any]:
    """Keep only the allow-listed, non-security-relevant keys from **extra."""
    return {k: v for k, v in extra.items() if k in _ALLOWED_EXTRA_KEYS}


def _ensure_extension(output_path: str, fmt: str) -> str:
    """Return *output_path* with its suffix corrected to match *fmt*.

    The dispatcher normally already picks a matching extension, but a
    direct caller (or a future dispatcher change) might not — writing
    mp3 bytes to a path ending in ``.wav`` would silently mislabel the
    file, so this is defensive, not cosmetic.
    """
    path = Path(output_path)
    wanted = f".{fmt}"
    if path.suffix.lower() == wanted:
        return output_path
    return str(path.with_suffix(wanted))


# ---------------------------------------------------------------------------
# Voice aliases & presets
# ---------------------------------------------------------------------------


def _resolve_voice_alias(name: Optional[str], cfg: Dict[str, Any]) -> Optional[str]:
    """Resolve a friendly ``tts.fishaudio.voices`` name to a raw reference_id.

    Falls through to returning *name* unchanged when it isn't a known
    alias — so a raw Fish Audio reference_id keeps working exactly as
    before, this is purely additive.
    """
    if not name:
        return name
    voices = cfg.get("voices")
    if isinstance(voices, dict) and name in voices:
        return voices[name]
    return name


def _resolve_preset(name: Optional[str], cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Return the named ``tts.fishaudio.presets`` bundle, or {} if unset/unknown."""
    if not name:
        return {}
    presets = cfg.get("presets")
    if isinstance(presets, dict) and isinstance(presets.get(name), dict):
        return presets[name]
    logger.debug("Fish Audio: preset %r not found in tts.fishaudio.presets", name)
    return {}


def _effective_config(cfg: Dict[str, Any], preset_name: Optional[str]) -> Dict[str, Any]:
    """Merge a selected preset over the base ``tts.fishaudio`` config.

    Precedence (lowest to highest): base config < preset. The caller's
    own ``**extra``/``voice``/``model`` kwargs are layered on top of
    this by :func:`_build_body` and :meth:`_resolve_model_header`,
    which already prefer an explicit call-time value over config.
    """
    preset = _resolve_preset(preset_name, cfg)
    if not preset:
        return cfg
    merged = dict(cfg)
    merged.update(preset)
    return merged


# ---------------------------------------------------------------------------
# Zero-shot cloning from a local reference sample (config-only)
# ---------------------------------------------------------------------------


def _clone_reference(cfg: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """Build Fish Audio's ``references`` payload from a local audio sample.

    Config-only (``tts.fishaudio.clone.audio_path``) — deliberately not
    reachable from a tool call's ``**extra``, since accepting a file
    path from agent-influenced input would let a prompt injection make
    this plugin read arbitrary local files.
    """
    clone_cfg = cfg.get("clone")
    if not isinstance(clone_cfg, dict):
        return None
    audio_path = clone_cfg.get("audio_path")
    if not isinstance(audio_path, str) or not audio_path.strip():
        return None

    path = Path(audio_path).expanduser()
    try:
        audio_bytes = path.read_bytes()
    except OSError as exc:
        logger.warning("Fish Audio: could not read clone.audio_path %s: %s", path, exc)
        return None

    entry: Dict[str, Any] = {"audio": base64.b64encode(audio_bytes).decode("ascii")}
    transcript = clone_cfg.get("text")
    if isinstance(transcript, str) and transcript.strip():
        entry["text"] = transcript.strip()
    return [entry]


# ---------------------------------------------------------------------------
# Local response cache (opt-in)
# ---------------------------------------------------------------------------


def _cache_dir(cfg: Dict[str, Any]) -> Path:
    cache_cfg = cfg.get("cache") if isinstance(cfg.get("cache"), dict) else {}
    raw = cache_cfg.get("dir") or _DEFAULT_CACHE_DIR
    return Path(str(raw)).expanduser()


def _cache_enabled(cfg: Dict[str, Any]) -> bool:
    cache_cfg = cfg.get("cache") if isinstance(cfg.get("cache"), dict) else {}
    return bool(cache_cfg.get("enabled", False))


def _cache_key(body: Dict[str, Any], model_header: str) -> str:
    # References/clone audio can be large; hash the body as submitted
    # (already normalized/whitelisted) rather than re-deriving inputs.
    payload = json.dumps({"body": body, "model": model_header}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _cache_get(cfg: Dict[str, Any], key: str, fmt: str) -> Optional[bytes]:
    if not _cache_enabled(cfg):
        return None
    path = _cache_dir(cfg) / f"{key}.{fmt}"
    try:
        return path.read_bytes()
    except OSError:
        return None


_LRU_INDEX_NAME = ".lru_index"


def _cache_put(cfg: Dict[str, Any], key: str, fmt: str, data: bytes) -> None:
    if not _cache_enabled(cfg):
        return
    cache_cfg = cfg.get("cache") if isinstance(cfg.get("cache"), dict) else {}
    max_entries = cache_cfg.get("max_entries", 500)
    directory = _cache_dir(cfg)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{key}.{fmt}").write_bytes(data)
        _touch_lru_index(directory, key)
        _evict_lru(directory, max_entries)
    except OSError as exc:
        logger.debug("Fish Audio: cache write failed: %s", exc)


def _read_lru_index(directory: Path) -> List[str]:
    try:
        lines = (directory / _LRU_INDEX_NAME).read_text().splitlines()
    except OSError:
        return []
    return [line for line in lines if line.strip()]


def _touch_lru_index(directory: Path, key: str) -> None:
    """Append *key* to the LRU order index (most-recent-last).

    Deliberately not filesystem-mtime-based: some filesystems (overlayfs
    in particular, common in containers) round mtime to a granularity
    coarse enough that several writes issued in the same request can
    all land on the exact same timestamp, silently breaking "oldest
    first" ordering. An explicit append-only index has no such
    ambiguity — order is exactly write order.
    """
    entries = [k for k in _read_lru_index(directory) if k != key]
    entries.append(key)
    (directory / _LRU_INDEX_NAME).write_text("\n".join(entries) + "\n")


def _evict_lru(directory: Path, max_entries: Any) -> None:
    try:
        limit = int(max_entries)
    except (TypeError, ValueError):
        return
    if limit <= 0:
        return
    entries = _read_lru_index(directory)
    excess = len(entries) - limit
    if excess <= 0:
        return
    stale_keys, kept_keys = entries[:excess], entries[excess:]
    for stale_key in stale_keys:
        for stale_file in directory.glob(f"{stale_key}.*"):
            try:
                stale_file.unlink()
            except OSError:
                pass
    try:
        (directory / _LRU_INDEX_NAME).write_text("\n".join(kept_keys) + ("\n" if kept_keys else ""))
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Daily character budget (opt-in local spend guard)
# ---------------------------------------------------------------------------


def _budget_state_path(cfg: Dict[str, Any]) -> Path:
    return _cache_dir(cfg).parent / "daily_budget.json"


def _check_and_consume_budget(cfg: Dict[str, Any], char_count: int) -> None:
    """Raise if *char_count* would exceed ``daily_char_budget``. No-op if 0/unset."""
    budget = cfg.get("daily_char_budget", 0)
    try:
        budget = int(budget)
    except (TypeError, ValueError):
        budget = 0
    if budget <= 0:
        return

    today = time.strftime("%Y-%m-%d", time.gmtime())
    state_path = _budget_state_path(cfg)
    used = 0
    try:
        state = json.loads(state_path.read_text())
        if state.get("date") == today:
            used = int(state.get("chars", 0))
    except (OSError, ValueError, json.JSONDecodeError):
        pass

    if used + char_count > budget:
        raise RuntimeError(
            f"Fish Audio daily character budget exceeded: {used}/{budget} used today, "
            f"this call needs {char_count} more. Raise tts.fishaudio.daily_char_budget "
            "or wait until tomorrow (UTC)."
        )

    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({"date": today, "chars": used + char_count}))
    except OSError as exc:
        logger.debug("Fish Audio: could not persist budget usage: %s", exc)


def _build_body(
    text: str,
    *,
    voice: Optional[str],
    fmt: str,
    speed: Optional[float],
    cfg: Dict[str, Any],
    extra: Dict[str, Any],
) -> Dict[str, Any]:
    body: Dict[str, Any] = {"text": text, "format": fmt}

    reference_id = voice or _config_value(cfg, "voice", "reference_id", "voice_id")
    reference_id = _resolve_voice_alias(reference_id, cfg)
    references = _clone_reference(cfg)
    if references:
        # Fish Audio accepts either reference_id (a saved voice) or
        # inline references (zero-shot from a raw sample) — prefer the
        # explicit local sample when configured, since choosing it was
        # a deliberate operator action.
        body["references"] = references
    elif reference_id:
        body["reference_id"] = reference_id

    prosody: Dict[str, Any] = {}
    if speed is not None:
        try:
            prosody["speed"] = float(speed)
        except (TypeError, ValueError):
            pass
    elif cfg.get("speed") is not None:
        try:
            prosody["speed"] = float(cfg["speed"])
        except (TypeError, ValueError):
            pass
    if "volume" in extra:
        try:
            prosody["volume"] = float(extra["volume"])
        except (TypeError, ValueError):
            pass
    elif cfg.get("volume") is not None:
        try:
            prosody["volume"] = float(cfg["volume"])
        except (TypeError, ValueError):
            pass
    if prosody:
        body["prosody"] = prosody

    for key in ("temperature", "top_p", "sample_rate", "chunk_length"):
        value = extra.get(key, cfg.get(key))
        if value is not None:
            body[key] = value

    mp3_bitrate = extra.get("mp3_bitrate", cfg.get("mp3_bitrate"))
    if mp3_bitrate is not None:
        try:
            mp3_bitrate = int(mp3_bitrate)
        except (TypeError, ValueError):
            mp3_bitrate = None
        if mp3_bitrate in _VALID_MP3_BITRATE:
            body["mp3_bitrate"] = mp3_bitrate

    latency = extra.get("latency", cfg.get("latency"))
    if isinstance(latency, str) and latency in _VALID_LATENCY:
        body["latency"] = latency

    normalize = extra.get("normalize", cfg.get("normalize"))
    if normalize is not None:
        body["normalize"] = bool(normalize)

    language = extra.get("language", cfg.get("language"))
    if isinstance(language, str) and language.strip():
        body["language"] = language.strip()

    return body


class FishAudioTTSProvider(TTSProvider):
    """Fish Audio ``/v1/tts`` backend."""

    @property
    def name(self) -> str:
        return "fishaudio"

    @property
    def display_name(self) -> str:
        return "Fish Audio"

    def is_available(self) -> bool:
        return bool(_api_key())

    @property
    def voice_compatible(self) -> bool:
        # mp3/opus output is fine for the gateway's voice-bubble pipeline.
        return True

    def list_voices(self) -> List[Dict[str, Any]]:
        cfg = _load_config()
        aliases = cfg.get("voices")
        alias_entries: List[Dict[str, Any]] = []
        if isinstance(aliases, dict):
            alias_entries = [
                {"id": name, "display": f"{name} (alias → {ref})"}
                for name, ref in aliases.items()
                if isinstance(name, str) and isinstance(ref, str)
            ]

        api_key = _api_key()
        if not api_key:
            return alias_entries
        try:
            resp = requests.get(
                f"{_api_base()}/model",
                headers={"Authorization": f"Bearer {api_key}"},
                params={"self_only": "true", "page_size": 50},
                timeout=_timeout(),
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            logger.debug("Fish Audio: could not list voices: %s", _redact(str(exc)))
            return alias_entries

        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return alias_entries

        remote_entries: List[Dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            vid = item.get("_id") or item.get("id")
            if not vid:
                continue
            remote_entries.append({
                "id": vid,
                "display": item.get("title", vid),
                "language": (item.get("languages") or [None])[0],
            })
        return alias_entries + remote_entries

    def list_models(self) -> List[Dict[str, Any]]:
        return [
            {"id": "s2.1-pro", "display": "S2.1 Pro (best quality)", "languages": ["multilingual"], "max_text_length": _MAX_TEXT_LENGTH},
            {"id": "s2.1-pro-free", "display": "S2.1 Pro Free", "languages": ["multilingual"], "max_text_length": _MAX_TEXT_LENGTH},
            {"id": "s2-pro", "display": "S2 Pro", "languages": ["multilingual"], "max_text_length": _MAX_TEXT_LENGTH},
            {"id": "s1", "display": "S1", "languages": ["multilingual"], "max_text_length": _MAX_TEXT_LENGTH},
        ]

    def default_model(self) -> Optional[str]:
        cfg_model = _load_config().get("model")
        if isinstance(cfg_model, str) and cfg_model.strip() in _VALID_MODELS:
            return cfg_model.strip()
        return _DEFAULT_MODEL

    def default_voice(self) -> Optional[str]:
        cfg = _load_config()
        ref = _config_value(cfg, "voice", "reference_id", "voice_id")
        ref = _resolve_voice_alias(ref, cfg)
        return str(ref).strip() if ref else None

    def get_setup_schema(self) -> Dict[str, Any]:
        return {
            "name": "Fish Audio",
            "badge": "paid",
            "tag": "Voice cloning, presets, streaming, local caching",
            "env_vars": [
                {
                    "key": "FISH_AUDIO_API_KEY",
                    "prompt": "Fish Audio API key",
                    "url": "https://fish.audio/app/api-keys",
                },
            ],
        }

    def _resolve_model_header(self, model: Optional[str], cfg: Dict[str, Any]) -> str:
        candidate = (model or cfg.get("model") or _DEFAULT_MODEL)
        candidate = candidate.strip() if isinstance(candidate, str) else _DEFAULT_MODEL
        return candidate if candidate in _VALID_MODELS else _DEFAULT_MODEL

    def _post_with_retry(self, url: str, *, headers: Dict[str, str], json_body: Dict[str, Any], max_retries: int):
        last_exc: Optional[Exception] = None
        for attempt in range(max_retries + 1):
            try:
                resp = requests.post(url, headers=headers, json=json_body, stream=True, timeout=_timeout())
            except requests.RequestException as exc:
                last_exc = exc
            else:
                # Retry on transient server-side failures only — a 4xx
                # (bad request, auth, validation) won't fix itself.
                if resp.status_code < 500:
                    return resp
                last_exc = RuntimeError(f"HTTP {resp.status_code}")
            if attempt < max_retries:
                time.sleep(min(2 ** attempt, 8))
        if isinstance(last_exc, requests.RequestException):
            raise RuntimeError(f"Fish Audio TTS request failed: {_redact(str(last_exc))}") from last_exc
        # Exhausted retries on repeated 5xx — return the last response
        # we did get so the normal status-code handling below reports it.
        return resp

    def _prepare(
        self,
        text: str,
        *,
        voice: Optional[str],
        model: Optional[str],
        speed: Optional[float],
        format: str,
        extra: Dict[str, Any],
    ) -> "tuple[Dict[str, Any], str, str, Dict[str, Any], str]":
        """Validate input and resolve (body, model_header, fmt, cfg, cache_key).

        No network call. Shared by both :meth:`synthesize` (buffered)
        and :meth:`stream` (incremental) so the two never drift on
        validation, preset/voice resolution, or cache-key derivation.
        """
        # Cheap, local, input-only checks first — fail on those before
        # ever touching credentials, the cache, or the network, so a
        # bad call gets an immediate, specific error regardless of
        # auth state.
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must be a non-empty string")
        if len(text) > _MAX_TEXT_LENGTH:
            raise ValueError(
                f"text is {len(text)} chars, exceeds Fish Audio's {_MAX_TEXT_LENGTH}-char limit"
            )

        base_cfg = _load_config()
        clean_extra = _sanitize_extra(extra)
        cfg = _effective_config(base_cfg, clean_extra.get("preset"))

        if not _api_key():
            raise RuntimeError(
                "FISH_AUDIO_API_KEY not set. Add it to the profile's .env, "
                "then restart the gateway."
            )

        # Validated against Fish Audio's own supported set, not Hermes
        # core's resolve_output_format() — that helper doesn't know
        # about "pcm" (Fish Audio supports it; Hermes's generic ogg/flac
        # don't apply here) and would silently downgrade it to mp3.
        fmt = format.strip().lower() if isinstance(format, str) else "mp3"
        if fmt not in _SUPPORTED_FORMATS:
            fmt = "mp3"

        resolved_voice = _resolve_voice_alias(voice, cfg) if voice else voice
        body = _build_body(text, voice=resolved_voice, fmt=fmt, speed=speed, cfg=cfg, extra=clean_extra)
        model_header = self._resolve_model_header(model, cfg)
        cache_key = _cache_key(body, model_header)
        return body, model_header, fmt, cfg, cache_key

    def _send(self, body: Dict[str, Any], model_header: str, cfg: Dict[str, Any]):
        """POST (with retry) and return the still-unread streaming Response."""
        resp = self._post_with_retry(
            f"{_api_base()}/v1/tts",
            headers={
                "Authorization": f"Bearer {_api_key()}",
                "model": model_header,
                "Content-Type": "application/json",
            },
            json_body=body,
            max_retries=_max_retries(cfg),
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Fish Audio TTS request failed ({resp.status_code}): "
                f"{_redact(resp.text[:500])}"
            )
        return resp

    def synthesize(
        self,
        text: str,
        output_path: str,
        *,
        voice: Optional[str] = None,
        model: Optional[str] = None,
        speed: Optional[float] = None,
        format: str = "mp3",
        **extra: Any,
    ) -> str:
        body, model_header, fmt, cfg, cache_key = self._prepare(
            text, voice=voice, model=model, speed=speed, format=format, extra=extra,
        )

        cached = _cache_get(cfg, cache_key, fmt)
        if cached is not None:
            logger.debug("Fish Audio: cache hit (%s)", cache_key[:12])
            data = cached
        else:
            _check_and_consume_budget(cfg, len(text))
            resp = self._send(body, model_header, cfg)
            data = resp.content
            _cache_put(cfg, cache_key, fmt, data)

        out = _ensure_extension(output_path, fmt)
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as f:
            f.write(data)
        return out

    def stream(
        self,
        text: str,
        *,
        voice: Optional[str] = None,
        model: Optional[str] = None,
        format: str = "opus",
        **extra: Any,
    ) -> Iterator[bytes]:
        body, model_header, fmt, cfg, cache_key = self._prepare(
            text, voice=voice, model=model, speed=None, format=format, extra=extra,
        )

        cached = _cache_get(cfg, cache_key, fmt)
        if cached is not None:
            logger.debug("Fish Audio: cache hit (%s)", cache_key[:12])
            chunk_size = 4096
            for i in range(0, len(cached), chunk_size):
                yield cached[i:i + chunk_size]
            return

        _check_and_consume_budget(cfg, len(text))
        resp = self._send(body, model_header, cfg)
        # True incremental delivery (no full buffering) — but still
        # accumulate for the cache, so a repeated call can be a cache
        # hit even if the first call went through stream().
        collected = bytearray()
        for chunk in resp.iter_content(chunk_size=4096):
            if chunk:
                collected.extend(chunk)
                yield chunk
        _cache_put(cfg, cache_key, fmt, bytes(collected))


def register(ctx) -> None:
    """Plugin entry point — wire FishAudioTTSProvider into the TTS registry."""
    ctx.register_tts_provider(FishAudioTTSProvider())
