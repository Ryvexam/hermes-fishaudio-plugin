"""Unit tests for the Fish Audio TTS provider plugin.

No real Fish Audio API key or network access is required — all HTTP
calls are mocked. Run with: pytest tests/
"""

import io
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from conftest import _load_plugin_module

fp = _load_plugin_module()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("FISH_AUDIO_API_KEY", raising=False)
    monkeypatch.delenv("FISHAUDIO_API_KEY", raising=False)
    monkeypatch.delenv("FISH_AUDIO_API_BASE", raising=False)
    # Every test gets an empty tts.fishaudio config unless it patches
    # fp._load_config itself.
    with patch.object(fp, "_load_config", return_value={}):
        yield


class TestIdentity:
    def test_name_is_fishaudio(self):
        assert fp.FishAudioTTSProvider().name == "fishaudio"

    def test_display_name(self):
        assert fp.FishAudioTTSProvider().display_name == "Fish Audio"

    def test_voice_compatible(self):
        assert fp.FishAudioTTSProvider().voice_compatible is True


class TestAvailability:
    def test_unavailable_with_no_key(self):
        assert fp.FishAudioTTSProvider().is_available() is False

    def test_available_with_primary_key_name(self, monkeypatch):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test-123")
        assert fp.FishAudioTTSProvider().is_available() is True

    def test_available_with_legacy_key_name(self, monkeypatch):
        monkeypatch.setenv("FISHAUDIO_API_KEY", "fk-test-123")
        assert fp.FishAudioTTSProvider().is_available() is True

    def test_available_with_short_alias_key_name(self, monkeypatch):
        monkeypatch.setenv("FISH_API_KEY", "fk-test-123")
        assert fp.FishAudioTTSProvider().is_available() is True

    def test_primary_key_wins_over_legacy(self, monkeypatch):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "primary-key")
        monkeypatch.setenv("FISHAUDIO_API_KEY", "legacy-key")
        monkeypatch.setenv("FISH_API_KEY", "short-key")
        assert fp._api_key() == "primary-key"


class TestModelsAndVoices:
    def test_default_model_is_s1_with_no_config(self):
        assert fp.FishAudioTTSProvider().default_model() == "s1"

    def test_default_model_reads_config(self):
        with patch.object(fp, "_load_config", return_value={"model": "s2.1-pro"}):
            assert fp.FishAudioTTSProvider().default_model() == "s2.1-pro"

    def test_default_model_rejects_invalid_config_value(self):
        with patch.object(fp, "_load_config", return_value={"model": "not-a-real-model"}):
            assert fp.FishAudioTTSProvider().default_model() == "s1"

    def test_list_models_returns_all_four(self):
        ids = {m["id"] for m in fp.FishAudioTTSProvider().list_models()}
        assert ids == {"s1", "s2-pro", "s2.1-pro", "s2.1-pro-free"}

    def test_list_models_includes_max_text_length(self):
        for m in fp.FishAudioTTSProvider().list_models():
            assert m["max_text_length"] == fp._MAX_TEXT_LENGTH

    def test_default_voice_reads_any_alias(self):
        for key in ("voice", "reference_id", "voice_id"):
            with patch.object(fp, "_load_config", return_value={key: "vid-123"}):
                assert fp.FishAudioTTSProvider().default_voice() == "vid-123"

    def test_default_voice_none_when_unset(self):
        assert fp.FishAudioTTSProvider().default_voice() is None

    def test_list_voices_empty_without_key(self):
        assert fp.FishAudioTTSProvider().list_voices() == []

    def test_list_voices_parses_response(self, monkeypatch):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "items": [{"_id": "abc123", "title": "My Voice", "languages": ["en"]}]
        }
        mock_resp.raise_for_status = MagicMock()
        with patch.object(fp.requests, "get", return_value=mock_resp) as mock_get:
            voices = fp.FishAudioTTSProvider().list_voices()
        assert voices == [{"id": "abc123", "display": "My Voice", "language": "en"}]
        assert mock_get.call_args.kwargs["headers"]["Authorization"] == "Bearer fk-test"


