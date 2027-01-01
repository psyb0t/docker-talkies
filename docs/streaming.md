---
title: "Streaming"
description: "The Talkies live ASR WebSocket protocol (start message, PCM frames, events, close codes, backends) and Qwen3 raw PCM speech streaming."
nav_order: 5
---

# Streaming

Talkies has two streaming surfaces: a bidirectional WebSocket protocol for live
ASR and incremental raw PCM from Qwen3 TTS over HTTP. The WebSocket route is a
Talkies protocol, separate from OpenAI-compatible file transcription.

## Live ASR over WebSocket

Connect to `ws://host:8000/v1/audio/transcriptions/stream` (or `wss://` behind
TLS). If authentication is enabled, supply `Authorization: Bearer <token>` in
the WebSocket upgrade header. Never place the token in the URL.

### Start and audio contract

The first message must be this JSON object shape:

```json
{
  "type": "start",
  "model": "nemotron-3.5-asr-0.6b",
  "encoding": "pcm_s16le",
  "sample_rate": 16000,
  "channels": 1,
  "language": "auto",
  "interim_results": true,
  "word_timestamps": true
}
```

| Field | Required | Default | Constraint |
|---|---|---|---|
| `type` | yes | none | exactly `start` |
| `model` | yes | none | enabled streaming-capable ASR slug |
| `encoding` | yes | none | exactly `pcm_s16le` |
| `sample_rate` | yes | none | exactly `16000` |
| `channels` | yes | none | exactly `1` |
| `language` | no | backend default | `auto` or a language/locale tag |
| `interim_results` | no | `true` | suppress `partial` events when false |
| `word_timestamps` | no | `false` | request words when a backend can provide them |

Start/control JSON is capped at 4096 UTF-8 bytes; duplicate and unknown fields
are rejected. After a `ready` event, send headerless binary PCM16LE mono frames.
Each frame must be non-empty, even-sized, and no larger than
`TALKIES_STREAM_MAX_FRAME_BYTES`. Frame boundaries do not need to align with
words or utterances.

Convert another audio format before streaming:

```bash
ffmpeg -i input.webm -f s16le -acodec pcm_s16le -ar 16000 -ac 1 input.raw
```

### Minimal Python file client

This client sends 20 ms frames from an already converted file while receiving
events concurrently. Install `websockets` in the client environment.

```python
import asyncio
import json

from websockets.asyncio.client import connect

URL = "ws://127.0.0.1:8000/v1/audio/transcriptions/stream"
FRAME_BYTES = 640  # 0.02 seconds × 16,000 samples/s × 2 bytes/sample


async def send_audio(socket):
    with open("input.raw", "rb") as audio:
        while frame := audio.read(FRAME_BYTES):
            await socket.send(frame)
            await asyncio.sleep(0.02)
    await socket.send(json.dumps({"type": "end"}))


async def receive_events(socket):
    async for message in socket:
        print(json.loads(message))


async def main():
    async with connect(URL) as socket:
        await socket.send(json.dumps({
            "type": "start", "model": "nemotron-3.5-asr-0.6b",
            "encoding": "pcm_s16le", "sample_rate": 16000, "channels": 1,
        }))
        print(json.loads(await socket.recv()))  # ready
        await asyncio.gather(send_audio(socket), receive_events(socket))


asyncio.run(main())
```

For an authenticated server, pass `additional_headers={"Authorization":
"Bearer <token>"}` to `connect`. For microphone capture, feed the callback's
16 kHz mono PCM16 output into the same bounded sender; do not block the event
loop while capturing audio.

### Lifecycle

```text
client                                  talkies
  │── JSON start ─────────────────────────▶│
  │◀─ JSON ready ──────────────────────────│
  │── binary PCM frame(s) ────────────────▶│
  │◀─ partial / endpoint event(s) ─────────│
  │── {"type":"end"} ───────────────────▶│
  │◀─ final → stats → close(1000) ─────────│
```

