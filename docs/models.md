---
title: "Models and registries"
description: "Every bundled Talkies ASR and TTS slug, which image ships it, registry fields, phoneme models, speech controls and custom registries."
nav_order: 3
---

# Models and registries

The CPU image copies [`models-cpu.json`](https://github.com/psyb0t/docker-talkies/blob/main/models-cpu.json) to
`/app/models.json`; the CUDA image copies [`models.json`](https://github.com/psyb0t/docker-talkies/blob/main/models.json). `TALKIES_ENABLED_MODELS` is a comma-separated allowlist
that limits both boot-time downloads and the model surface exposed by the API.
The CPU image enables only `kokoro-82m` for TTS by default. The CUDA image
only enables `qwen3-tts-1.7b` for TTS by default. ASR defaults are unchanged.
Set the allowlist to all the slugs you want, including any default ones you
want to keep. A custom registry can set `default_tts` to a non-opt-in entry.
Entries with `opt_in: true` only appear when selected explicitly.

## Bundled ASR models

| Slug | Registry repository | Executor | CPU | CUDA | Live ASR |
|---|---|---|---:|---:|---|
| `whisper-large-v3` | `Systran/faster-whisper-large-v3` | `whisper` | yes | yes | bounded rolling decoder |
| `whisper-large-v3-turbo` | `deepdml/faster-whisper-large-v3-turbo-ct2` | `whisper` | yes | yes | bounded rolling decoder |
| `canary-180m-flash` | `nvidia/canary-180m-flash` | `canary_multitask` | yes | yes | no |
| `nemotron-3.5-asr-0.6b` | `mudler/parakeet-cpp-gguf` | `parakeet_cpp` | yes | yes | native |
| `nemotron-labs-unified-asr-0.6b` | `mudler/parakeet-cpp-gguf` | `parakeet_cpp` | yes | yes | no |
| `parakeet-tdt-0.6b-v3` | `nvidia/parakeet-tdt-0.6b-v3` | `parakeet` | no | yes | no |
| `canary-1b-flash` | `nvidia/canary-1b-flash` | `canary_multitask` | no | yes | no |
| `canary-qwen-2.5b` | `nvidia/canary-qwen-2.5b` | `canary_salm` | no | yes | no |
| `sherpa-zipformer-en-left-64` | `csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26` | `sherpa` | yes | yes | native |
| `sherpa-zipformer-en-left-128` | `csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26` | `sherpa` | yes | yes | native |
| `sherpa-zipformer-en-int8-left-64` | `csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26` | `sherpa` | yes | yes | native |
| `sherpa-zipformer-en-int8-left-128` | `csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26` | `sherpa` | yes | yes | native |
| `vosk-small-en-us-0.15` | `aglaia-models/vosk-model-small-en-us-0.15` | `vosk` | yes | yes | native (CPU decoder) |
| `wav2vec2-xlsr-53-espeak` | `facebook/wav2vec2-xlsr-53-espeak-cv-ft` | `wav2vec2_phoneme` | yes | yes | no |
| `zipa-ipa` | `anyspeech/zipa-small-crctc-500k` | `sherpa_offline_ctc` | yes | yes | no |
| `tinyasr-*` ([38 language packs](#tinyasr-language-packs)) | `TelegramMessenger/TinyASR` | `tinyasr` | yes | yes | native |

All ASR slugs use `POST /v1/audio/transcriptions`. A registry may provide the
default source language, target language, and task; request `language` wins
over the source-language default. The bundled Nemotron 3.5 entry uses the
`nemotron-3.5-asr-streaming-0.6b-q8_0.gguf` file and defaults its source
language to `auto`. Its bundled `max_concurrency` is two in both registries.
Nemotron Labs Unified supports 25 languages and defaults to `auto`. For
Romanian, send `model=nemotron-labs-unified-asr-0.6b` and `language=ro`
to `POST /v1/audio/transcriptions`. The current parakeet.cpp build serves
this checkpoint through file transcription.
Talkies downloads the Q8_0 GGUF from the pinned registry revision at runtime
under the [OpenMDW 1.1 model license](https://huggingface.co/nvidia/nemotron-labs-unified-asr-0.6b).
The model admits one request at a time.

The CPU image executes its parakeet.cpp backend on CPU. The CUDA image installs
the SHA-256-pinned upstream v0.5.0 CUDA 12 binary bundle for GPU offload and
keeps the bundle's CUDA libraries isolated from the Python ML stack.

The registry declares English for Canary-180M, English/German/French/Spanish
for Canary-1B, English for Canary-Qwen, and `auto` plus 23 named language codes
for Nemotron 3.5; the three Canary entries default their source language to
English. The Whisper and Parakeet-TDT entries do not pin a registry language.
`canary-qwen-2.5b` also declares `Qwen/Qwen3-1.7B` as a dependent snapshot.

### Sherpa-ONNX and Vosk choices

The four Sherpa slugs are English Zipformer transducer variants. `left-64` and
`left-128` select the model's left-context configuration; the `int8` choices
use quantized weights. Select exactly the trade-off you want with
`TALKIES_ENABLED_MODELS`; the entrypoint downloads only that slug's tokens and
matching encoder, decoder, and joiner files, not all four variants. The FP32
model files are substantially larger than their INT8 counterparts.

Sherpa uses CPU in the CPU image and its native CUDA provider in the CUDA image
when Talkies runs with `--gpus all`. `vosk-small-en-us-0.15` is English-only
and always decodes on CPU, including in the CUDA image. All five models support
the live WebSocket API and the OpenAI-compatible file-transcription API. See
[Streaming](streaming.md#sherpa-onnx-and-vosk) for protocol and file-route
details.

### TinyASR language packs

The 38 `tinyasr-*` slugs run TinyASR, a small recognizer that returns
punctuated, capitalized text with word times. Each slug is one language pack
of 31 to 40 MB that recognizes 1 to 12 languages; together they cover 73
languages. They decode on CPU in both images, and none is enabled by default:
add the slug you want to `TALKIES_ENABLED_MODELS`. Talkies downloads the pack
from the pinned registry revision under Apache-2.0, with Silero VAD (MIT) and
TinyASR's paragraph and language identification models.

TinyASR recognizes one language at a time. Send `language` with one of the
pack's codes to choose it. A multilingual pack defaults to `auto`: Talkies
picks one of the pack's languages from the first minute of a file, or after
about 3 seconds of a live stream. Live partials start after that choice, so
send `language` when you know it. If a stream has no speech in its first 10
seconds, the pack's first language is used. A plain code such as `uz` or `ar`
selects that language's first variant. Use `sr-Latn` for Serbian in Latin
script, `nb` or `nn` for Norwegian, and `apc` for Levantine Arabic.

Live ASR reports each finished sentence as an `endpoint` event. File
transcription runs TinyASR's full-context pass, which is slower than the live
decoder and more accurate, and breaks long text into paragraphs. Each entry
admits four requests at a time.

| Slug | Languages | Default |
|---|---|---|
| `tinyasr-am` | `am` | `am` |
| `tinyasr-ar` | `ar`, `ar-EG`, `apc`, `ar-Gulf`, `ar-IQ`, `ar-MA`, `ar-DZ`, `ar-TN`, `ar-LY`, `ar-SD`, `ar-YE`, `ar-MR` | `auto` |
| `tinyasr-be` | `be` | `be` |
| `tinyasr-bg-sr-hr-bs-sl-mk` | `bg`, `sr`, `sr-Latn`, `hr`, `bs`, `sl`, `mk` | `auto` |
| `tinyasr-bn` | `bn` | `bn` |
| `tinyasr-el` | `el` | `el` |
| `tinyasr-en-es-it-pt` | `en`, `es`, `it`, `pt` | `auto` |
| `tinyasr-en-fa` | `en`, `fa` | `auto` |
| `tinyasr-en-km` | `en`, `km` | `auto` |
| `tinyasr-en-ru-uk` | `en`, `ru`, `uk` | `auto` |
| `tinyasr-fa` | `fa` | `fa` |
| `tinyasr-fr-de` | `fr`, `de` | `auto` |
| `tinyasr-gu-bn-pa-si-or-as` | `gu`, `bn`, `pa`, `si`, `or`, `as` | `auto` |
| `tinyasr-he` | `he` | `he` |
| `tinyasr-hi-mr-ur` | `hi`, `hi-Deva`, `mr`, `mr-Deva`, `ur` | `auto` |
| `tinyasr-hu-fi-et` | `hu`, `fi`, `et` | `auto` |
| `tinyasr-id-ms` | `id`, `ms` | `auto` |
| `tinyasr-ja` | `ja`, `ja-Hira`, `ja-Kana` | `auto` |
| `tinyasr-ka-hy` | `ka`, `hy` | `auto` |
| `tinyasr-kk-ky` | `kk`, `ky` | `auto` |
| `tinyasr-ko` | `ko` | `ko` |
| `tinyasr-ku` | `ku-Kurmanji`, `ku-Sorani` | `auto` |
| `tinyasr-lt-lv` | `lt`, `lv` | `auto` |
| `tinyasr-mn` | `mn` | `mn` |
| `tinyasr-my` | `my` | `my` |
| `tinyasr-nl-sv-no-da-is-af` | `nl`, `sv`, `nb`, `nn`, `da`, `is`, `af` | `auto` |
| `tinyasr-pl-cs-sk` | `pl`, `cs`, `sk` | `auto` |
| `tinyasr-ro-sq` | `ro`, `sq` | `auto` |
| `tinyasr-ta-te-kn-ml` | `ta`, `te`, `kn`, `ml` | `auto` |
| `tinyasr-tg` | `tg` | `tg` |
| `tinyasr-th-lo` | `th`, `lo` | `auto` |
| `tinyasr-tk` | `tk` | `tk` |
| `tinyasr-tr-az` | `tr`, `az` | `auto` |
| `tinyasr-tt-ba` | `tt`, `ba` | `auto` |
| `tinyasr-uz` | `en`, `uz-Latn`, `uz-Latin-Russian`, `uz-Cyrl` | `auto` |
| `tinyasr-vi` | `vi` | `vi` |
| `tinyasr-yue` | `yue` | `yue` |
| `tinyasr-zh` | `zh-Hans`, `zh-Hant` | `auto` |

### Phoneme recognition

`wav2vec2-xlsr-53-espeak` and `zipa-ipa` recognize phones rather than words.
They run no language model and no lexicon, so the output is the phones the
acoustic model heard, not the nearest dictionary word: a mispronunciation stays
visible instead of being corrected away. Both use `POST /v1/audio/transcriptions`
like every other ASR slug, and neither does live streaming.

The `text` field is a space-separated IPA phone stream. `zipa-ipa` returns one
segment per file; `wav2vec2-xlsr-53-espeak` returns one segment per VAD region
when the audio is long enough to be chunked. A `verbose_json` request lists
each phone as a `words` entry with `start` and `end` in seconds; `srt` and
`vtt` are built from the segments. `timestamp_granularities[]` alone does not
add timings to a `json` or `text` response.
`language` is accepted and echoed but does not steer decoding; both models are
language-neutral. Translation and task modes do not apply.

`wav2vec2-xlsr-53-espeak` is the wav2vec2 XLSR-53 checkpoint fine-tuned on
CommonVoice phonemes. It emits eSpeak-style IPA over a 392-symbol vocabulary,
the same alphabet the Kokoro G2P path uses. Code and weights are Apache-2.0,
the repository is ungated, and the download is 1.3 GB. It needs no extra image
dependency because `Wav2Vec2ForCTC` already ships with the bundled transformers.
Audio longer than `TALKIES_VAD_CHUNK_THRESHOLD` is VAD-chunked before decoding,
since the model uses full self-attention.

`zipa-ipa` is the ZIPA (Zipformer IPA) small CTC checkpoint, served through the
sherpa-onnx runtime already in the images via the `sherpa_offline_ctc` executor.
The download is a 71 MB int8 model plus its token table, and it decodes a whole
file in one pass at tens of times realtime on CPU. The weights repository
carries no license tag; the training code and checkpoint lineage are permissive
(MIT and Apache-2.0), and the weights download at runtime rather than shipping
in the image.

## Bundled TTS models

| Slug | Registry repository | Executor (mode) | CPU | CUDA | Default voice |
|---|---|---|---:|---:|---|
| `kokoro-82m` | `hexgrad/Kokoro-82M` | `kokoro` | yes | yes | `af_heart` |
| `kokoro-82m-nvidia` | `nvidia/kokoro-82M-onnx-opt` | `kokoro_nvidia` | yes | yes | `af_heart` |
| `qwen3-tts-0.6b` | `Qwen/Qwen3-TTS-12Hz-0.6B-Base` | `qwen3_tts` (`base`) | no | yes | `alloy` |
| `qwen3-tts-1.7b` | `Qwen/Qwen3-TTS-12Hz-1.7B-Base` | `qwen3_tts` (`base`) | no | yes | `alloy` |
| `qwen3-tts-0.6b-custom` | `Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice` | `qwen3_tts` (`custom_voice`) | no | yes | `Vivian` |
| `qwen3-tts-1.7b-custom` | `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` | `qwen3_tts` (`custom_voice`) | no | yes | `Vivian` |
| `qwen3-tts-1.7b-design` | `Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign` | `qwen3_tts` (`voice_design`) | no | yes | `design` |
| `chatterbox-turbo` | `ResembleAI/chatterbox-turbo` | `chatterbox` | no | yes | `builtin` |
| `index-tts-2.5` | `IndexTeam/IndexTTS-2.5` | `index_tts` | no | opt-in | First custom voice |
| `zonos3-mini` | `Zyphra/ZONOS3-Mini` | `zonos3` | no | opt-in | First custom voice |
| `voxcpm2` | `openbmb/VoxCPM2` | `voxcpm` | no | opt-in | First custom voice |
| `piper-en-us-ljspeech` | `csukuangfj/vits-piper-en_US-ljspeech-medium` | `piper` | opt-in | opt-in (CPU) | `ljspeech` |
| `leokani-4.5m` | `milliwattlabs/leokani-tts-4.5M` | `leokani` | opt-in | opt-in (CPU) | `dala` |
| `sanotts-heart` | `ampixa/sanoTTS` | `sanotts` | opt-in | opt-in (CPU) | `heart` |
| `outetts-0.2-500m` | `OuteAI/OuteTTS-0.2-500M-GGUF` | `outetts` | opt-in | opt-in (CPU) | `default` |
| `dia-1.6b` | `nari-labs/Dia-1.6B-0626` | `dia` | no | opt-in | `default` |
| `omnivoice` | `k2-fsa/OmniVoice` | `omnivoice` | no | opt-in | `default` |
| `vibevoice-1.5b` | `vibevoice/VibeVoice-1.5B-hf` | `vibevoice` | no | opt-in | `default` |

### Native speech controls

Use the usual `model`, `input`, `voice` and `response_format` fields on
`POST /v1/audio/speech`. Call `GET /v1/audio/speech/config/{model_id}`
for the JSON Schema of that model's `config.extra` object. The schema gives
field names, types and bounds. Omitted fields use the backend defaults.

| Model | Controls in `config.extra` |
| --- | --- |
| Kokoro and Kokoro ONNX | No native extras. Use the shared `speed` and `voice` fields. |
| Qwen3 | `temperature`, `top_k`, `top_p`, `repetition_penalty`, `max_new_tokens`, `do_sample` |
| Chatterbox Turbo | `temperature`, `top_k`, `top_p`, `repetition_penalty` |
| IndexTTS 2.5 | `emotion_voice`, `emotion_strength`, `max_text_tokens_per_segment`, `temperature`, `top_k`, `top_p`, `repetition_penalty`, `do_sample` |
| ZONOS3 Mini | `voice_controls`, `max_new_tokens` |
| VoxCPM2 | `cfg_value`, `inference_timesteps`, `max_len` |
| Piper | `noise_scale`, `noise_scale_w`, `silence_scale` |
| Leokani | `input_is_phonemes`, for input in the model's phoneme alphabet |
| sanoTTS | `duration_length_scale`, which overrides the shared `speed` |
| OuteTTS | `temperature`, `top_k`, `top_p`, `min_p`, `repetition_penalty`, `max_new_tokens`, `seed` |
| Dia | `guidance_scale`, `temperature`, `top_k`, `top_p`, `repetition_penalty`, `max_new_tokens`, `do_sample` |
| OmniVoice | `duration`, `num_step`, `guidance_scale`, `t_shift`, `layer_penalty_factor`, `position_temperature`, `class_temperature`, `denoise`, `preprocess_prompt`, `postprocess_output`, `audio_chunk_duration`, `audio_chunk_threshold`, `pad_duration`, `fade_duration` |
| VibeVoice | `speaker_voices`, `guidance_scale`, `num_diffusion_steps`, `max_new_tokens` |

### Dialogue and cloning

Dia reads `[S1]` and `[S2]` in `input` for two-speaker dialogue.
A custom `voice` uses its WAV and matching `.txt` as a reference prefix.
The supplied script starts after that prefix. Use the `default` voice to
generate without a reference.

VibeVoice reads up to four speakers, one `[S1]` through `[S4]` turn per
line. Its optional `speaker_voices` list maps speakers by position to
`default` or custom WAV names from `GET /v1/audio/voices`. It loads the
Transformers-converted checkpoint linked by the
[Transformers documentation](https://huggingface.co/docs/transformers/main/en/model_doc/vibevoice).
See the [Microsoft model card](https://huggingface.co/microsoft/VibeVoice-1.5B)
for language coverage and intended uses.

### OmniVoice

Enable `omnivoice` in the CUDA image's `TALKIES_ENABLED_MODELS` list.
With a custom `voice` ID, Talkies clones from the registered WAV and its
matching transcript TXT. List IDs with `GET /v1/audio/voices`. Use
`voice: default` for generation without a recording or for voice design
with `instructions`. Talkies rejects `instructions` with a custom voice.

Put these short reactions in `input` at the point where they should sound.

| Cue | Tags |
| --- | --- |
| Laugh or sigh | `[laughter]`, `[sigh]` |
| Acknowledgment | `[confirmation-en]` |
| Questioning interjection | `[question-en]`, `[question-ah]`, `[question-oh]`, `[question-ei]`, `[question-yi]` |
| Surprised interjection | `[surprise-ah]`, `[surprise-oh]`, `[surprise-wa]`, `[surprise-yo]` |
| Dissatisfied interjection | `[dissatisfaction-hnn]` |

```json
{
  "model": "omnivoice",
  "voice": "my-reference",
  "language": "en",
  "input": "[sigh] That button moved again.",
  "response_format": "wav"
}
```

These cues can vary between takes or be skipped. Use a reference with the
delivery you want and listen to each take. For pacing, use `speed` or set
`config.extra.duration` in seconds to target a fixed slot. To see the other
model controls and bounds, call `GET /v1/audio/speech/config/omnivoice`.
See [upstream prompting](https://github.com/k2-fsa/OmniVoice#non-verbal--pronunciation-control)
for pronunciation overrides, including English phonemes and Chinese pinyin.
The [pinned checkpoint license](https://huggingface.co/k2-fsa/OmniVoice/blob/3fc979d1cd72492cd679c5ac2611e0d7ac047ba1/README.md#license)
limits use to noncommercial purposes.

### Lightweight voices and upstream terms

Piper uses the Sherpa-ONNX build of the
[LJ Speech voice](https://huggingface.co/csukuangfj/vits-piper-en_US-ljspeech-medium).
Leokani runs the publisher's INT8 ONNX model and its pinned inference code.
See the [Milliwatt Labs model license](https://milliwattlabs.com/license/)
for commercial registration and watermark terms. sanoTTS uses the original
Heart voice from the [Ampixa model repository](https://huggingface.co/ampixa/sanoTTS).
OuteTTS uses the publisher's [noncommercial 0.2 checkpoint](https://huggingface.co/OuteAI/OuteTTS-0.2-500M-GGUF)
with the llama.cpp maintainers' WavTokenizer export. These voices use CPU
in both Talkies images.

`GET /v1/audio/voices` is the source of truth for a model's valid voices.
Qwen3 `base` voices are `.wav` files below `/opt/talkies/qwen3-voices` or
`/data/custom-voices`, named without the extension. A sibling `.txt` is its
reference transcript and a sibling `.lang` changes its language label. Custom
voices shadow built-ins of the same name.

For `custom_voice`, `voice` is a built-in speaker name. The 1.7B model accepts
`instructions` as an emotion/style prompt; the 0.6B checkpoint ignores it.
For `voice_design`, the valid voice is `design` and `instructions` must be a
non-empty voice description. Qwen3 produces 24 kHz mono PCM and can stream it
with `response_format="pcm"`; see [Speech](api.md#speech).

### Chatterbox Turbo

English-only, 24 kHz mono, buffered (no PCM streaming). `voice` is either
`builtin`, the speaker shipped inside the checkpoint, or the name of a `.wav`
below `/data/custom-voices`, extension stripped, nested paths preserved. Unlike
Qwen3 no reference transcript is needed, but the clip must be **longer than 5
seconds**; shorter clips are rejected with a 400. `speed` has no effect and is
ignored.

Emotion and non-verbal sounds are written inline in `input` as bracketed tags.
They are real tokens in the model's tokenizer, so only these 19 work:

`[angry]` `[fear]` `[surprised]` `[whispering]` `[advertisement]` `[dramatic]`
`[narration]` `[crying]` `[happy]` `[sarcastic]` `[clear throat]` `[sigh]`
`[shush]` `[cough]` `[groan]` `[sniff]` `[gasp]` `[chuckle]` `[laugh]`

```json
{
  "model": "chatterbox-turbo",
  "voice": "builtin",
  "input": "Oh, that's hilarious. [chuckle] Anyway [sigh] back to work."
}
```

Every waveform this model produces carries Resemble AI's PerTh neural
watermark. The upstream package applies it unconditionally, so Talkies
substitutes a passthrough when `TALKIES_CHATTERBOX_WATERMARK` is false. It
defaults to true, and the backend logs an info line when it is off. See
[Configuration](configuration.md).

The checkpoint is MIT-licensed and ungated, so the entrypoint downloads it
without a Hugging Face token. Only the files the model loads are fetched;
the repository also ships a 1 GB `s3gen.safetensors` that this backend never
reads.

### Expressive cloning

Add `index-tts-2.5`, `zonos3-mini`, or `voxcpm2` to `TALKIES_ENABLED_MODELS`
alongside the other model slugs you use. For example, an isolated CUDA
instance can use `TALKIES_ENABLED_MODELS=voxcpm2`. Leaving a slug out skips
its download and disables API access. All three use a custom voice WAV under
`/data/custom-voices/`. Use the name from `GET /v1/audio/voices` without
the extension. Each reference can be up to 16 MiB. A transcript is optional
because these backends read the audio directly.

IndexTTS 2.5 supports English, Chinese, Japanese, Spanish and Arabic.
`emotion_voice` selects a second custom WAV for the delivery. As another
option, `instructions` sends a text direction to its emotion model. Use
one per request. IndexTTS uses up to 15 seconds of each reference.
[Model and license](https://huggingface.co/IndexTeam/IndexTTS-2.5).

ZONOS3 Mini uses quantized GGUF weights and supports 43 languages, including
English and Romanian. It infers the language from the input text. Pass a
`voice_controls` object to set the delivery. Supported keys are `angry`,
`happy`, `scared`, `lively`, `pace` and `whisper`. Doses range from -8
to 8. Start with small values. For example, send
`"voice_controls": {"scared": 4, "whisper": 2}` for a hushed line.
[Model and demos](https://huggingface.co/blog/Zyphra/zonos3-mini).

VoxCPM2 produces buffered 48 kHz mono audio. Send the spoken words in
`input` and describe the delivery in `instructions`. Talkies turns these into
VoxCPM2's native `(style description)spoken text` prompt. Use a short description
of the delivery, such as `quiet, tense whisper; slow and deliberate`. For a
comparison, keep the same reference WAV and spoken text and change only the
description. It uses no transcript, inline square-bracket tags, or separate
emotion WAV. Use words such as `slow and deliberate` for pacing. The numeric
`speed` field has no effect on VoxCPM2.
[Upstream prompting guide](https://github.com/OpenBMB/VoxCPM#-controllable-voice-cloning).

IndexTTS and ZONOS3 release VRAM after synthesis. VoxCPM2 stays warm until
unloaded or evicted. All three buffer the result and accept up to 4,000 spoken
text characters per request.
See [Speech](api.md#speech) for fields and output formats.

## Use a custom registry

```bash
docker run --rm -it \
  -p 127.0.0.1:8000:8000 \
  -v "$PWD/talkies-data:/data" \
  -v "$PWD/my-models.json:/app/my-models.json:ro" \
  -e TALKIES_MODELS_FILE=/app/my-models.json \
  -e TALKIES_ENABLED_MODELS=my-asr \
  psyb0t/talkies:latest
```

A registry is a JSON object with a non-empty `models` object that maps each
slug to an entry. Every entry needs a `repo`. `executor` defaults to `whisper`
and must be one of `whisper`, `parakeet`, `parakeet_cpp`, `canary_multitask`,
`canary_salm`, `kokoro`, `kokoro_nvidia`, `qwen3_tts`, `sherpa`,
`sherpa_offline_ctc`, `tinyasr`, `vosk`, `chatterbox`, `wav2vec2_phoneme`,
`piper`, `leokani`, `sanotts`, `outetts`, `dia`, `vibevoice`, or `omnivoice`. The
entrypoint downloads a selected repository into `/data/models/<slug>`. A
missing `repo`, an unknown `executor` or an invalid `max_concurrency` on any
entry stops the server at startup, even when that slug is not enabled.

| Field | Used by | Meaning |
|---|---|---|
| `repo` | all | Hugging Face repository to download; required |
| `executor` | all | Backend that runs the model; default `whisper`. Expressive cloning backends are `index_tts`, `zonos3`, and `voxcpm`. |
| `revision` | all | Branch, tag or commit passed to the snapshot download; pin an immutable commit for reproducible contents |
| `download_patterns` | all | Non-empty array of file patterns that limits the download, useful when one repository holds several variants |
| `opt_in` | all | Set to `true` to require explicit selection in `TALKIES_ENABLED_MODELS` |
| `streaming` | ASR | Set to `false` to restrict an ASR model to file transcription, even when its backend supports WebSocket streaming |
| `max_concurrency` | all | Integer from 1 to 1024; active inference requests admitted across every API |
| `dependencies` | all | Additional snapshots in the Hugging Face cache. Use a repository ID or an object with `repo`, `revision`, and optional `download_patterns`. |
| `default_source_lang` | ASR | Source language used when a request sends no `language` |
| `default_target_lang` | ASR | Target language passed to the backend; defaults to the source language |
| `default_task` | ASR | Task passed to the backend, `asr` by default; `ast` reports `translate` in `verbose_json` |
| `gguf_file` | `parakeet_cpp` | The GGUF file to download and load from the repository |
| `sherpa_config` | `sherpa`, `sherpa_offline_ctc` | Required recognizer file paths and options; see [Streaming](streaming.md#sherpa-onnx-and-vosk) |
| `recognizer_factory` | `sherpa` | Sherpa-ONNX online recognizer constructor; default `from_transducer` |
| `qwen3_mode` | `qwen3_tts` | `base`, `custom_voice` or `voice_design`; default `base` |
| `default_language` | `qwen3_tts` | Language label used when a request sends none; default `English` |

The bundled registries also carry `languages`, `default_voice` and
`modality` on some entries. The server does not read them; the backend
decides the default voice and `GET /v1/models` derives the modality.

Concurrency is an admission limit, not a promise that a backend executes all
admitted requests simultaneously. A backend may serialize access to a shared
native context; parakeet.cpp currently does this for feed and finalize calls.

The authoritative bundled entries are
[`models-cpu.json`](https://github.com/psyb0t/docker-talkies/blob/main/models-cpu.json) and [`models.json`](https://github.com/psyb0t/docker-talkies/blob/main/models.json).
