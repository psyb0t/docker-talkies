"""Speech models that need a separate Transformers runtime."""

from __future__ import annotations

import asyncio
import re
import sys
import time
from pathlib import Path
from typing import Any

from .base import SynthesisResult, waveform_to_pcm
from .reference_tts import CustomReferenceVoices, _reference, reference_transcript

VIBEVOICE = "vibevoice"
OMNIVOICE = "omnivoice"

_RUNTIME = Path("/opt/talkies-dialogue")
_DEFAULT_VOICE = "default"
_MAX_INPUT_CHARS = 32_000
_MAX_AUDIO_TOKENS = 4096
_ROLES = re.compile(r"(?m)^[ \t]*\[S([1-4])\][ \t]*")


class DialogueTTSBackend(CustomReferenceVoices):
    def __init__(
        self, model_id: str, repo: str, model_path: Path, device: str, executor: str
    ) -> None:
        self.model_id = model_id
        self.repo = repo
        self.model_path = model_path
        self._device = device
        self._executor = executor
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
        if not _RUNTIME.is_dir() or not self._device.startswith("cuda"):
            raise FileNotFoundError(f"{self.model_id} requires the Talkies CUDA image")
        if not (self.model_path / "config.json").is_file():
            raise FileNotFoundError(f"{self.model_id} snapshot is incomplete")

        # Each model has its own process. This leaves the other workers on
        # their pinned Transformers release.
        if str(_RUNTIME) not in sys.path:
            sys.path.insert(0, str(_RUNTIME))

        import torch

        if self._executor == OMNIVOICE:
            from omnivoice import OmniVoice

            model = OmniVoice.from_pretrained(
                str(self.model_path),
                device_map=self._device,
                dtype=torch.float16,
                local_files_only=True,
            ).eval()
            return model, None

        from transformers import VibeVoiceForConditionalGeneration, VibeVoiceProcessor

        processor = VibeVoiceProcessor.from_pretrained(
            str(self.model_path), local_files_only=True
        )
        model = VibeVoiceForConditionalGeneration.from_pretrained(
            str(self.model_path),
            device_map=self._device,
            dtype=torch.bfloat16,
            local_files_only=True,
        ).eval()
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
        options = dict(sampling or {})
        model, processor = await self.get_model()
        async with self._lock:
            try:
                if self._executor == OMNIVOICE:
                    return await asyncio.to_thread(
                        self._omni,
                        model,
                        text,
                        voice,
                        language,
                        speed,
                        instructions,
                        options,
                    )
                return await asyncio.to_thread(
                    self._vibe, model, processor, text, voice, options
                )
            finally:
                self._last_used = time.monotonic()

    def _omni(
        self,
        model: Any,
        text: str,
        voice: str,
        language: str | None,
        speed: float,
        instructions: str | None,
        options: dict[str, Any],
    ) -> SynthesisResult:
        kwargs: dict[str, Any] = {}
        if voice == _DEFAULT_VOICE:
            kwargs["instruct"] = instructions
        else:
            if instructions:
                raise ValueError("OmniVoice instructions require the default voice")
            reference = _reference(self._catalog(), voice)
            ref_text = reference_transcript(reference, _MAX_INPUT_CHARS, "OmniVoice")
            kwargs.update(ref_text=ref_text, ref_audio=str(reference))
        audio = model.generate(
            text=text, language=language, speed=speed, **kwargs, **options
        )[0]
        return waveform_to_pcm(audio, int(model.sampling_rate))

    def _vibe(
        self,
        model: Any,
        processor: Any,
        text: str,
        voice: str,
        options: dict[str, Any],
    ) -> SynthesisResult:
        import torch

        speaker_voices = options.pop("speaker_voices", None)
        turns = self._conversation(text, voice, speaker_voices)
        inputs = processor.apply_chat_template(
            turns, return_dict=True, tokenize=True, add_generation_prompt=True
        ).to(model.device, model.dtype)
        generation = {"max_new_tokens": _MAX_AUDIO_TOKENS} | options
        with torch.inference_mode():
            audio = model.generate(**inputs, **generation)[0]
        return waveform_to_pcm(
            audio.detach().cpu().float().numpy().reshape(-1),
            processor.feature_extractor.sampling_rate,
        )

    def _conversation(
        self, text: str, voice: str, speaker_voices: list[str] | None
    ) -> list[dict[str, Any]]:
        parts = _ROLES.split(text)
        if len(parts) == 1:
            pairs = [("1", text)]
        else:
            if parts[0].strip():
                raise ValueError(
                    "start the script with a speaker tag from [S1] to [S4]"
                )
            pairs = list(zip(parts[1::2], parts[2::2]))
        catalog = self._catalog()
        voices = speaker_voices or [voice]
        if speaker_voices and any(int(role) > len(voices) for role, _ in pairs):
            raise ValueError("speaker_voices must cover every speaker in the script")
        references = {
            str(index + 1): _reference(catalog, name)
            for index, name in enumerate(voices)
            if name != _DEFAULT_VOICE
        }
        seen = set()
        turns = []
        for role, line in pairs:
            line = line.strip()
            if not line:
                raise ValueError("each speaker turn needs text")
            content = [{"type": "text", "text": line}]
            if role in references and role not in seen:
                content.append({"type": "audio", "url": str(references[role])})
            seen.add(role)
            turns.append({"role": str(int(role) - 1), "content": content})
        return turns
