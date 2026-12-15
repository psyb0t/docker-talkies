---
title: "Operations and security"
description: "Run Talkies safely: loopback or authenticated exposure, shared file staging, URL download guard, model memory, eviction and logs."
nav_order: 7
---

# Operations and security

## Network exposure

Talkies binds to `0.0.0.0:8000` inside the container. Prefer a local mapping:

```bash
-p 127.0.0.1:8000:8000
```

For a network-facing deployment, set `TALKIES_AUTH_TOKEN`, terminate TLS at a
reverse proxy or load balancer, and add request-size and rate limits there. The
built-in token is one shared credential, not per-user authorization. It covers
HTTP, WebSocket, and the mounted MCP service; `/healthz` is deliberately open
for health probes.

## Remote files and staged data

`file_path` accepts a staged relative path or an `http(s)` URL. URL downloads
are cached under the files area. File staging is server-wide: there is no caller
ownership model, automatic expiry, or retention policy.

- Mount a dedicated `TALKIES_DATA_DIR` volume with appropriate host access.
- Do not give mutually untrusted clients the same Talkies instance.
- Set `TALKIES_BLOCK_PRIVATE_DOWNLOADS=true` for untrusted URL submitters.
- Delete workflow data with `DELETE /v1/files/{path}` when it is no longer needed.

The file API normalizes leading slashes and rejects traversal, backslashes,
null bytes, and paths whose resolved target escapes the staging root, but that
is not tenant isolation.

## Model lifecycle

Models load lazily. `GET /api/ps` lists loaded models, idle time, active
requests, and configured concurrency;
`DELETE /api/ps/{model}` stops one model worker. `POST /v1/unload` stops all resident workers and returns their IDs in `unloaded`. Active inference or streaming returns 409. Workers start again on demand.
`TALKIES_MODEL_TTL=0` disables automatic idle eviction. `TALKIES_PRELOAD`
attempts configured models during startup; preload failures are logged.

Eviction and manual unload stop each affected worker, releasing the model's
RAM, VRAM, and CUDA context. Talkies starts a fresh worker on the next request
for that model. Downloaded weights stay on disk.

Allow 16 GiB of container RAM when running VoxCPM2 on CUDA. Weight loading
can exceed 10 GiB of host RAM even when inference fits on the GPU.

Any active inference request pins its model. An incompatible request or an
attempt to unload the pinned model returns HTTP 409. The pin releases on
completion, stream exhaustion, end, cancel, disconnect, timeout, or error.
Per-model limits reject excess work with HTTP 429 instead of queueing it.

List compatible models in `TALKIES_PARALLEL_MODELS` to run them together in
one instance. Each uses its own worker, so size RAM or VRAM for the combined
load, and account for CPU contention when setting per-model limits. Once the
listed models are idle, an unlisted request can evict them and run alone.

## Logs and runtime

`TALKIES_DATA_DIR` contains model snapshots, uploads, URL cache entries, and
custom voices. Treat its mounted volume as application data. Structured logs
go to stdout; debug logging includes speech content. Both images run as the
non-root `talkies` user and expose a health check against `/healthz`. The CUDA
image needs an NVIDIA-compatible host runtime and an explicit GPU assignment.