`{"type":"end"}` flushes the decoder, then the server emits `final` and
`stats` with `canceled: false`. `{"type":"cancel"}` discards decoder state,
emits `stats` with `canceled: true`, and closes normally. Disconnect, timeout,
and protocol errors release the session; a disconnected client may not receive
the terminal event.

Each stream consumes one slot from the model's shared `max_concurrency` limit
and from the independent server-wide `TALKIES_STREAM_MAX_CONNECTIONS` limit.
The same per-model pool also counts HTTP ASR, MCP ASR, and TTS requests. A full
model rejects a new stream with `connection_limit`; it does not queue it.
An active stream can share the server with work on a different model when
both slugs are in `TALKIES_PARALLEL_MODELS`.

### Events

`ready` echoes the selected model and fixed PCM format. `partial`, `endpoint`,
and `final` share this structure:

```json
{
  "type": "partial",
  "revision": 3,
  "text": "current transcript hypothesis",
  "words": [{"word": "current", "start": 0.1, "end": 0.4}],
  "audio_seconds": 1.28,
  "is_final": false
}
```

- `partial` is revisable; replace the previous hypothesis instead of appending.
- `endpoint` marks a native decoder utterance boundary without closing.
- `final` is the result of `end` and sets `is_final: true`.
- `revision` increases within one connection only.
- `audio_seconds` measures accepted samples, not elapsed wall time.
- `words` is always present but can be empty.

The terminal accounting event is
`{"type":"stats","audio_seconds":8.4,"frames":420,"canceled":false}`.

### Errors and close codes

On an accepted connection, the server sends an error object before closing when
possible: `{"type":"error","code":"...","detail":"..."}`.

| Code | Meaning |
|---|---|
| 1000 | Normal `end` or `cancel` |
| 4400 | Invalid control JSON, start object, frame, or duration limit |
| 4401 | Missing or invalid bearer token during upgrade |
| 4404 | Unknown model slug |
| 4408 | Idle timeout |
| 4409 | Model cannot stream or another model is pinned |
| 4429 | Global WebSocket or selected-model concurrency limit reached |
| 4500 | Backend or internal failure |

The `code` values are `invalid_json`, `invalid_message`, `invalid_event`,
`invalid_field`, `invalid_model`, `invalid_language`, `missing_field`,
`unknown_field`, `duplicate_field`, `message_too_large`,
`unsupported_encoding`, `unsupported_sample_rate`, `unsupported_channels`,
`invalid_audio`, `empty_audio`, `frame_too_large`, `unaligned_audio`,
`duration_limit` (all 4400), `unknown_model` (4404), `idle_timeout` (4408),
`streaming_not_supported` and `model_busy` (4409), `connection_limit` (4429),
and `server_error` (4500). A rejected bearer token closes the upgrade with
4401 and no error object.

### Backend behaviour and pinning

| Executor | Mode | Behaviour |
|---|---|---|
| `parakeet_cpp` | native | Isolated parakeet.cpp session; runtime endpoints produce `endpoint` events |
| `sherpa` | native | Sherpa-ONNX online recognizer with endpoint detection enabled by default |
| `tinyasr` | native | TinyASR session; each finished sentence produces an `endpoint` event, and `auto` waits for about 3 s of audio to pick the language |
| `vosk` | native | Vosk `KaldiRecognizer`; waveform acceptance creates endpoints |
| `whisper` | rolling | Re-decodes a bounded PCM window and emits changed partial revisions |

`parakeet`, `canary_multitask`, `canary_salm`, `sherpa_offline_ctc`, and
`wav2vec2_phoneme` do not implement this protocol and return
`streaming_not_supported`. That error also applies to registry entries with
`streaming: false`, such as `nemotron-labs-unified-asr-0.6b`. Whisper has no
native endpoint event. Its rolling buffer trades more context against extra
repeated decoding.

