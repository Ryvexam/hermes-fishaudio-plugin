"""Unit tests for the Fish Audio TTS provider plugin.

No real Fish Audio API key or network access is required — all HTTP
calls are mocked. Run with: pytest tests/
"""

import io
import os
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
