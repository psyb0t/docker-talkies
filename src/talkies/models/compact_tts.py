"""Small English TTS models that run entirely on CPU."""

from __future__ import annotations

import asyncio
import time
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any

from .base import SynthesisResult, waveform_to_pcm

LEOKANI = "leokani"
SANO = "sanotts"

_LEOKANI_SCRIPT = Path("/opt/talkies-model-runtimes/leokani.py")
_LEOKANI_WEIGHTS = "leokani-tts-int8.onnx"
_SANO_PACK = "heart"
_MAX_INPUT_CHARS = 4_000


class CompactTTSBackend:
    def __init__(
        self, model_id: str, repo: str, model_path: Path, executor: str
    ) -> None:
        self.model_id = model_id
        self.repo = repo
        self.model_path = model_path
        self._executor = executor
        self._model: Any = None
        self._last_used: float | None = None
        self._lock = asyncio.Lock()

    def voices(self) -> list[str]:
        return [self.default_voice()]

    def default_voice(self) -> str:
        return "dala" if self._executor == LEOKANI else "heart"

    def voice_origins(self) -> dict[str, str]:
        return {self.default_voice(): "builtin"}

    def loaded(self) -> bool:
        return self._model is not None

    def last_used_secs_ago(self) -> float | None:
        if self._last_used is None:
            return None
        return time.monotonic() - self._last_used

    async def get_model(self) -> Any:
        async with self._lock:
            if self._model is None:
                self._model = await asyncio.to_thread(self._load_sync)
            self._last_used = time.monotonic()
            return self._model

    def _load_sync(self) -> Any:
        if self._executor == SANO:
            from sanotts import Synthesizer

            return Synthesizer(voice_dir=self.model_path / _SANO_PACK)

        if not (
            _LEOKANI_SCRIPT.is_file()
            and (self.model_path / _LEOKANI_WEIGHTS).is_file()
        ):
            raise FileNotFoundError("Leokani runtime or voice snapshot is missing")
        spec = spec_from_file_location("talkies_leokani_runtime", _LEOKANI_SCRIPT)
        if spec is None or spec.loader is None:
            raise RuntimeError("Leokani runtime could not be loaded")
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.Leokani(model_dir=str(self.model_path), model=_LEOKANI_WEIGHTS)

    async def unload(self) -> None:
        async with self._lock:
            self._model = None
            self._last_used = None

    async def synthesize(
        self,
        text: str,
        *,
        voice: str,
        speed: float,
        instructions: str | None = None,
        language: str | None = None,
        sampling: dict[str, Any] | None = None,
    ) -> SynthesisResult:
        text = text.strip()
        if not text or len(text) > _MAX_INPUT_CHARS:
            raise ValueError(f"input must contain 1 to {_MAX_INPUT_CHARS} characters")
        if voice != self.default_voice():
            raise ValueError("unknown voice")
        model = await self.get_model()
        async with self._lock:
            try:
                return await asyncio.to_thread(
                    self._generate, model, text, speed, sampling or {}
                )
            finally:
                self._last_used = time.monotonic()

    def _generate(
        self, model: Any, text: str, speed: float, options: dict[str, Any]
    ) -> SynthesisResult:
        if self._executor == SANO:
            audio = model.synthesize(
                text,
                duration_length_scale=options.get("duration_length_scale", 1 / speed),
            )
            return waveform_to_pcm(audio.audio, audio.sample_rate)
        try:
            if options.get("input_is_phonemes"):
                waveform = model.synthesize(phonemes=text, speed=speed)
            else:
                waveform = model.synthesize(text=text, speed=speed)
        except SystemExit as exc:
            raise ValueError("Leokani could not phonemize the input") from exc
        return waveform_to_pcm(waveform, 24_000)