class TestSanitizeExtra:
    def test_drops_unknown_keys(self):
        cleaned = fp._sanitize_extra({"temperature": 0.5, "random_key": "x"})
        assert cleaned == {"temperature": 0.5}

    def test_security_keys_never_pass_through(self):
        malicious = {
            "authorization": "Bearer stolen-key",
            "api_base": "https://evil.example.com",
            "headers": {"X-Injected": "1"},
            "model": "attacker-model",
        }
        assert fp._sanitize_extra(malicious) == {}

    def test_allowed_keys_all_pass(self):
        extra = {k: 1 for k in fp._ALLOWED_EXTRA_KEYS}
        assert fp._sanitize_extra(extra) == extra


class TestRedact:
    def test_redacts_api_key(self, monkeypatch):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "super-secret-key")
        assert "super-secret-key" not in fp._redact("error: super-secret-key invalid")
        assert "<redacted-api-key>" in fp._redact("error: super-secret-key invalid")

    def test_redacts_voice_id_from_config(self):
        with patch.object(fp, "_load_config", return_value={"voice": "voice-xyz"}):
            assert "voice-xyz" not in fp._redact("bad reference_id voice-xyz")


class TestBuildBody:
    def test_minimal_body(self):
        body = fp._build_body("hello", voice=None, fmt="mp3", speed=None, cfg={}, extra={})
        assert body == {"text": "hello", "format": "mp3"}

    def test_voice_param_wins_over_config(self):
        body = fp._build_body(
            "hi", voice="call-voice", fmt="mp3", speed=None,
            cfg={"voice": "config-voice"}, extra={},
        )
        assert body["reference_id"] == "call-voice"

    def test_config_voice_used_when_no_param(self):
        body = fp._build_body(
            "hi", voice=None, fmt="mp3", speed=None,
            cfg={"reference_id": "config-voice"}, extra={},
        )
        assert body["reference_id"] == "config-voice"

    def test_speed_and_volume_become_prosody(self):
        body = fp._build_body(
            "hi", voice=None, fmt="mp3", speed=1.5,
            cfg={}, extra={"volume": 2.0},
        )
        assert body["prosody"] == {"speed": 1.5, "volume": 2.0}

    def test_invalid_mp3_bitrate_is_dropped(self):
        body = fp._build_body(
            "hi", voice=None, fmt="mp3", speed=None,
            cfg={}, extra={"mp3_bitrate": 999},
        )
        assert "mp3_bitrate" not in body

    def test_valid_mp3_bitrate_kept(self):
        body = fp._build_body(
            "hi", voice=None, fmt="mp3", speed=None,
            cfg={}, extra={"mp3_bitrate": 192},
        )
        assert body["mp3_bitrate"] == 192

    def test_invalid_latency_is_dropped(self):
        body = fp._build_body(
            "hi", voice=None, fmt="mp3", speed=None,
            cfg={}, extra={"latency": "warp-speed"},
        )
        assert "latency" not in body


class TestHelpers:
    def test_ensure_extension_no_change_needed(self):
        assert fp._ensure_extension("/tmp/x.mp3", "mp3") == "/tmp/x.mp3"

    def test_ensure_extension_corrects_mismatch(self):
        assert fp._ensure_extension("/tmp/x.wav", "mp3") == "/tmp/x.mp3"

    def test_config_value_first_alias_wins(self):
        cfg = {"voice_id": "b", "reference_id": "a"}
        assert fp._config_value(cfg, "reference_id", "voice", "voice_id") == "a"

    def test_config_value_falls_through_aliases(self):
        cfg = {"voice_id": "c"}
        assert fp._config_value(cfg, "reference_id", "voice", "voice_id") == "c"

    def test_config_value_default_when_absent(self):
        assert fp._config_value({}, "reference_id", default="fallback") == "fallback"


