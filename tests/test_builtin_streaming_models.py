"""Built-in native streaming model registry tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from talkies.asr_streaming import parse_start_message

_ROOT = Path(__file__).resolve().parents[1]
_REGISTRIES = ("models-cpu.json", "models.json")
_SHERPA_SLUGS = {
    "sherpa-zipformer-en-left-64": "left-64.onnx",
    "sherpa-zipformer-en-left-128": "left-128.onnx",
    "sherpa-zipformer-en-int8-left-64": "left-64.int8.onnx",
    "sherpa-zipformer-en-int8-left-128": "left-128.int8.onnx",
}
_SHERPA_REPO = "csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26"
_SHERPA_REVISION = "672fbf1b30579d6585301139bb363f42a0ad4a24"
_VOSK_SLUG = "vosk-small-en-us-0.15"
_VOSK_REPO = "aglaia-models/vosk-model-small-en-us-0.15"
_VOSK_REVISION = "0aac829e440a7c8bd30f674a17d9a6d1dbdbbf3a"
_PARAKEET_CUDA_BUNDLE = "parakeet-v0.5.0-lib-linux-cuda12-x64.tar.gz"
_PARAKEET_CUDA_BUNDLE_SHA256 = (
    "7c3a151793050436386b2699ad025ae96713f34e8a070a9f2029c39d57162ec1"
)


@pytest.mark.parametrize("registry_name", _REGISTRIES)
def test_builtin_sherpa_variants_have_minimal_pinned_downloads(
    registry_name: str,
) -> None:
    registry = json.loads((_ROOT / registry_name).read_text())["models"]

    for slug, variant_suffix in _SHERPA_SLUGS.items():
        entry = registry[slug]
        config = entry["sherpa_config"]

        assert entry["repo"] == _SHERPA_REPO
        assert entry["revision"] == _SHERPA_REVISION
        assert entry["executor"] == "sherpa"
        assert entry["recognizer_factory"] == "from_transducer"
        assert entry["languages"] == ["en"]
        assert config["tokens"] == "tokens.txt"
        assert config["encoder"].endswith(variant_suffix)
        assert config["decoder"].endswith(variant_suffix)
        assert config["joiner"].endswith(variant_suffix)
        assert set(entry["download_patterns"]) == {
            "tokens.txt",
            config["encoder"],
            config["decoder"],
            config["joiner"],
        }


@pytest.mark.parametrize("registry_name", _REGISTRIES)
def test_builtin_vosk_model_is_pinned_and_selectable(registry_name: str) -> None:
    registry = json.loads((_ROOT / registry_name).read_text())["models"]
    entry = registry[_VOSK_SLUG]

    assert entry == {
        "repo": _VOSK_REPO,
        "revision": _VOSK_REVISION,
        "executor": "vosk",
        "languages": ["en"],
    }


@pytest.mark.parametrize("registry_name", _REGISTRIES)
def test_builtin_nemotron_labs_unified_has_pinned_weights(
    registry_name: str,
) -> None:
    registry = json.loads((_ROOT / registry_name).read_text())["models"]
    entry = registry["nemotron-labs-unified-asr-0.6b"]

    assert entry["repo"] == "mudler/parakeet-cpp-gguf"
    assert entry["revision"] == "07a08a3a405d20c5434b9a1442f6e6cf571f57ad"
    assert entry["executor"] == "parakeet_cpp"
    assert entry["download_patterns"] == ["nemotron-labs-unified-asr-0.6b-q8_0.gguf"]
    assert entry["default_source_lang"] == "auto"
    assert entry["streaming"] is False
    assert "ro" in entry["languages"]
    assert len(set(entry["languages"])) == 26


def test_cuda_image_uses_hash_verified_precompiled_parakeet_library() -> None:
    dockerfile = (_ROOT / "Dockerfile.cuda").read_text()

    assert _PARAKEET_CUDA_BUNDLE in dockerfile
    assert _PARAKEET_CUDA_BUNDLE_SHA256 in dockerfile
    assert "sha256sum --check" in dockerfile
    assert "test -f /opt/parakeet/libparakeet.so" in dockerfile
    assert "TALKIES_PARAKEET_CPP_LIB=/opt/parakeet/libparakeet.so" in dockerfile
    assert "AS parakeet-builder" not in dockerfile
    assert "git clone https://github.com/mudler/parakeet.cpp" not in dockerfile


_TINYASR_REPO = "TelegramMessenger/TinyASR"
_TINYASR_REVISION = "0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239"
_TINYASR_PREFIX = "tinyasr-"
_TINYASR_PACK_COUNT = 38
_TINYASR_SHARED_FILES = ["models/silero_vad.onnx.gz", "models/tinypar.tpar.gz"]
_TINYASR_LANGUAGE_ID = "models/tinylid.bin.gz"
_TINYASR_ENTRY_KEYS = {
    "repo",
    "revision",
    "executor",
    "opt_in",
    "max_concurrency",
    "download_patterns",
    "default_source_lang",
    "languages",
}


def _tinyasr_entries(registry_name: str) -> dict[str, dict]:
    registry = json.loads((_ROOT / registry_name).read_text())["models"]
    return {
        slug: entry
        for slug, entry in registry.items()
        if entry.get("executor") == "tinyasr"
    }


@pytest.mark.parametrize("registry_name", _REGISTRIES)
def test_builtin_tinyasr_packs_are_pinned_opt_in_and_minimal(
    registry_name: str,
) -> None:
    entries = _tinyasr_entries(registry_name)

    assert len(entries) == _TINYASR_PACK_COUNT
    for slug, entry in entries.items():
        assert slug.startswith(_TINYASR_PREFIX)
        pack = slug.removeprefix(_TINYASR_PREFIX)
        spoken = [code for code in entry["languages"] if code != "auto"]
        is_multilingual = len(spoken) > 1
        expected_downloads = [f"models/{pack}.tzf.gz", *_TINYASR_SHARED_FILES]
        if is_multilingual:
            expected_downloads.append(_TINYASR_LANGUAGE_ID)

        assert set(entry) == _TINYASR_ENTRY_KEYS, slug
        assert entry["repo"] == _TINYASR_REPO
        assert entry["revision"] == _TINYASR_REVISION
        assert entry["opt_in"] is True
        assert entry["max_concurrency"] == 4
        assert entry["download_patterns"] == expected_downloads, slug
        assert len(set(spoken)) == len(spoken), slug
        if is_multilingual:
            assert entry["languages"][0] == "auto", slug
            assert entry["default_source_lang"] == "auto", slug
        else:
            assert entry["languages"] == spoken, slug
            assert entry["default_source_lang"] == spoken[0], slug


@pytest.mark.parametrize("registry_name", _REGISTRIES)
def test_builtin_tinyasr_languages_are_accepted_by_stream_start(
    registry_name: str,
) -> None:
    for slug, entry in _tinyasr_entries(registry_name).items():
        for code in entry["languages"]:
            config = parse_start_message(
                {
                    "type": "start",
                    "model": slug,
                    "encoding": "pcm_s16le",
                    "sample_rate": 16000,
                    "channels": 1,
                    "language": code,
                }
            )
            assert config.language in {code, None}, (slug, code)


def test_builtin_tinyasr_entries_match_across_registries() -> None:
    cpu, cuda = (_tinyasr_entries(name) for name in _REGISTRIES)

    assert cpu == cuda
    assert cpu["tinyasr-en-ru-uk"] == {
        "repo": _TINYASR_REPO,
        "revision": _TINYASR_REVISION,
        "executor": "tinyasr",
        "opt_in": True,
        "max_concurrency": 4,
        "download_patterns": [
            "models/en-ru-uk.tzf.gz",
            "models/silero_vad.onnx.gz",
            "models/tinypar.tpar.gz",
            "models/tinylid.bin.gz",
        ],
        "default_source_lang": "auto",
        "languages": ["auto", "en", "ru", "uk"],
    }
