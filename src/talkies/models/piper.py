"""Run a Piper VITS voice through the local Sherpa-ONNX runtime."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from .base import SynthesisResult, waveform_to_pcm

_VOICE = "ljspeech"
_MODEL_FILE = "en_US-ljspeech-medium.onnx"
_MAX_INPUT_CHARS = 4_000
_DEFAULT_NOISE_SCALE = 0.667
_DEFAULT_NOISE_SCALE_W = 0.8
_DEFAULT_SILENCE_SCALE = 0.2
_DEFAULT_NOISE = (_DEFAULT_NOISE_SCALE, _DEFAULT_NOISE_SCALE_W)


class PiperBackend:
    def __init__(self, model_id: str, repo: str, model_path: Path) -> None:
        self.model_id = model_id
        self.repo = repo
        self.model_path = model_path
        self._lock = asyncio.Lock()
        self._model: Any = None
        self._noise = _DEFAULT_NOISE
        self._last_used: float | None = None

    def voices(self) -> list[str]:
        return [_VOICE]

    def default_voice(self) -> str:
        return _VOICE

    def voice_origins(self) -> dict[str, str]:
        return {_VOICE: "builtin"}

    def loaded(self) -> bool:
        return self._model is not None

    def last_used_secs_ago(self) -> float | None:
        if self._last_used is None:
            return None
        return time.monotonic() - self._last_used

    async def get_model(self) -> Any:
        async with self._lock:
            return await self._get_model(_DEFAULT_NOISE)

    async def _get_model(self, noise: tuple[float, float]) -> Any:
        if self._model is None or self._noise != noise:
            self._model = None
            self._model = await asyncio.to_thread(self._load_sync, *noise)
            self._noise = noise
        self._last_used = time.monotonic()
        return self._model

    def _load_sync(self, noise_scale: float, noise_scale_w: float) -> Any:
        import sherpa_onnx

        model = self.model_path / _MODEL_FILE
        tokens = self.model_path / "tokens.txt"
        data = self.model_path / "espeak-ng-data"
        if not (model.is_file() and tokens.is_file() and data.is_dir()):
            raise FileNotFoundError("Piper voice snapshot is incomplete")
        vits = sherpa_onnx.OfflineTtsVitsModelConfig(
            model=str(model),
            tokens=str(tokens),
            data_dir=str(data),
            noise_scale=noise_scale,
            noise_scale_w=noise_scale_w,
        )
        config = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(vits=vits, provider="cpu")
        )
        if not config.validate():
            raise ValueError("invalid Piper voice configuration")
        return sherpa_onnx.OfflineTts(config)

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
        if voice != _VOICE:
            raise ValueError("unknown Piper voice")
        options = sampling or {}
        noise = (
            options.get("noise_scale", _DEFAULT_NOISE_SCALE),
            options.get("noise_scale_w", _DEFAULT_NOISE_SCALE_W),
        )
        silence_scale = options.get("silence_scale", _DEFAULT_SILENCE_SCALE)
        async with self._lock:
            model = await self._get_model(noise)
            try:
                return await asyncio.to_thread(
                    self._generate, model, text, speed, silence_scale
                )
            finally:
                self._last_used = time.monotonic()

    @staticmethod
    def _generate(
        model: Any, text: str, speed: float, silence_scale: float
    ) -> SynthesisResult:
        import sherpa_onnx

        config = sherpa_onnx.GenerationConfig()
        config.speed = speed
        config.silence_scale = silence_scale
        audio = model.generate(text, config)
        return waveform_to_pcm(audio.samples, audio.sample_rate)
