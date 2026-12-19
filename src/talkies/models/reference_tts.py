from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any

from .. import config
from .base import SynthesisResult

INDEX_TTS = "index_tts"
ZONOS3 = "zonos3"
EMOTION_VOICE = "emotion_voice"
VOICE_CONTROLS = "voice_controls"

_INDEX_PYTHON = Path("/opt/index-venv/bin/python")
_INDEX_RUNNER = Path(__file__).with_name("index_tts_runner.py")
_ZONOS_CLI = Path("/opt/zonos3/zonos3-cli")
_ZONOS_BACKBONE = Path("gguf/backbone-ptq.gguf")
_ZONOS_DIRECTIONS = {
    "angry": "emotions.angry",
    "happy": "emotions.happy",
    "scared": "emotions.scared",
    "lively": "expressive.expressive",
    "pace": "delivery.tempo",
    "whisper": "delivery.whisper",
}
_INDEX_LANGUAGES = {
    "ar": "AR",
    "arabic": "AR",
    "en": "EN",
    "english": "EN",
    "es": "ES",
    "spanish": "ES",
    "ja": "JA",
    "japanese": "JA",
    "zh": "ZH",
    "chinese": "ZH",
}
_TIMEOUT_SECONDS = 300
_MAX_TEXT_CHARS = 4_000
_MAX_INSTRUCTION_CHARS = 512
_MAX_REFERENCE_BYTES = 16 * 1024 * 1024
_MAX_WAV_FRAMES = 44_100 * _TIMEOUT_SECONDS
_DEFAULT_ZONOS_FRAMES = 2_000
_PCM16_BYTES = 2
_MONO_CHANNELS = 1
_MAX_DOSE = 8.0
_CUDA_VISIBLE_DEVICES = "CUDA_VISIBLE_DEVICES"
_FIRST_VISIBLE_CUDA = "cuda:0"
_INDEX_SAMPLING = (
    "temperature", "top_p", "top_k", "do_sample", "repetition_penalty"
)


class CustomReferenceVoices:
    model_id: str

    def _catalog(self) -> dict[str, Path]:
        root = config.CUSTOM_VOICES_DIR.resolve()
        voices = {}
        for path in root.rglob("*.wav"):
            relative = path.relative_to(root)
            if any(part.startswith(".") for part in relative.parts):
                continue
            try:
                resolved = path.resolve(strict=True)
                if resolved.is_relative_to(root) and resolved.is_file():
                    voices[relative.with_suffix("").as_posix()] = resolved
            except (OSError, RuntimeError):
                continue
        return voices

    def voices(self) -> list[str]:
        return sorted(self._catalog())

    def voice_origins(self) -> dict[str, str]:
        return dict.fromkeys(self.voices(), "custom")

    def default_voice(self) -> str:
        voices = self.voices()
        if not voices:
            raise RuntimeError(f"add a custom .wav to use {self.model_id}")
        return voices[0]


