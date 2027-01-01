from __future__ import annotations

import argparse
import fcntl
import logging
import tempfile
from pathlib import Path
from typing import Any

from . import config

log = logging.getLogger(__name__)
_WEIGHT_SUFFIXES = frozenset(
    {".bin", ".ckpt", ".gguf", ".mdl", ".nemo", ".onnx", ".pt", ".pth", ".safetensors"}
)

_INDEX_TTS_AUXILIARIES = (
    (
        "facebook/w2v-bert-2.0",
        "da985ba0987f70aaeb84a80f2851cfac8c697a7b",
        "w2v-bert-2.0",
        ("config.json", "model.safetensors", "preprocessor_config.json"),
    ),
    (
        "funasr/campplus",
        "e4b6ede7ce16997aff4ae69fbca1f0175e2afede",
        "",
        ("campplus_cn_common.bin",),
    ),
    (
        "nvidia/bigvgan_v2_22khz_80band_256x",
        "633ff708ed5b74903e86ff1298cf4a98e921c513",
        "bigvgan",
        ("config.json", "bigvgan_generator.pt"),
    ),
)
_INDEX_TTS_CACHE = "hf_cache"


def _auxiliary_weights_present(target: Path, entry: dict[str, Any]) -> bool:
    if entry.get("executor") != "index_tts":
        return True
    return all(
        _nonempty_file(target / _INDEX_TTS_CACHE / directory / filename)
        for _, _, directory, filenames in _INDEX_TTS_AUXILIARIES
        for filename in filenames
    )


def _download_auxiliary_weights(target: Path, entry: dict[str, Any]) -> None:
    if _auxiliary_weights_present(target, entry):
        return
    from huggingface_hub import snapshot_download

    for repo, revision, directory, filenames in _INDEX_TTS_AUXILIARIES:
        destination = target / _INDEX_TTS_CACHE / directory
        if all(_nonempty_file(destination / name) for name in filenames):
            continue
        snapshot_download(
            repo,
            revision=revision,
            local_dir=destination,
            allow_patterns=filenames,
        )
    if not _auxiliary_weights_present(target, entry):
        raise FileNotFoundError("IndexTTS auxiliary weights are incomplete")


def _patterns(entry: dict[str, Any]) -> list[str] | None:
    patterns = entry.get("download_patterns")
    if patterns is None:
        return None
    if (
        not isinstance(patterns, list)
        or not patterns
        or any(not isinstance(pattern, str) or not pattern for pattern in patterns)
    ):
        raise ValueError("download_patterns must be a nonempty list of paths")
    return patterns


def _nonempty_file(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _has_weights(target: Path, entry: dict[str, Any]) -> bool:
    patterns = _patterns(entry)
    if patterns is None and entry.get("executor") == "kokoro":
        patterns = ["config.json", "kokoro-v1_0.pth", "voices/*.pt"]
    if patterns is None and entry.get("executor") == "kokoro_nvidia":
        patterns = ["kokoro-82m-v1.0.onnx", "tokens.txt", "voices.bin", "voices.txt"]
    if patterns is not None:
        return all(
            any(_nonempty_file(path) for path in target.glob(pattern))
            for pattern in patterns
        )
    if gguf := entry.get("gguf_file"):
        return _nonempty_file(target / gguf)
    return any(
        path.suffix in _WEIGHT_SUFFIXES
        and not any(part.startswith(".") for part in path.relative_to(target).parts)
        and _nonempty_file(path)
        for path in target.rglob("*")
    )


def _dependency_cached(
    repo: str, revision: str | None, patterns: list[str] | None
) -> bool:
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    try:
        path = snapshot_download(repo, revision=revision, local_files_only=True)
    except LocalEntryNotFoundError:
        return False
    return not patterns or _has_weights(Path(path), {"download_patterns": patterns})


def _dependencies(
    entry: dict[str, Any],
) -> list[tuple[str, str | None, list[str] | None]]:
    return [
        (
            (dep, None, None)
            if isinstance(dep, str)
            else (dep["repo"], dep["revision"], _patterns(dep))
        )
        for dep in entry.get("dependencies") or []
    ]


def weights_cached(target: Path, entry: dict[str, Any]) -> bool:
    return (
        _has_weights(target, entry)
        and _auxiliary_weights_present(target, entry)
        and all(_dependency_cached(*dependency) for dependency in _dependencies(entry))
    )


def download_model(root: Path, slug: str, entry: dict[str, Any]) -> None:
    if not slug or Path(slug).name != slug or slug in (".", ".."):
        raise ValueError("invalid model slug")
    target = root / slug
    if weights_cached(target, entry):
        return
    root.mkdir(parents=True, exist_ok=True)
    with (root / f".{slug}.download.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not _has_weights(target, entry):
            if target.exists():
                _download_snapshot(target, entry)
            else:
                with tempfile.TemporaryDirectory(dir=root, prefix=".download-") as temp:
                    staged = Path(temp) / slug
                    _download_snapshot(staged, entry)
                    staged.rename(target)
        _download_auxiliary_weights(target, entry)
        for dependency, revision, patterns in _dependencies(entry):
            if not _dependency_cached(dependency, revision, patterns):
                from huggingface_hub import snapshot_download

                snapshot_download(
                    dependency, revision=revision, allow_patterns=patterns
                )


def _download_snapshot(target: Path, entry: dict[str, Any]) -> None:
    from huggingface_hub import snapshot_download

    patterns = _patterns(entry)
    if patterns is None and (gguf := entry.get("gguf_file")):
        patterns = [gguf, "README.md", "LICENSE", "config.json"]
    log.info("downloading model weights", extra={"model": target.name})
    snapshot_download(
        entry["repo"],
        revision=entry.get("revision"),
        local_dir=target,
        allow_patterns=patterns,
    )
    if not _has_weights(target, entry):
        raise FileNotFoundError(f"model snapshot incomplete for {target.name}")


def main() -> None:
    from .logging import configure

    parser = argparse.ArgumentParser(
        description="Download weights for enabled Talkies models."
    )
    parser.add_argument("model", nargs="?", help="Download only this enabled model")
    options = parser.parse_args()
    configure()
    registry = config.load_registry()
    if options.model is not None:
        if options.model not in registry:
            parser.error("model is unavailable")
        entry = registry[options.model]
        download_model(config.MODELS_DIR, entry.get("model_slug", options.model), entry)
        return
    entries = {entry.get("model_slug", slug): entry for slug, entry in registry.items()}
    for slug, entry in entries.items():
        download_model(config.MODELS_DIR, slug, entry)


if __name__ == "__main__":
    main()
