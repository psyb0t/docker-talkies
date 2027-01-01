"""Model-specific controls for the OpenAI-compatible speech endpoint."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat


class SpeechConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    extra: dict[str, Any] = Field(
        default_factory=dict,
        description="Settings from this model's speech configuration schema.",
    )


class SpeechOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SamplingOptions(SpeechOptions):
    temperature: Annotated[FiniteFloat, Field(ge=0, le=2)] | None = None
    top_k: Annotated[int, Field(ge=1, le=1000)] | None = None
    top_p: Annotated[FiniteFloat, Field(gt=0, le=1)] | None = None
    repetition_penalty: Annotated[FiniteFloat, Field(ge=0.5, le=2)] | None = None


class QwenOptions(SamplingOptions):
    max_new_tokens: Annotated[int, Field(ge=1, le=2048)] | None = None
    do_sample: bool | None = None


class IndexOptions(SamplingOptions):
    do_sample: bool | None = None
    emotion_voice: Annotated[str, Field(min_length=1, max_length=256)] | None = None
    emotion_strength: Annotated[FiniteFloat, Field(ge=0, le=1)] | None = None
    max_text_tokens_per_segment: Annotated[int, Field(ge=20, le=200)] | None = None


class ZonosOptions(SpeechOptions):
    max_new_tokens: Annotated[int, Field(ge=1, le=2048)] | None = None
    voice_controls: Annotated[dict[str, FiniteFloat], Field(max_length=6)] | None = None


class VoxCPMOptions(SpeechOptions):
    cfg_value: Annotated[FiniteFloat, Field(ge=0, le=10)] | None = None
    inference_timesteps: Annotated[int, Field(ge=1, le=100)] | None = None
    max_len: Annotated[int, Field(ge=1, le=1875)] | None = None


class DiaOptions(SamplingOptions):
    max_new_tokens: Annotated[int, Field(ge=1, le=3072)] | None = None
    guidance_scale: Annotated[FiniteFloat, Field(ge=1, le=10)] | None = None
    do_sample: bool | None = None


class VibeVoiceOptions(SpeechOptions):
    speaker_voices: (
        Annotated[
            list[Annotated[str, Field(min_length=1, max_length=256)]],
            Field(min_length=1, max_length=4),
        ]
        | None
    ) = None
    guidance_scale: Annotated[FiniteFloat, Field(ge=1, le=10)] | None = None
    num_diffusion_steps: Annotated[int, Field(ge=1, le=50)] | None = None
    max_new_tokens: Annotated[int, Field(ge=1, le=16384)] | None = None


class OmniVoiceOptions(SpeechOptions):
    num_step: Annotated[int, Field(ge=1, le=100)] | None = None
    guidance_scale: Annotated[FiniteFloat, Field(ge=0, le=10)] | None = None
    t_shift: Annotated[FiniteFloat, Field(gt=0, le=1)] | None = None
    layer_penalty_factor: Annotated[FiniteFloat, Field(ge=0, le=20)] | None = None
    position_temperature: Annotated[FiniteFloat, Field(ge=0, le=20)] | None = None
    class_temperature: Annotated[FiniteFloat, Field(ge=0, le=10)] | None = None
    denoise: bool | None = None
    preprocess_prompt: bool | None = None
    postprocess_output: bool | None = None
    audio_chunk_duration: Annotated[FiniteFloat, Field(ge=5, le=60)] | None = None
    audio_chunk_threshold: Annotated[FiniteFloat, Field(ge=5, le=120)] | None = None
    pad_duration: Annotated[FiniteFloat, Field(ge=0, le=1)] | None = None
    fade_duration: Annotated[FiniteFloat, Field(ge=0, le=1)] | None = None
    duration: Annotated[FiniteFloat, Field(gt=0, le=300)] | None = None


class LeokaniOptions(SpeechOptions):
    input_is_phonemes: bool | None = None


class SanoOptions(SpeechOptions):
    duration_length_scale: Annotated[FiniteFloat, Field(ge=0.25, le=4)] | None = None


class OuteOptions(SamplingOptions):
    max_new_tokens: Annotated[int, Field(ge=1, le=4096)] | None = None
    min_p: Annotated[FiniteFloat, Field(ge=0, le=1)] | None = None
    seed: Annotated[int, Field(ge=0, le=4294967294)] | None = None


class PiperOptions(SpeechOptions):
    noise_scale: Annotated[FiniteFloat, Field(ge=0, le=2)] | None = None
    noise_scale_w: Annotated[FiniteFloat, Field(ge=0, le=2)] | None = None
    silence_scale: Annotated[FiniteFloat, Field(ge=0, le=2)] | None = None


_OPTIONS: dict[str, type[SpeechOptions]] = {
    "chatterbox": SamplingOptions,
    "dia": DiaOptions,
    "index_tts": IndexOptions,
    "leokani": LeokaniOptions,
    "omnivoice": OmniVoiceOptions,
    "sanotts": SanoOptions,
    "outetts": OuteOptions,
    "piper": PiperOptions,
    "vibevoice": VibeVoiceOptions,
    "qwen3_tts": QwenOptions,
    "voxcpm": VoxCPMOptions,
    "zonos3": ZonosOptions,
}


def options_for(executor: str) -> type[SpeechOptions]:
    return _OPTIONS.get(executor, SpeechOptions)
