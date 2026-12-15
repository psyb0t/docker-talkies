import asyncio
import importlib
import json
import sys
import types
import wave
from pathlib import Path
from unittest.mock import patch

import pytest

from talkies import config


@pytest.fixture
def backend_module(monkeypatch, tmp_path):
    package = types.ModuleType("talkies.models")
    package.__path__ = [str(Path(config.__file__).parent / "models")]
    monkeypatch.setitem(sys.modules, "talkies.models", package)
    module = importlib.import_module("talkies.models.reference_tts")
    monkeypatch.setattr(module.config, "CUSTOM_VOICES_DIR", tmp_path)
    return module


@pytest.mark.parametrize("executor", ["index_tts", "zonos3"])
def test_synthesis_passes_controls_without_putting_text_in_argv(
    backend_module, tmp_path, executor, monkeypatch
):
    backend = backend_module.ReferenceTTSBackend(
        executor, "test-model", tmp_path, "cuda:1", executor
    )
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "GPU-test-a,GPU-test-b")
    voice = tmp_path / "voice.wav"
    voice.write_bytes(b"fixture")
    (tmp_path / "emotion.wav").write_bytes(b"fixture")
    text = "An expressive test line."
    is_index = executor == "index_tts"
    options = {"emotion_voice": "emotion"} if is_index else {"voice_controls": {"pace": 1}}

    def run(command, *, input, env, **kwargs):
        assert env["CUDA_VISIBLE_DEVICES"] == "GPU-test-b"
        assert text not in command
        if is_index:
            assert command[-1] == "cuda:0"
            output = Path(command[-2])
            payload = json.loads(input)
            assert payload["emotion"] == str(tmp_path / "emotion.wav")
            assert payload["reference"] == str(voice)
            assert payload["text"] == text
        else:
            assert command[-2:] == ["--control", "delivery.tempo=1"]
            output = Path(command[command.index("--tts-stdin") + 1])
            assert input == text.encode()
        with wave.open(str(output), "wb") as target:
            target.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
            target.writeframes(b"\x00\x01")

    with patch.object(backend, "get_model"), patch.object(backend_module.subprocess, "run", run):
        result = asyncio.run(backend.synthesize(text, voice="voice", speed=1, sampling=options))
    assert result.sample_rate == 22050
    assert result.pcm_int16 == b"\x00\x01"
    assert not backend.loaded()


def test_voice_catalog_ignores_outside_links_and_hidden_directories(
    backend_module, tmp_path, monkeypatch
):
    root = tmp_path / "voice-library"
    root.mkdir()
    monkeypatch.setattr(backend_module.config, "CUSTOM_VOICES_DIR", root)
    outside = tmp_path / "outside.wav"
    outside.touch()
    (root / "outside.wav").symlink_to(outside)
    (root / ".hidden").mkdir()
    (root / ".hidden/hidden.wav").touch()
    (root / "nested").mkdir()
    (root / "nested/voice.wav").touch()
    backend = backend_module.ReferenceTTSBackend(
        "zonos3-mini", "test-model", tmp_path, "cuda", "zonos3"
    )
    assert backend.voices() == ["nested/voice"]
