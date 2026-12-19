import asyncio
import importlib
import sys
import types
from pathlib import Path
from unittest.mock import Mock

import pytest

from talkies import config


@pytest.fixture
def backend(monkeypatch, tmp_path):
    package = types.ModuleType("talkies.models")
    package.__path__ = [str(Path(config.__file__).parent / "models")]
    monkeypatch.setitem(sys.modules, "talkies.models", package)
    module = importlib.import_module("talkies.models.voxcpm")
    reference = importlib.import_module("talkies.models.reference_tts")
    monkeypatch.setattr(reference.config, "CUSTOM_VOICES_DIR", tmp_path)
    (tmp_path / "voice.wav").write_bytes(b"fixture")
    return module.VoxCPMBackend("voxcpm2", "test-model", tmp_path, "cuda:0")


def test_voxcpm_applies_style_and_reuses_loaded_model(backend, monkeypatch, tmp_path):
    model = object()
    load = Mock(return_value=model)
    generate = Mock(return_value="audio")
    monkeypatch.setattr(backend, "_load_model", load)
    monkeypatch.setattr(backend, "_generate", generate)

    async def run():
        for style in ("Tense (quiet) whisper.", None):
            assert await backend.synthesize(
                "A line of text.", voice="voice", speed=1, instructions=style
            ) == "audio"
        assert backend.loaded()
        await backend.unload()
        assert not backend.loaded()

    asyncio.run(run())
    load.assert_called_once_with()
    assert [call.args for call in generate.call_args_list] == [
        (model, "(Tense quiet whisper.)A line of text.", tmp_path / "voice.wav", {}),
        (model, "A line of text.", tmp_path / "voice.wav", {}),
    ]


def test_voxcpm_rejects_other_models_delivery_fields(backend):
    with pytest.raises(ValueError, match="use instructions"):
        asyncio.run(
            backend.synthesize(
                "A line.", voice="voice", speed=1, sampling={"emotion_voice": "voice"}
            )
        )


def test_voxcpm_generates_once_and_returns_pcm(backend, tmp_path):
    np = pytest.importorskip("numpy")
    model = Mock()
    model.generate.return_value = np.array([0.0, -0.5, 0.5])
    model.tts_model.sample_rate = 48_000
    reference = tmp_path / "voice.wav"
    result = backend._generate(
        model, "A line.", reference, {"cfg_value": 1.5, "inference_timesteps": 12}
    )
    assert result.sample_rate == 48_000
    assert len(result.pcm_int16) == 6
    assert model.generate.call_args.kwargs["reference_wav_path"] == str(reference)
    assert model.generate.call_args.kwargs["retry_badcase"] is False
    assert model.generate.call_args.kwargs["cfg_value"] == 1.5
    assert model.generate.call_args.kwargs["inference_timesteps"] == 12