All active connections in one server must use the same model. Clients may share
that model up to the connection limit, but another model cannot start or load
until the last stream releases it. During that time, model-unload endpoints
and conflicting ASR/TTS requests return HTTP 409. Limits are listed in
[Configuration](configuration.md#live-asr-and-qwen3-streaming).

### Sherpa-ONNX and Vosk

Both images bundle four selectable English Sherpa Zipformer variants and Vosk
small English. Sherpa runs on CPU in the CPU image and uses its native CUDA
provider in the CUDA image when the container is started with `--gpus all`.
Vosk always decodes on CPU. The built-in slugs, their context/quantization
choices, and constrained downloads are listed in [Models](models.md#sherpa-onnx-and-vosk-choices).

These native engines also implement `POST /v1/audio/transcriptions`: Talkies
normalizes the uploaded or staged audio to 16 kHz mono PCM WAV, feeds it through
an isolated native stream to completion, and returns the normal OpenAI-shaped
response. The WebSocket route remains the choice for incremental partial and
endpoint events. Vosk supplies word times for verbose responses; Sherpa returns
word times when its selected model/runtime provides them.

Custom registries can add other Sherpa-ONNX or Vosk models as described in
[Models](models.md#use-a-custom-registry). A Sherpa transducer entry needs a
non-empty `sherpa_config` and may use these recognizer factories:
`from_transducer`, `from_paraformer`, `from_wenet_ctc`, or
`from_zipformer2_ctc`.

```json
{
  "models": {
    "my-sherpa-stream": {
      "repo": "<org>/<online-model>",
      "revision": "<immutable-hf-commit>",
      "executor": "sherpa",
      "recognizer_factory": "from_transducer",
      "sherpa_config": {
        "tokens": "tokens.txt",
        "encoder": "encoder.onnx",
        "decoder": "decoder.onnx",
        "joiner": "joiner.onnx"
      }
    },
    "my-vosk-stream": {
      "repo": "<org>/<vosk-model>",
      "revision": "<immutable-hf-commit>",
      "executor": "vosk"
    }
  }
}
```

Relative Sherpa paths for `tokens`, `encoder`, `decoder`, `joiner`, `model`,
`lm_model`, and `hotwords_file` resolve under the downloaded snapshot. Talkies
chooses the Sherpa provider from `TALKIES_DEVICE`. The root of a Vosk snapshot
must be a directory the Vosk `Model` constructor can open; Vosk itself decodes
on CPU. Pin the model `revision` and check the selected model's own license.

## Qwen3 PCM over HTTP

`POST /v1/audio/speech` streams only when the selected backend is Qwen3 and
`response_format` is `pcm`. It returns chunks of raw signed 16-bit little-endian
mono PCM with `Content-Type: application/octet-stream` and
`X-Sample-Rate: 24000`. No WAV header or chunk framing is included.

```bash
curl -s -N http://127.0.0.1:8000/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-tts-0.6b","input":"Hello.","voice":"alloy","response_format":"pcm"}' \
  --output speech.raw

ffmpeg -f s16le -ar 24000 -ac 1 -i speech.raw speech.wav
```

Kokoro and all non-PCM output formats use the regular buffered synthesis path.
`TALKIES_QWEN3_STREAM_CHUNK_SIZE` controls codec steps per yielded Qwen3 chunk;
the default is `8`. A Qwen3 backend serializes its own synthesis work while a
stream is active.

The protocol parser is in
[`src/talkies/asr_streaming.py`](https://github.com/psyb0t/docker-talkies/blob/main/src/talkies/asr_streaming.py); WebSocket
wiring is in [`src/talkies/server.py`](https://github.com/psyb0t/docker-talkies/blob/main/src/talkies/server.py).

## Live ASR through a replica

The master reads the normal `start` message and reserves a stream slot before
relaying PCM frames. Wait for the worker's `ready` event as with a local
stream. Transcript events and control messages keep their existing formats.
A connection stays on its chosen worker until it ends, and disconnecting
releases capacity there. Reconnecting opens a new decoder session.

With the memory scheduler enabled, an ASR stream rejected because its RAM or
VRAM allocation cannot fit reports `insufficient_memory` and closes with
4429. If required memory telemetry is unavailable, the stream reports
`memory_telemetry_unavailable` and closes with 4500.

An auto-VRAM cold load that cannot reserve enough CUDA memory may also
report `auto_vram_out_of_memory` and close with 4429 before any output.