class ReferenceTTSBackend(CustomReferenceVoices):
    """Run synthesis in a short-lived process that releases VRAM on exit."""

    def __init__(
        self,
        model_id: str,
        repo: str,
        model_path: Path,
        device: str,
        executor: str,
    ) -> None:
        self.model_id = model_id
        self.repo = repo
        self.model_path = model_path
        self._device = device
        self._executor = executor
        self._lock = asyncio.Lock()
        self._log = logging.getLogger(f"talkies.{executor}.{model_id}")

    def loaded(self) -> bool:
        return False

    def last_used_secs_ago(self) -> float | None:
        return None

    async def get_model(self) -> None:
        runtime = _INDEX_PYTHON if self._executor == INDEX_TTS else _ZONOS_CLI
        if not runtime.is_file():
            raise FileNotFoundError(f"{self.model_id} requires the Talkies CUDA image")
        if not self._device.startswith("cuda"):
            raise ValueError(f"{self.model_id} requires a CUDA device")

    async def unload(self) -> None:
        return None

    async def synthesize(
        self,
        text: str,
        *,
        voice: str,
        speed: float,
        instructions: str | None = None,
        language: str | None = None,
        sampling: dict | None = None,
    ) -> SynthesisResult:
        if not text.strip() or len(text) > _MAX_TEXT_CHARS:
            raise ValueError(f"input must contain 1 to {_MAX_TEXT_CHARS} characters")
        if instructions and len(instructions) > _MAX_INSTRUCTION_CHARS:
            raise ValueError(
                f"instructions must be at most {_MAX_INSTRUCTION_CHARS} characters"
            )
        options = sampling or {}
        catalog = self._catalog()
        reference = _reference(catalog, voice)
        await self.get_model()
        async with self._lock:
            return await asyncio.to_thread(
                self._generate,
                text,
                reference,
                catalog,
                speed,
                instructions,
                language,
                options,
            )

    def _generate(
        self,
        text: str,
        reference: Path,
        catalog: dict[str, Path],
        speed: float,
        instructions: str | None,
        language: str | None,
        options: dict[str, Any],
    ) -> SynthesisResult:
        with tempfile.TemporaryDirectory(prefix="talkies-tts-") as directory:
            output = Path(directory) / "speech.wav"
            environment = os.environ.copy()
            environment[_CUDA_VISIBLE_DEVICES] = self._cuda_device(environment)
            if self._executor == INDEX_TTS:
                command, payload = self._index_request(
                    text,
                    reference,
                    catalog,
                    speed,
                    instructions,
                    language,
                    options,
                    output,
                )
                environment["PYTHONPATH"] = "/opt/index-tts"
                library_path = ":".join(
                    path
                    for path in environment.get("LD_LIBRARY_PATH", "").split(":")
                    if path and not path.startswith("/opt/venv/")
                )
                environment["LD_LIBRARY_PATH"] = "/opt/index-python/lib" + (
                    f":{library_path}" if library_path else ""
                )
            else:
                command = self._zonos_command(reference, output, instructions, options)
                payload = text.encode("utf-8")
            try:
                subprocess.run(
                    command,
                    input=payload,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=environment,
                    cwd=directory,
                    timeout=_TIMEOUT_SECONDS,
                    check=True,
                )
            except subprocess.CalledProcessError as exc:
                self._log.error(
                    "synthesis process failed, exit_status=%d", exc.returncode
                )
                raise RuntimeError("speech synthesis process failed") from None
            except subprocess.TimeoutExpired:
                self._log.error("synthesis process timed out")
                raise RuntimeError("speech synthesis process timed out") from None
            return _read_wav(output)

    def _cuda_device(self, environment: dict[str, str]) -> str:
        # Both runtimes must select the same physical GPU as Talkies, including
        # when NVIDIA already remapped device numbers before container startup.
        _, _, suffix = self._device.partition(":")
        index = int(suffix) if suffix else 0
        visible = environment.get(_CUDA_VISIBLE_DEVICES)
        if visible is None:
            return str(index)
        choices = visible.split(",")
        if index >= len(choices) or not choices[index].strip():
            raise ValueError(f"{self.model_id} cannot access configured CUDA device")
        return choices[index].strip()

    def _index_request(
        self,
        text: str,
        reference: Path,
        catalog: dict[str, Path],
        speed: float,
        instructions: str | None,
        language: str | None,
        options: dict[str, Any],
        output: Path,
    ) -> tuple[list[str], bytes]:
        if options.get(VOICE_CONTROLS):
            raise ValueError("voice_controls is available for ZONOS3-Mini")
        emotion_name = options.get(EMOTION_VOICE)
        if emotion_name and instructions:
            raise ValueError("choose either emotion_voice or instructions")
        emotion = _reference(catalog, emotion_name) if emotion_name else None
        index_language = _INDEX_LANGUAGES.get((language or "en").strip().lower())
        if index_language is None:
            raise ValueError(
                "IndexTTS supports English, Chinese, Japanese, Spanish and Arabic"
            )
        payload = {
            "text": text,
            "reference": str(reference),
            "emotion": str(emotion) if emotion else None,
            "instructions": instructions,
            "language": index_language,
            "speed": speed,
            "emotion_strength": options.get("emotion_strength"),
            "max_text_tokens_per_segment": options.get("max_text_tokens_per_segment"),
            "sampling": {
                key: options[key] for key in _INDEX_SAMPLING if key in options
            },
        }
        command = [
            str(_INDEX_PYTHON),
            "-P",  # Keep Talkies' whisper.py out of IndexTTS' top-level imports.
            str(_INDEX_RUNNER),
            str(self.model_path),
            str(output),
            _FIRST_VISIBLE_CUDA,
        ]
        return command, json.dumps(payload).encode("utf-8")

    def _zonos_command(
        self,
        reference: Path,
        output: Path,
        instructions: str | None,
        options: dict[str, Any],
    ) -> list[str]:
        if instructions or options.get(EMOTION_VOICE):
            raise ValueError("use voice_controls to direct ZONOS3-Mini")
        command = [
            str(_ZONOS_CLI),
            str(self.model_path / _ZONOS_BACKBONE),
            "--gpu",
            "--tts-stdin",
            str(output),
            "--clone",
            str(reference),
            "--max",
            str(options.get("max_new_tokens", _DEFAULT_ZONOS_FRAMES)),
        ]
        for name, dose in (options.get(VOICE_CONTROLS) or {}).items():
            if name not in _ZONOS_DIRECTIONS or not -_MAX_DOSE <= dose <= _MAX_DOSE:
                raise ValueError("invalid ZONOS3-Mini voice control or dose")
            command.extend(("--control", f"{_ZONOS_DIRECTIONS[name]}={dose}"))
        return command


def _reference(catalog: dict[str, Path], name: str) -> Path:
    reference = catalog.get(name)
    if reference is None:
        raise ValueError("unknown custom voice; see GET /v1/audio/voices")
    if not 0 < reference.stat().st_size <= _MAX_REFERENCE_BYTES:
        raise ValueError("custom voice WAV must be nonempty and at most 16 MiB")
    return reference


def reference_transcript(reference: Path, limit: int, model_name: str) -> str:
    root = config.CUSTOM_VOICES_DIR.resolve()
    try:
        path = reference.with_suffix(".txt").resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"{model_name} requires a reference transcript")
        with path.open(encoding="utf-8") as file:
            transcript = file.read(limit + 1).strip()
    except (OSError, RuntimeError, UnicodeError) as exc:
        raise ValueError(
            f"{model_name} needs a readable .txt transcript next to the reference WAV"
        ) from exc
    if not transcript or len(transcript) > limit:
        raise ValueError(f"{model_name} reference transcript is empty or too long")
    return transcript


def _read_wav(output: Path) -> SynthesisResult:
    try:
        with wave.open(str(output), "rb") as wav:
            frames = wav.getnframes()
            if not 0 < frames <= _MAX_WAV_FRAMES:
                raise RuntimeError("invalid synthesis output duration")
            if (
                wav.getnchannels() != _MONO_CHANNELS
                or wav.getsampwidth() != _PCM16_BYTES
            ):
                raise RuntimeError("invalid synthesis output format")
            data = wav.readframes(frames)
            if len(data) != frames * _PCM16_BYTES:
                raise RuntimeError("incomplete synthesis output")
            return SynthesisResult(pcm_int16=data, sample_rate=wav.getframerate())
    except (OSError, EOFError, wave.Error):
        raise RuntimeError("unreadable synthesis output") from None
