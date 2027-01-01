"""Dia 1.6B dialogue synthesis through the bundled Transformers runtime."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from .base import SynthesisResult, waveform_to_pcm
from .reference_tts import CustomReferenceVoices, _reference, reference_transcript

_DAC_REPO = "descript/dac_44khz"
_DAC_REVISION = "c1bc521685adf9cfe247bc39a5ca58917eda1ac4"
_DEFAULT_VOICE = "default"
_SPEAKERS = ("[S1]", "[S2]")
_MAX_INPUT_CHARS = 4_000
_MAX_REFERENCE_SECONDS = 12
_DEFAULT_TOKEN_LIMIT = 1024


class DiaBackend(CustomReferenceVoices):
    def __init__(self, model_id: str, repo: str, model_path: Path, device: str) -> None:
        self.model_id = model_id
        self.repo = repo
        self.model_path = model_path
        self._device = device
        self._lock = asyncio.Lock()
        self._model: tuple[Any, Any] | None = None
        self._last_used: float | None = None

    def voices(self) -> list[str]:
        return [_DEFAULT_VOICE, *(v for v in super().voices() if v != _DEFAULT_VOICE)]

    def voice_origins(self) -> dict[str, str]:
        return super().voice_origins() | {_DEFAULT_VOICE: "builtin"}

    def default_voice(self) -> str:
        return _DEFAULT_VOICE

    def loaded(self) -> bool:
        return self._model is not None

    def last_used_secs_ago(self) -> float | None:
        if self._last_used is None:
            return None
        return time.monotonic() - self._last_used

    async def get_model(self) -> tuple[Any, Any]:
        async with self._lock:
            if self._model is None:
                self._model = await asyncio.to_thread(self._load_sync)
            self._last_used = time.monotonic()
            return self._model

    async def unload(self) -> None:
        async with self._lock:
            self._model = None
            self._last_used = None

    def _load_sync(self) -> tuple[Any, Any]:
        import torch
        from transformers import (
            DacModel,
            DiaFeatureExtractor,
            DiaForConditionalGeneration,
            DiaProcessor,
            DiaTokenizer,
        )

        if not self._device.startswith("cuda"):
            raise ValueError("Dia requires a CUDA device")
        path = str(self.model_path)
        feature_extractor = DiaFeatureExtractor.from_pretrained(
            path, local_files_only=True
        )
        tokenizer = DiaTokenizer.from_pretrained(path, local_files_only=True)
        codec = DacModel.from_pretrained(
            _DAC_REPO, revision=_DAC_REVISION, local_files_only=True
        ).eval()
        processor = DiaProcessor(feature_extractor, tokenizer, codec)
        model = (
            DiaForConditionalGeneration.from_pretrained(
                path, local_files_only=True, dtype=torch.bfloat16
            )
            .to(self._device)
            .eval()
        )
        return model, processor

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
        if not text.startswith(_SPEAKERS):
            text = f"{_SPEAKERS[0]} {text}"
        reference = (
            None if voice == _DEFAULT_VOICE else _reference(self._catalog(), voice)
        )
        model, processor = await self.get_model()
        async with self._lock:
            try:
                return await asyncio.to_thread(
                    self._generate, model, processor, text, reference, sampling or {}
                )
            finally:
                self._last_used = time.monotonic()

    def _generate(
        self,
        model: Any,
        processor: Any,
        text: str,
        reference: Path | None,
        options: dict[str, Any],
    ) -> SynthesisResult:
        import torch

        rate = processor.feature_extractor.sampling_rate
        kwargs: dict[str, Any] = {}
        if reference is not None:
            import soundfile
            from scipy.signal import resample_poly

            transcript = reference_transcript(reference, _MAX_INPUT_CHARS, "Dia")
            with soundfile.SoundFile(reference) as audio:
                native_rate = audio.samplerate
                if audio.frames > _MAX_REFERENCE_SECONDS * native_rate:
                    raise ValueError("Dia reference audio must be at most 12 seconds")
                samples = audio.read(dtype="float32", always_2d=True).mean(axis=1)
            kwargs["audio"] = resample_poly(samples, rate, native_rate)
            if not transcript.startswith(_SPEAKERS):
                transcript = f"{_SPEAKERS[0]} {transcript}"
            text = f"{transcript} {text}"
        inputs = processor(text=text, return_tensors="pt", **kwargs).to(self._device)
        decode_kwargs = {}
        if reference is not None:
            decode_kwargs["audio_prompt_len"] = processor.get_audio_prompt_len(
                inputs["decoder_attention_mask"]
            )
        generation = {"max_new_tokens": _DEFAULT_TOKEN_LIMIT} | options
        with torch.inference_mode():
            output = model.generate(**inputs, **generation)
            waveform = processor.batch_decode(output, **decode_kwargs)[0]
        return waveform_to_pcm(waveform, rate)
