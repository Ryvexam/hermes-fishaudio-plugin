"""Test-only stub of Hermes's ``agent.tts_provider`` module.

Keeps this repo's test suite from depending on a full hermes-agent
install just to exercise this plugin's own logic. The stub mirrors the
real ABC's contract (see hermes-agent's ``agent/tts_provider.py``) —
``TTSProvider`` (abstract ``name``/``synthesize``, concrete
``voice_compatible`` default) and ``resolve_output_format`` (clamp to
the valid format set, default ``mp3``). If Hermes changes that
contract, this stub needs a matching update — a note to that effect
lives in the README's "Testing" section.
"""

import sys
import types
import abc


def _install_stub() -> None:
    if "agent.tts_provider" in sys.modules:
        return

    agent_pkg = types.ModuleType("agent")
    tts_provider_mod = types.ModuleType("agent.tts_provider")

    DEFAULT_OUTPUT_FORMAT = "mp3"
    VALID_OUTPUT_FORMATS = frozenset({"mp3", "wav", "ogg", "opus", "flac"})

    def resolve_output_format(value):
        if not isinstance(value, str):
            return DEFAULT_OUTPUT_FORMAT
        v = value.strip().lower()
        return v if v in VALID_OUTPUT_FORMATS else DEFAULT_OUTPUT_FORMAT

    class TTSProvider(abc.ABC):
        @property
        @abc.abstractmethod
        def name(self):
            ...

        @property
        def display_name(self):
            return self.name.title()

        def is_available(self):
            return True

        def list_voices(self):
            return []

        def list_models(self):
            return []

        def get_setup_schema(self):
            return {"name": self.display_name, "badge": "", "tag": "", "env_vars": []}

        def default_model(self):
            models = self.list_models()
            return models[0].get("id") if models else None

        def default_voice(self):
            voices = self.list_voices()
            return voices[0].get("id") if voices else None

        @abc.abstractmethod
        def synthesize(self, text, output_path, *, voice=None, model=None,
                        speed=None, format=DEFAULT_OUTPUT_FORMAT, **extra):
            ...

        def stream(self, text, *, voice=None, model=None, format="opus", **extra):
            raise NotImplementedError

        @property
        def voice_compatible(self):
            return False

    tts_provider_mod.TTSProvider = TTSProvider
    tts_provider_mod.resolve_output_format = resolve_output_format
    tts_provider_mod.DEFAULT_OUTPUT_FORMAT = DEFAULT_OUTPUT_FORMAT
    tts_provider_mod.VALID_OUTPUT_FORMATS = VALID_OUTPUT_FORMATS

    agent_pkg.tts_provider = tts_provider_mod
    sys.modules["agent"] = agent_pkg
    sys.modules["agent.tts_provider"] = tts_provider_mod


_install_stub()


def _load_plugin_module():
    """Load the repo-root ``__init__.py`` as a normal, importable module.

    It lives at the repo root (not inside a ``fishaudio/`` package) to
    match Hermes's plugin-installer layout (``hermes plugins install``
    expects ``plugin.yaml`` + ``__init__.py`` directly at the cloned
    repo root — see hermes-agent's ``plugins_cmd.py::_install_plugin_core``,
    which only descends into a subdir when one is explicitly given in
    the install identifier). That layout isn't a normal Python package
    import target, so tests load it directly by file path instead.
    """
    import importlib.util
    from pathlib import Path

    repo_root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("fishaudio_provider", repo_root / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
