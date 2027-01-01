---
title: "Configuration"
description: "Every TALKIES_* environment variable with its default and valid range: auth, device, models, limits, VAD, streaming and logging."
nav_order: 6
---

# Configuration

Talkies reads environment variables at server import. Invalid values fail
startup. Durations accept seconds (`600`) or forms such as `90s`, `45m`, and
`3h30m`; comma-separated variables trim whitespace and ignore empty items.

For Docker Compose, put runtime settings in `talkies.env`. Set the shared
bearer token in the Compose `.env` file. See [Run on a tailnet](operations.md#run-on-a-tailnet)
for sidecar configuration and persisted state.

## Authentication, device, and data

| Variable | Default | Meaning |
|---|---|---|
| `TALKIES_AUTH_TOKEN` | empty | Shared bearer token for every route except `/healthz` |
| `TALKIES_DEVICE` | `cpu` (CPU image), `cuda` (CUDA image) | `auto`, `cpu`, `cuda`, or `cuda:N`; `auto` picks CUDA when Torch sees a GPU |
| `TALKIES_MODELS_FILE` | `/app/models.json` | Registry JSON path |
| `TALKIES_ENABLED_MODELS` | Default ASR models plus one TTS model | Comma-separated full allowlist. CPU TTS defaults to `kokoro-82m` and CUDA TTS to `qwen3-tts-1.7b`. Unknown slugs fail startup. |
| `TALKIES_MODEL_DOWNLOAD` | `startup` | Fetch missing enabled weights at `startup` or fetch a model's missing files on first use with `on-demand`. Both use installed files first. |
| `TALKIES_PRELOAD` | empty | Slugs to load into memory before serving requests. With `on-demand`, preloading triggers the first download for those slugs. Unknown slugs are logged and skipped. |
| `TALKIES_DATA_DIR` | `/data` | Parent of `models/`, `files/`, and `custom-voices/` |

Set `TALKIES_ENABLED_MODELS=piper-en-us-ljspeech,kokoro-82m` to serve two
TTS models and skip ASR. Include any ASR slugs you still want in the same list.
If a custom registry omits `default_tts`, all of its entries without
`opt_in: true` keep their previous default behavior.

The image sets `HF_HUB_OFFLINE=1` for the server. The entrypoint temporarily
unsets it while fetching selected snapshots, then starts the application. The
CUDA image also sets `HF_HOME=/data/hf`, where registry `dependencies` are
cached.

For expressive voice cloning, add `index-tts-2.5`, `zonos3-mini`, or
`voxcpm2` to the CUDA model allowlist alongside any other models you need.
See [TTS models](models.md#bundled-tts-models) for their input options.

## Lifecycle and file limits

| Variable | Default | Meaning |
|---|---:|---|
| `TALKIES_MODEL_TTL` | `600` seconds | Idle backend eviction; `0` disables it |
| `TALKIES_SWEEPER_INTERVAL` | `60` seconds | Idle-sweeper frequency |
| `TALKIES_LOAD_TIMEOUT` | `300` seconds | Parsed and validated, but the current server does not apply it |
| `TALKIES_MODEL_MAX_CONCURRENCY` | `1` | Fallback active inference requests per model, 1 to 1024 |
| `TALKIES_MODEL_CONCURRENCY` | empty | Per-model overrides such as `model-a=2,model-b=1` |
| `TALKIES_PARALLEL_MODELS` | empty | Comma-separated enabled model slugs that may run and stay loaded together |
| `TALKIES_MAX_UPLOAD_BYTES` | `104857600` | Cap for multipart transcription uploads, `PUT /v1/files`, and MCP `put_file` and `get_file` |
| `TALKIES_MAX_DOWNLOAD_BYTES` | `1073741824` | Remote `file_path` download cap |
| `TALKIES_BLOCK_PRIVATE_DOWNLOADS` | `false` | Block private, loopback, link-local, multicast, and metadata URL targets |
| `TALKIES_CHATTERBOX_WATERMARK` | `true` | Embed Resemble's PerTh neural watermark in `chatterbox-turbo` output. Set false to emit unmarked audio |

For example, set `TALKIES_PARALLEL_MODELS=nemotron-3.5-asr-0.6b,zipa-ipa`
to run speech and phoneme recognition together. Include both slugs in
`TALKIES_ENABLED_MODELS` if you set that allowlist. Unknown, disabled, or
repeated slugs fail startup. Each model keeps its own concurrency limit and
idle timeout. Plan RAM or VRAM for all listed models you will use together.
An empty setting keeps inference exclusive to one model at a time.

## Memory scheduler

Set `TALKIES_SCHEDULER_FILE` to an absolute file path inside the container.
For example, save `scheduler.json` in the mounted data directory and set
`TALKIES_SCHEDULER_FILE=/data/scheduler.json` in `talkies.env`. The file names
every enabled model instance and replaces `TALKIES_ENABLED_MODELS`,
`TALKIES_MODEL_CONCURRENCY`, `TALKIES_MODEL_MAX_CONCURRENCY`, and
`TALKIES_PARALLEL_MODELS` for that server. Leave it unset to use those settings.

```json
{
  "ram_budget_mib": 8192,
  "ram_headroom_mib": 1024,
  "vram_budget_mib": 8192,
  "vram_headroom_mib": 1024,
  "instances": {
    "whisper-background": {
      "model": "whisper-large-v3-turbo",
      "device": "cpu",
      "ram": {"resident_mib": 2048, "peak_mib": 3072}
    },
    "whisper-fast": {
      "model": "whisper-large-v3-turbo",
      "device": "cuda",
      "ram": {"resident_mib": 1024, "peak_mib": 2048},
      "vram": {"resident_mib": 2048, "peak_mib": 4096}
    }
  }
}
```

The numbers illustrate the file format. Measure your worker's memory after
warmup and at peak during cold load and representative inference before
setting a production profile. Run those measurements in isolation and
include the largest inputs you plan to serve. Identical registry slugs
share a weight directory. Each named instance owns a separate worker.

| Field | Meaning |
| --- | --- |
| `ram_budget_mib` | Required total RAM budget for model workers, including CUDA workers |
| `vram_budget_mib` | Required when any configured instance uses CUDA |
| `ram_headroom_mib`, `vram_headroom_mib` | Leave this much measured memory available, default zero |
| `gpu_uuid` | NVIDIA GPU UUID. Required when more than one GPU is visible. Run a Talkies instance per GPU to pool several GPUs. |
| `instances` | Map of API model IDs to entries with `model`, `device`, `ram`, and `vram` for CUDA only |
| `concurrency` | Active slots for this instance, default one. Chatterbox and Qwen3 TTS require one slot in scheduler mode. |
| `resident_mib` | Estimated memory after warmup while the worker is idle |
| `peak_mib` | Estimated maximum during cold load or one request. Extra concurrent slots reserve the peak minus resident amount per slot. |

A CUDA server can serve CPU and CUDA instances together. The scheduler uses
Linux available RAM, the cgroup v2 memory limit when available, and free
VRAM from NVIDIA for admission. These are scheduling budgets. Docker's
memory limit provides a separate hard RAM ceiling. Other GPU processes can
allocate between samples.

### Unprofiled CUDA loads

Set `"auto_vram": true` on a CUDA instance and omit its `vram` profile.
Keep its `ram` profile. The scheduler requires a finite cgroup v2 memory
limit, positive `ram_headroom_mib`, and room under that limit for the RAM
budget plus headroom. It also requires a GPU budget. In auto mode the VRAM
budget is checked against total device use, including other processes.

An auto instance takes one slot and runs exclusively with respect to other
CUDA work in that Talkies instance. CPU work can still overlap. Talkies
checks free VRAM before loading and again once the worker has loaded.
After a CUDA allocation failure it stops the failed worker, checks free
memory, and can retry once after evicting an idle CUDA worker. The master
can use a warm replica before evicting locally. It returns 429 when it
cannot load safely. Active workers are never evicted.

A VRAM snapshot cannot reserve memory against other processes. Auto mode
handles identifiable CUDA failures during model load. It does not replay
inference or streams. Executors whose load failures cannot reliably be
classified at that boundary, including IndexTTS, Zonos3 and parakeet.cpp,
require a measured profile. Use measured profiles for overlapping CUDA
workloads.

## Replicas

| Variable | Default | Meaning |
|---|---|---|
| `TALKIES_INSTANCE_ID` | `local` | Stable, unique instance ID. Required explicitly when clustering is enabled. |
| `TALKIES_REPLICAS` | empty | Ordered JSON object mapping replica IDs to HTTP(S) origins. Set on the master only. |
| `TALKIES_CLUSTER_TOKEN` | empty | Private token shared by the master and replicas, distinct from `TALKIES_AUTH_TOKEN`. Both tokens must match across peers. |
| `TALKIES_RESERVATION_TTL` | `30s` | Time to claim a reserved model slot, from 1 to 300 seconds. |
| `TALKIES_REPLICA_SHARED_DATA` | `false` | Set true on every peer when they share the same data directory. Uploaded audio can then pass by path. |

A peer keeps its own model selection, parallel model list and limits. Follow
[replica setup](operations.md#run-with-replicas) for network and storage
requirements.

## File-transcription VAD

| Variable | Default | Meaning |
|---|---:|---|
| `TALKIES_VAD_CHUNK_THRESHOLD` | `30.0` seconds | Audio above this duration enters VAD segmentation |
| `TALKIES_VAD_MAX_SPEECH` | `28.0` seconds | Maximum detected speech region length |
| `TALKIES_VAD_MIN_SILENCE_MS` | `500` | Silence needed to split a region |
| `TALKIES_VAD_SPEECH_PAD_MS` | `200` | Padding added around detected speech |
| `TALKIES_VAD_THRESHOLD` | `0.5` | Speech-probability threshold |

Audio above the threshold enters VAD segmentation before backend
transcription. These five values are parsed as plain numbers and not range
checked.

## Live ASR and Qwen3 streaming

| Variable | Default | Valid values | Meaning |
|---|---:|---|---|
| `TALKIES_STREAM_MAX_CONNECTIONS` | `4` | 1 to 1024 | Active WebSockets across the server |
| `TALKIES_STREAM_MAX_FRAME_BYTES` | `65536` | 2 to 16777216 | Largest accepted binary PCM frame |
| `TALKIES_STREAM_MAX_BUFFER_SECONDS` | `5.0` | 0.1 to 300 | Rolling Whisper buffer size |
| `TALKIES_STREAM_IDLE_TIMEOUT` | `30s` | 1s to 1h | Longest wait between client messages |
| `TALKIES_STREAM_MAX_DURATION` | `4h` | 1s to 24h | Accepted PCM duration per connection |
| `TALKIES_QWEN3_STREAM_CHUNK_SIZE` | `8` | integer | Codec steps per Qwen3 PCM chunk |

Startup rejects a rolling-Whisper buffer that cannot hold one maximum PCM
frame. Full protocol details are in [Streaming](streaming.md).

`max_concurrency` may also be set on any model registry entry. Precedence is
`TALKIES_MODEL_CONCURRENCY`, registry entry, then
`TALKIES_MODEL_MAX_CONCURRENCY`. The limit counts WebSocket ASR, HTTP ASR, MCP
ASR, buffered TTS, and streaming TTS together. Excess requests fail immediately
with HTTP 429 or a WebSocket `connection_limit` error; Talkies does not build an
unbounded inference queue. Invalid, duplicate, unknown, or disabled model slugs
in the override fail startup.

## Logging

`TALKIES_LOG_DIR` sets the base directory for persistent server logs.
It defaults to `$TALKIES_DATA_DIR/logs`. Talkies adds the instance ID as a
subdirectory and appends JSON lines to `talkies-YYYY-MM-DD.jsonl` using
UTC dates. It keeps seven UTC calendar days, including today. It removes
older daily logs at startup and at the day boundary. Mount the base
directory to keep logs across container recreation. Stdout logging is
also available.


`TALKIES_LOG_LEVEL` defaults to `info`; `LOG_LEVEL` is a fallback. User-facing
levels are `debug`, `info`, `warn`, `error`, and `fatal`; `warning` and
`critical` are also accepted. Logs are structured JSON on stdout. `debug`
includes full ASR transcripts and TTS text/instructions, so do not use it where
that content is sensitive.

Configuration parsing and validation are implemented in
[`src/talkies/config.py`](https://github.com/psyb0t/docker-talkies/blob/main/src/talkies/config.py).
