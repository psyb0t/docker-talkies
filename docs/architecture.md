---
title: "Architecture"
description: "How Talkies is built: one FastAPI process, registry-driven lazy backends, entrypoint model prefetch, admission control and data paths."
nav_order: 9
---

# Architecture

Talkies is one FastAPI application. A model registry selects lazy backend
objects; a Docker entrypoint obtains their snapshots before the app starts.
The public server is implemented in [`src/talkies/server.py`](https://github.com/psyb0t/docker-talkies/blob/main/src/talkies/server.py).

## Startup and model storage

```text
models.json / models-cpu.json
        │
        ├─ TALKIES_ENABLED_MODELS allowlist
        ▼
entrypoint.sh ── snapshot download ──► /data/models/<slug>/
        │
        ▼
FastAPI lifespan ── optional TALKIES_PRELOAD ──► backend instances
```

The CPU [`Dockerfile`](https://github.com/psyb0t/docker-talkies/blob/main/Dockerfile) installs
[`models-cpu.json`](https://github.com/psyb0t/docker-talkies/blob/main/models-cpu.json) at `/app/models.json`; the CUDA
[`Dockerfile.cuda`](https://github.com/psyb0t/docker-talkies/blob/main/Dockerfile.cuda) installs
[`models.json`](https://github.com/psyb0t/docker-talkies/blob/main/models.json). Before launching Python,
[`entrypoint.sh`](https://github.com/psyb0t/docker-talkies/blob/main/entrypoint.sh) creates the `models`, `files`, and
`custom-voices` directories and downloads only the enabled registry snapshots.
A non-empty target model directory is considered cached, so an interrupted
download is not resumed; delete the directory to fetch it again. Dependency
repositories named in a registry entry's `dependencies` go to the standard
Hugging Face cache instead (`HF_HOME=/data/hf` in the CUDA image). The server
runs with Hugging Face offline mode enabled after that prefetch.

## Request flow

```text
client
  │
  ├─ POST /v1/audio/transcriptions
  │      │ multipart file or staged/remote file_path
  │      ▼
  │   normalize audio → optional VAD segments → selected ASR backend → response renderer
  │
  ├─ POST /v1/audio/speech
  │      │ JSON model/input/voice
  │      ▼
  │   validate config.extra → selected TTS backend → PCM → encoder or stream
  │
  └─ WS /v1/audio/transcriptions/stream
         │ JSON start + binary PCM frames
         ▼
      streaming session → transcript events
```

The same server function owns HTTP transcription and MCP transcription so they
share model selection, input resolution, VAD handling, and response rendering.
MCP injects those shared operations from `server.py` into
[`src/talkies/mcp_server.py`](https://github.com/psyb0t/docker-talkies/blob/main/src/talkies/mcp_server.py).

## Backends and resource control

[`src/talkies/models/__init__.py`](https://github.com/psyb0t/docker-talkies/blob/main/src/talkies/models/__init__.py) maps
each registry executor to its backend.
An ASR backend has `transcribe`; a TTS backend has `synthesize` and `voices`;
a live-ASR backend also has `start_stream`.

Backends load on their first request. Models listed in
`TALKIES_PARALLEL_MODELS` can stay loaded together. Before admitting work,
Talkies evicts idle workers that cannot run with the requested model. The idle
sweeper unloads unused backends after `TALKIES_MODEL_TTL` unless it is zero.
Evicted models load again on demand.

One admission controller counts active inference by model across HTTP ASR, MCP
ASR, live WebSocket ASR, buffered TTS, and streaming TTS. It refuses incompatible
requests with HTTP 409 while a conflicting model is active and rejects work
above `max_concurrency` with HTTP 429. Reservations release in every normal,
cancellation, disconnect, iterator-close, and error path. The independent global
WebSocket cap applies to live ASR as well.

## Data boundaries

`/data/files` holds staged uploads, and `/data/files/downloads/` caches
remote `file_path` URLs. `/data/custom-voices` holds voice samples for the
Qwen3 base models and Chatterbox Turbo. Both are visible to every caller that
can reach a single Talkies instance; they are operational data, not an
access-controlled user filesystem. Authentication is a server-wide bearer
token.

The source modules behind these boundaries are
[`src/talkies/files.py`](https://github.com/psyb0t/docker-talkies/blob/main/src/talkies/files.py),
[`src/talkies/downloads.py`](https://github.com/psyb0t/docker-talkies/blob/main/src/talkies/downloads.py), and
[`src/talkies/auth.py`](https://github.com/psyb0t/docker-talkies/blob/main/src/talkies/auth.py). Deployment considerations are
in [Operations and security](operations.md).

## Replica admission

The master checks its own scheduler before selecting a replica. A replica's
scheduler counts pending reservations and active inference under the same
lock. Claiming a reservation consumes it and activates inference under that
lock. Expired and canceled reservations cannot activate work.

## Memory-aware placement

A configured instance maps a client-visible model ID to a registry slug,
a device, a memory profile and one worker. Multiple instances can share
one snapshot while owning separate worker state. Explicit CPU workers
hide CUDA from their model runtimes.

The admission lock protects worker slots, memory commitments, replica
reservations and eviction. Only idle workers can be evicted. A supervisor
can use the idle token from `/api/ps` to reject a stale unload decision.
The supervisor owns cross-service policy. Talkies applies the same local
admission checks to client traffic and reserved peer requests.
