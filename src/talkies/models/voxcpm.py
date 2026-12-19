from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from .base import SynthesisResult
from .reference_tts import (
    EMOTION_VOICE,
    VOICE_CONTROLS,
    CustomReferenceVoices,
    _reference,
)

VOXCPM = "voxcpm"

_REQUIRED_FILES = ("config.json", "model.safetensors", "audiovae.pth", "tokenizer.json")
_MAX_INPUT_CHARS = 4_000
_MAX_INSTRUCTION_CHARS = 512
_MAX_OUTPUT_PATCHES = 1_875  # Five minutes at 6.25 patches per second.
_INT16_PEAK = 32_767
_STYLE_DELIMITERS = str.maketrans("()", "  ")


class VoxCPMBackend(CustomReferenceVoices):
    def __init__(self, model_id: str, repo: str, model_path: Path, device: str) -> None:
        self.model_id = model_id
        self.repo = repo
        self.model_path = model_path
        self._device = device
        self._lock = asyncio.Lock()
        self._model: Any = None
        self._last_used: float | None = None

    def loaded(self) -> bool:
        return self._model is not None

    def last_used_secs_ago(self) -> float | None:
        if self._last_used is None:
            return None
        return time.monotonic() - self._last_used

    async def get_model(self) -> Any:
        async with self._lock:
            if self._model is None:
                self._model = await asyncio.to_thread(self._load_model)
            self._last_used = time.monotonic()
            return self._model

    def _load_model(self) -> Any:
        if not self._device.startswith("cuda"):
            raise ValueError(f"{self.model_id} requires a CUDA device")
        if not all((self.model_path / name).is_file() for name in _REQUIRED_FILES):
            raise FileNotFoundError(f"{self.model_id} weights are unavailable")
        try:
            from voxcpm import VoxCPM
        except ModuleNotFoundError as exc:
            raise FileNotFoundError(
                f"{self.model_id} requires the Talkies CUDA image"
            ) from exc
        return VoxCPM(
            voxcpm_model_path=str(self.model_path),
            enable_denoiser=False,
            optimize=False,
            device=self._device,
        )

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
        spoken = text.strip()
        if not spoken or len(spoken) > _MAX_INPUT_CHARS:
            raise ValueError(f"input must contain 1 to {_MAX_INPUT_CHARS} characters")
        if instructions and len(instructions) > _MAX_INSTRUCTION_CHARS:
            raise ValueError(
                f"instructions must be at most {_MAX_INSTRUCTION_CHARS} characters"
            )
        options = sampling or {}
        if EMOTION_VOICE in options or VOICE_CONTROLS in options:
            raise ValueError("use instructions to direct VoxCPM2")
        if instructions:
            style = " ".join(instructions.translate(_STYLE_DELIMITERS).split())
            if style:
                spoken = f"({style}){spoken}"

        reference = _reference(self._catalog(), voice)
        model = await self.get_model()
        try:
            return await asyncio.to_thread(
                self._generate, model, spoken, reference, options
            )
        finally:
            self._last_used = time.monotonic()

    @staticmethod
    def _generate(
        model: Any,
        text: str,
        reference: Path,
        options: dict[str, Any],
    ) -> SynthesisResult:
        import numpy as np

        waveform = model.generate(
            text=text,
            reference_wav_path=str(reference),
            max_len=options.get("max_len", _MAX_OUTPUT_PATCHES),
            cfg_value=options.get("cfg_value", 2.0),
            inference_timesteps=options.get("inference_timesteps", 10),
            retry_badcase=False,
        )
        audio = np.asarray(waveform)
        if audio.ndim != 1 or not audio.size or not np.isfinite(audio).all():
            raise RuntimeError("VoxCPM2 returned invalid audio")
        pcm = (np.clip(audio, -1.0, 1.0) * _INT16_PEAK).astype("<i2")
        return SynthesisResult(
            pcm_int16=pcm.tobytes(),
            sample_rate=int(model.tts_model.sample_rate),
        )