class TestSynthesize:
    def _mock_response(self, status=200, chunks=(b"audio-bytes",), text=""):
        resp = MagicMock()
        resp.status_code = status
        resp.text = text
        resp.content = b"".join(chunks)
        resp.iter_content.return_value = iter(chunks)
        return resp

    def test_raises_without_api_key(self, tmp_path):
        provider = fp.FishAudioTTSProvider()
        with pytest.raises(RuntimeError, match="FISH_AUDIO_API_KEY not set"):
            provider.synthesize("hello", str(tmp_path / "out.mp3"))

    def test_happy_path_writes_file(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        out = tmp_path / "out.mp3"
        with patch.object(fp.requests, "post", return_value=self._mock_response()) as mock_post:
            result = fp.FishAudioTTSProvider().synthesize("hello world", str(out))
        assert result == str(out)
        assert out.read_bytes() == b"audio-bytes"
        call = mock_post.call_args
        assert call.kwargs["headers"]["Authorization"] == "Bearer fk-test"
        assert call.kwargs["headers"]["model"] == "s1"
        assert call.args[0] == "https://api.fish.audio/v1/tts" or call.kwargs.get("url") is None

    def test_non_200_raises_with_redacted_body(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-secret")
        bad_resp = self._mock_response(status=401, text="invalid key fk-secret")
        with patch.object(fp.requests, "post", return_value=bad_resp):
            with pytest.raises(RuntimeError) as exc_info:
                fp.FishAudioTTSProvider().synthesize("hi", str(tmp_path / "out.mp3"))
        assert "fk-secret" not in str(exc_info.value)
        assert "<redacted-api-key>" in str(exc_info.value)

    def test_malicious_extra_does_not_reach_headers_or_url(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        with patch.object(fp.requests, "post", return_value=self._mock_response()) as mock_post:
            fp.FishAudioTTSProvider().synthesize(
                "hi",
                str(tmp_path / "out.mp3"),
                authorization="Bearer stolen",
                api_base="https://evil.example.com",
                headers={"X-Injected": "1"},
            )
        call = mock_post.call_args
        assert call.args[0] == "https://api.fish.audio/v1/tts"
        assert call.kwargs["headers"]["Authorization"] == "Bearer fk-test"

    def test_model_param_overrides_config_default(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        with patch.object(fp.requests, "post", return_value=self._mock_response()) as mock_post:
            fp.FishAudioTTSProvider().synthesize(
                "hi", str(tmp_path / "out.mp3"), model="s2.1-pro",
            )
        assert mock_post.call_args.kwargs["headers"]["model"] == "s2.1-pro"

    def test_unknown_model_falls_back_to_default(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        with patch.object(fp.requests, "post", return_value=self._mock_response()) as mock_post:
            fp.FishAudioTTSProvider().synthesize(
                "hi", str(tmp_path / "out.mp3"), model="not-a-real-model",
            )
        assert mock_post.call_args.kwargs["headers"]["model"] == "s1"

    def test_flac_format_falls_back_to_mp3(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        with patch.object(fp.requests, "post", return_value=self._mock_response()) as mock_post:
            fp.FishAudioTTSProvider().synthesize(
                "hi", str(tmp_path / "out.mp3"), format="flac",
            )
        assert mock_post.call_args.kwargs["json"]["format"] == "mp3"

    def test_pcm_format_is_supported(self, monkeypatch, tmp_path):
        # Unlike Hermes core's resolve_output_format() (mp3/wav/ogg/opus/flac,
        # no pcm), this plugin validates against Fish Audio's own format set.
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        with patch.object(fp.requests, "post", return_value=self._mock_response()) as mock_post:
            result = fp.FishAudioTTSProvider().synthesize(
                "hi", str(tmp_path / "out.pcm"), format="pcm",
            )
        assert mock_post.call_args.kwargs["json"]["format"] == "pcm"
        assert result.endswith(".pcm")

    def test_output_path_extension_is_corrected(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        with patch.object(fp.requests, "post", return_value=self._mock_response()):
            result = fp.FishAudioTTSProvider().synthesize(
                "hi", str(tmp_path / "out.wav"), format="mp3",
            )
        assert result == str(tmp_path / "out.mp3")

    def test_empty_text_raises(self, tmp_path):
        with pytest.raises(ValueError, match="non-empty"):
            fp.FishAudioTTSProvider().synthesize("   ", str(tmp_path / "out.mp3"))

    def test_text_over_max_length_raises(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        too_long = "a" * (fp._MAX_TEXT_LENGTH + 1)
        with pytest.raises(ValueError, match="exceeds"):
            fp.FishAudioTTSProvider().synthesize(too_long, str(tmp_path / "out.mp3"))


class TestStream:
    def test_stream_yields_chunks(self, monkeypatch):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        resp = MagicMock()
        resp.status_code = 200
        resp.iter_content.return_value = iter([b"chunk1", b"chunk2"])
        with patch.object(fp.requests, "post", return_value=resp):
            chunks = list(fp.FishAudioTTSProvider().stream("hello"))
        assert chunks == [b"chunk1", b"chunk2"]


class TestRegister:
    def test_register_calls_register_tts_provider(self):
        ctx = MagicMock()
        fp.register(ctx)
        ctx.register_tts_provider.assert_called_once()
        registered = ctx.register_tts_provider.call_args.args[0]
        assert isinstance(registered, fp.FishAudioTTSProvider)


# ---------------------------------------------------------------------------
# Voice aliases
# ---------------------------------------------------------------------------


class TestVoiceAliases:
    def test_resolve_known_alias(self):
        cfg = {"voices": {"jarvis": "ref-abc-123"}}
        assert fp._resolve_voice_alias("jarvis", cfg) == "ref-abc-123"

    def test_unknown_name_passes_through_unchanged(self):
        cfg = {"voices": {"jarvis": "ref-abc-123"}}
        assert fp._resolve_voice_alias("some-raw-reference-id", cfg) == "some-raw-reference-id"

    def test_none_passes_through(self):
        assert fp._resolve_voice_alias(None, {"voices": {}}) is None

    def test_synthesize_resolves_alias_to_reference_id(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        resp = MagicMock(status_code=200, content=b"audio", text="")
        cfg = {"voices": {"jarvis": "ref-real-id"}}
        with patch.object(fp, "_load_config", return_value=cfg), \
             patch.object(fp.requests, "post", return_value=resp) as mock_post:
            fp.FishAudioTTSProvider().synthesize("hi", str(tmp_path / "out.mp3"), voice="jarvis")
        assert mock_post.call_args.kwargs["json"]["reference_id"] == "ref-real-id"

    def test_list_voices_includes_configured_aliases(self, monkeypatch):
        monkeypatch.delenv("FISH_AUDIO_API_KEY", raising=False)
        cfg = {"voices": {"jarvis": "ref-1", "martin": "ref-2"}}
        with patch.object(fp, "_load_config", return_value=cfg):
            voices = fp.FishAudioTTSProvider().list_voices()
        ids = {v["id"] for v in voices}
        assert ids == {"jarvis", "martin"}


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------


class TestPresets:
    def test_resolve_known_preset(self):
        cfg = {"presets": {"radio": {"model": "s2.1-pro", "temperature": 0.9}}}
        assert fp._resolve_preset("radio", cfg) == {"model": "s2.1-pro", "temperature": 0.9}

    def test_resolve_unknown_preset_returns_empty(self):
        cfg = {"presets": {"radio": {}}}
        assert fp._resolve_preset("nope", cfg) == {}

    def test_resolve_no_preset_name_returns_empty(self):
        assert fp._resolve_preset(None, {"presets": {"radio": {}}}) == {}

    def test_effective_config_merges_preset_over_base(self):
        cfg = {"model": "s1", "temperature": 0.5, "presets": {"radio": {"temperature": 0.9}}}
        merged = fp._effective_config(cfg, "radio")
        assert merged["model"] == "s1"        # unaffected base value kept
        assert merged["temperature"] == 0.9   # preset value wins

    def test_effective_config_no_preset_returns_base_unchanged(self):
        cfg = {"model": "s1"}
        assert fp._effective_config(cfg, None) is cfg

    def test_synthesize_applies_preset_via_extra(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        resp = MagicMock(status_code=200, content=b"audio", text="")
        cfg = {
            "model": "s1",
            "presets": {"jarvis": {"model": "s2.1-pro", "temperature": 0.9, "voice": "ref-jarvis"}},
        }
        with patch.object(fp, "_load_config", return_value=cfg), \
             patch.object(fp.requests, "post", return_value=resp) as mock_post:
            fp.FishAudioTTSProvider().synthesize("hi", str(tmp_path / "out.mp3"), preset="jarvis")
        assert mock_post.call_args.kwargs["headers"]["model"] == "s2.1-pro"
        assert mock_post.call_args.kwargs["json"]["temperature"] == 0.9
        assert mock_post.call_args.kwargs["json"]["reference_id"] == "ref-jarvis"

    def test_explicit_call_args_still_win_over_preset(self, monkeypatch, tmp_path):
        # An explicit `model=` kwarg is a stronger signal than a preset's
        # default model — the caller asked for something specific.
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        resp = MagicMock(status_code=200, content=b"audio", text="")
        cfg = {"presets": {"jarvis": {"model": "s2.1-pro"}}}
        with patch.object(fp, "_load_config", return_value=cfg), \
             patch.object(fp.requests, "post", return_value=resp) as mock_post:
            fp.FishAudioTTSProvider().synthesize(
                "hi", str(tmp_path / "out.mp3"), preset="jarvis", model="s1",
            )
        assert mock_post.call_args.kwargs["headers"]["model"] == "s1"

    def test_preset_is_allowed_through_sanitize_extra(self):
        assert fp._sanitize_extra({"preset": "jarvis"}) == {"preset": "jarvis"}


# ---------------------------------------------------------------------------
# Zero-shot cloning from a local sample
# ---------------------------------------------------------------------------


class TestCloneReference:
    def test_no_clone_config_returns_none(self):
        assert fp._clone_reference({}) is None

    def test_missing_audio_path_returns_none(self):
        assert fp._clone_reference({"clone": {"text": "hello"}}) is None

    def test_reads_and_encodes_local_file(self, tmp_path):
        sample = tmp_path / "voice.wav"
        sample.write_bytes(b"fake-audio-bytes")
        cfg = {"clone": {"audio_path": str(sample), "text": "reference transcript"}}
        result = fp._clone_reference(cfg)
        assert len(result) == 1
        assert result[0]["text"] == "reference transcript"
        import base64 as _b64
        assert _b64.b64decode(result[0]["audio"]) == b"fake-audio-bytes"

    def test_missing_file_returns_none_not_raise(self, tmp_path):
        cfg = {"clone": {"audio_path": str(tmp_path / "does-not-exist.wav")}}
        assert fp._clone_reference(cfg) is None

    def test_clone_reference_used_in_body_over_reference_id(self, tmp_path):
        sample = tmp_path / "voice.wav"
        sample.write_bytes(b"abc")
        cfg = {"voice": "some-reference-id", "clone": {"audio_path": str(sample)}}
        body = fp._build_body("hi", voice=None, fmt="mp3", speed=None, cfg=cfg, extra={})
        assert "references" in body
        assert "reference_id" not in body

    def test_extra_cannot_supply_audio_path(self):
        # "clone" / "audio_path" aren't in the allow-list — a tool call
        # can't make this plugin read an arbitrary local file.
        assert fp._sanitize_extra({"audio_path": "/etc/passwd", "clone": {}}) == {}


# ---------------------------------------------------------------------------
# Local response cache
# ---------------------------------------------------------------------------


class TestCache:
    def test_disabled_by_default(self, tmp_path):
        cfg = {"cache": {"dir": str(tmp_path)}}
        fp._cache_put(cfg, "key1", "mp3", b"data")
        assert fp._cache_get(cfg, "key1", "mp3") is None
        assert not (tmp_path / "key1.mp3").exists()

    def test_put_then_get_roundtrip(self, tmp_path):
        cfg = {"cache": {"enabled": True, "dir": str(tmp_path)}}
        fp._cache_put(cfg, "key1", "mp3", b"hello-audio")
        assert fp._cache_get(cfg, "key1", "mp3") == b"hello-audio"

    def test_miss_returns_none(self, tmp_path):
        cfg = {"cache": {"enabled": True, "dir": str(tmp_path)}}
        assert fp._cache_get(cfg, "nonexistent", "mp3") is None

    def test_cache_key_stable_for_same_inputs(self):
        body = {"text": "hi", "format": "mp3"}
        assert fp._cache_key(body, "s1") == fp._cache_key(dict(body), "s1")

    def test_cache_key_differs_for_different_model(self):
        body = {"text": "hi", "format": "mp3"}
        assert fp._cache_key(body, "s1") != fp._cache_key(body, "s2-pro")

    def test_lru_eviction_respects_max_entries(self, tmp_path):
        cfg = {"cache": {"enabled": True, "dir": str(tmp_path), "max_entries": 2}}
        fp._cache_put(cfg, "a", "mp3", b"1")
        fp._cache_put(cfg, "b", "mp3", b"2")
        fp._cache_put(cfg, "c", "mp3", b"3")
        remaining = {p.stem for p in tmp_path.iterdir() if p.name != fp._LRU_INDEX_NAME}
        assert remaining == {"b", "c"}  # oldest ("a") evicted first, explicit write order

    def test_lru_index_deduplicates_on_rewrite(self, tmp_path):
        # Writing the same key again should move it to most-recent,
        # not create a duplicate index entry.
        cfg = {"cache": {"enabled": True, "dir": str(tmp_path), "max_entries": 2}}
        fp._cache_put(cfg, "a", "mp3", b"1")
        fp._cache_put(cfg, "b", "mp3", b"2")
        fp._cache_put(cfg, "a", "mp3", b"1-updated")  # re-touch "a"
        fp._cache_put(cfg, "c", "mp3", b"3")  # now "b" is oldest, should be evicted
        remaining = {p.stem for p in tmp_path.iterdir() if p.name != fp._LRU_INDEX_NAME}
        assert remaining == {"a", "c"}

    def test_synthesize_skips_network_on_cache_hit(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        cache_dir = tmp_path / "cache"
        cfg = {"cache": {"enabled": True, "dir": str(cache_dir)}}
        # Pre-populate the cache for the exact body/model this call will produce.
        body = fp._build_body("hi", voice=None, fmt="mp3", speed=None, cfg=cfg, extra={})
        key = fp._cache_key(body, "s1")
        fp._cache_put(cfg, key, "mp3", b"cached-audio")

        with patch.object(fp, "_load_config", return_value=cfg), \
             patch.object(fp.requests, "post") as mock_post:
            out = fp.FishAudioTTSProvider().synthesize("hi", str(tmp_path / "out.mp3"))
        mock_post.assert_not_called()
        assert Path(out).read_bytes() == b"cached-audio"

    def test_stream_caches_after_full_consumption(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        cache_dir = tmp_path / "cache"
        cfg = {"cache": {"enabled": True, "dir": str(cache_dir)}}
        resp = MagicMock(status_code=200, text="")
        resp.iter_content.return_value = iter([b"chunk1", b"chunk2"])
        with patch.object(fp, "_load_config", return_value=cfg), \
             patch.object(fp.requests, "post", return_value=resp):
            chunks = list(fp.FishAudioTTSProvider().stream("hi"))
        assert b"".join(chunks) == b"chunk1chunk2"
        cached_files = [p for p in cache_dir.iterdir() if p.name != fp._LRU_INDEX_NAME]
        assert len(cached_files) == 1
        assert cached_files[0].read_bytes() == b"chunk1chunk2"


# ---------------------------------------------------------------------------
# Daily character budget
# ---------------------------------------------------------------------------


class TestDailyBudget:
    def test_unlimited_by_default(self, tmp_path):
        cfg = {"cache": {"dir": str(tmp_path / "cache")}}
        fp._check_and_consume_budget(cfg, 10_000)  # should not raise

    def test_within_budget_does_not_raise(self, tmp_path):
        cfg = {"daily_char_budget": 1000, "cache": {"dir": str(tmp_path / "cache")}}
        fp._check_and_consume_budget(cfg, 500)  # should not raise

    def test_exceeding_budget_raises(self, tmp_path):
        cfg = {"daily_char_budget": 100, "cache": {"dir": str(tmp_path / "cache")}}
        fp._check_and_consume_budget(cfg, 60)
        with pytest.raises(RuntimeError, match="budget exceeded"):
            fp._check_and_consume_budget(cfg, 60)  # 60 + 60 > 100

    def test_usage_persists_across_calls_same_day(self, tmp_path):
        cfg = {"daily_char_budget": 1000, "cache": {"dir": str(tmp_path / "cache")}}
        fp._check_and_consume_budget(cfg, 300)
        fp._check_and_consume_budget(cfg, 300)
        with pytest.raises(RuntimeError):
            fp._check_and_consume_budget(cfg, 500)  # 300+300+500 > 1000

    def test_synthesize_raises_when_over_budget(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        cfg = {"daily_char_budget": 5, "cache": {"dir": str(tmp_path / "cache")}}
        with patch.object(fp, "_load_config", return_value=cfg), \
             patch.object(fp.requests, "post") as mock_post:
            with pytest.raises(RuntimeError, match="budget exceeded"):
                fp.FishAudioTTSProvider().synthesize("this is way more than five characters", str(tmp_path / "out.mp3"))
        mock_post.assert_not_called()


# ---------------------------------------------------------------------------
# Retry logic
# ---------------------------------------------------------------------------


class TestRetry:
    def test_no_retry_needed_on_first_success(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        resp = MagicMock(status_code=200, content=b"audio", text="")
        with patch.object(fp.requests, "post", return_value=resp) as mock_post:
            fp.FishAudioTTSProvider().synthesize("hi", str(tmp_path / "out.mp3"))
        assert mock_post.call_count == 1

    def test_retries_on_5xx_then_succeeds(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        fail = MagicMock(status_code=503, text="server error")
        ok = MagicMock(status_code=200, content=b"audio", text="")
        with patch.object(fp.requests, "post", side_effect=[fail, ok]) as mock_post, \
             patch.object(fp.time, "sleep"):
            out = fp.FishAudioTTSProvider().synthesize("hi", str(tmp_path / "out.mp3"))
        assert mock_post.call_count == 2
        assert Path(out).read_bytes() == b"audio"

    def test_does_not_retry_on_4xx(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        bad = MagicMock(status_code=401, text="unauthorized")
        with patch.object(fp.requests, "post", return_value=bad) as mock_post:
            with pytest.raises(RuntimeError, match="401"):
                fp.FishAudioTTSProvider().synthesize("hi", str(tmp_path / "out.mp3"))
        assert mock_post.call_count == 1

    def test_gives_up_after_max_retries(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        cfg = {"max_retries": 1, "cache": {"dir": str(tmp_path / "cache")}}
        fail = MagicMock(status_code=503, text="server error")
        with patch.object(fp, "_load_config", return_value=cfg), \
             patch.object(fp.requests, "post", return_value=fail) as mock_post, \
             patch.object(fp.time, "sleep"):
            with pytest.raises(RuntimeError, match="503"):
                fp.FishAudioTTSProvider().synthesize("hi", str(tmp_path / "out.mp3"))
        assert mock_post.call_count == 2  # initial + 1 retry

    def test_retries_on_network_exception(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FISH_AUDIO_API_KEY", "fk-test")
        ok = MagicMock(status_code=200, content=b"audio", text="")
        with patch.object(
            fp.requests, "post",
            side_effect=[fp.requests.RequestException("boom"), ok],
        ) as mock_post, patch.object(fp.time, "sleep"):
            fp.FishAudioTTSProvider().synthesize("hi", str(tmp_path / "out.mp3"))
        assert mock_post.call_count == 2
