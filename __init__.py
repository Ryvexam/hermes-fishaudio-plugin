"""Fish Audio TTS backend.

A Hermes-native `TTSProvider` plugin for Fish Audio (https://fish.audio) —
implemented purely through the public plugin API described in
``agent/tts_provider.py``. No Hermes core files are patched.

API reference: https://docs.fish.audio/api-reference/endpoint/openapi-v1/text-to-speech
  POST https://api.fish.audio/v1/tts
  Headers: Authorization: Bearer <key>, model: <s1|s2-pro|s2.1-pro|s2.1-pro-free>
  Body (JSON): {text, reference_id, format, temperature, top_p, prosody,
                sample_rate, mp3_bitrate, latency, ...}
  Formats: mp3, wav, opus, pcm — validated against this plugin's own
  set, not Hermes core's resolve_output_format() (which doesn't know
  about pcm and would silently downgrade it to mp3).
  Response: chunked binary audio stream in the requested format.

Voice listing: GET https://api.fish.audio/model (paginated; self_only
restricts to the account's own saved/liked voices instead of the entire
public catalog).

Security model
---------------
- The credential lives only in ``FISH_AUDIO_API_KEY`` (env). It is never
  accepted from a tool call.
- ``**extra`` (forwarded from the ``text_to_speech`` tool call — i.e.
  agent- or user-influenced input) is explicitly whitelisted in
  :func:`_sanitize_extra`. It can never set/override the Authorization
  header or the API base URL — those come only from env/config, never
  from a tool call, so a prompt-injected "extra" argument cannot redirect
  requests to an attacker-controlled endpoint or smuggle a different key.
- Error messages are passed through :func:`_redact` before being raised,
  stripping the API key and the configured reference/voice id so they
  can't leak into agent-visible tool output or logs.
"""

from __future__ import annotations

import logging
import os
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

# Keys a `text_to_speech` tool call is allowed to influence. Anything
# outside this set (notably `authorization`, `api_base`, `headers`,
# `model` header override) is dropped before it ever reaches the
# outgoing request — see module docstring, "Security model".
_ALLOWED_EXTRA_KEYS = frozenset({
    "temperature", "top_p", "sample_rate", "mp3_bitrate", "opus_bitrate",
    "latency", "chunk_length", "normalize", "volume", "language",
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
    """Keep only the whitelisted, non-security-relevant keys from **extra."""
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
    if reference_id:
        body["reference_id"] = reference_id

    prosody: Dict[str, Any] = {}
    if speed is not None:
        try:
            prosody["speed"] = float(speed)
        except (TypeError, ValueError):
            pass
    if "volume" in extra:
        try:
            prosody["volume"] = float(extra["volume"])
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
        api_key = _api_key()
        if not api_key:
            return []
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
            return []

        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []

        voices: List[Dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            vid = item.get("_id") or item.get("id")
            if not vid:
                continue
            voices.append({
                "id": vid,
                "display": item.get("title", vid),
                "language": (item.get("languages") or [None])[0],
            })
        return voices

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
        ref = _config_value(_load_config(), "voice", "reference_id", "voice_id")
        return str(ref).strip() if ref else None

    def get_setup_schema(self) -> Dict[str, Any]:
        return {
            "name": "Fish Audio",
            "badge": "paid",
            "tag": "Voice cloning, expressive TTS, streaming",
            "env_vars": [
                {
                    "key": "FISH_AUDIO_API_KEY",
                    "prompt": "Fish Audio API key",
                    "url": "https://fish.audio/app/api-keys",
                },
            ],
        }

    def _resolve_model_header(self, model: Optional[str]) -> str:
        cfg_model = _load_config().get("model")
        candidate = (model or cfg_model or _DEFAULT_MODEL)
        candidate = candidate.strip() if isinstance(candidate, str) else _DEFAULT_MODEL
        return candidate if candidate in _VALID_MODELS else _DEFAULT_MODEL

    def _request(
        self,
        text: str,
        *,
        voice: Optional[str],
        model: Optional[str],
        speed: Optional[float],
        format: str,
        extra: Dict[str, Any],
    ) -> "tuple[requests.Response, str]":
        # Cheap, local, input-only checks first — fail on those before
        # ever touching credentials or the network, so a bad call gets
        # an immediate, specific error regardless of auth state.
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must be a non-empty string")
        if len(text) > _MAX_TEXT_LENGTH:
            raise ValueError(
                f"text is {len(text)} chars, exceeds Fish Audio's {_MAX_TEXT_LENGTH}-char limit"
            )

        api_key = _api_key()
        if not api_key:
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

        cfg = _load_config()
        clean_extra = _sanitize_extra(extra)
        body = _build_body(text, voice=voice, fmt=fmt, speed=speed, cfg=cfg, extra=clean_extra)
        model_header = self._resolve_model_header(model)

        try:
            resp = requests.post(
                f"{_api_base()}/v1/tts",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "model": model_header,
                    "Content-Type": "application/json",
                },
                json=body,
                stream=True,
                timeout=_timeout(),
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"Fish Audio TTS request failed: {_redact(str(exc))}") from exc

        if resp.status_code != 200:
            raise RuntimeError(
                f"Fish Audio TTS request failed ({resp.status_code}): "
                f"{_redact(resp.text[:500])}"
            )
        return resp, fmt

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
        resp, fmt = self._request(text, voice=voice, model=model, speed=speed, format=format, extra=extra)
        out = _ensure_extension(output_path, fmt)
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        with open(out, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                if chunk:
                    f.write(chunk)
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
        resp, _fmt = self._request(text, voice=voice, model=model, speed=None, format=format, extra=extra)
        for chunk in resp.iter_content(chunk_size=4096):
            if chunk:
                yield chunk


def register(ctx) -> None:
    """Plugin entry point — wire FishAudioTTSProvider into the TTS registry."""
    ctx.register_tts_provider(FishAudioTTSProvider())
