"""FastAPI app — OpenAI-compatible speech endpoints + resource-mgmt API.

Endpoints (mirror the speaches surface where possible so the LiteLLM resource
manager can drive both with the same client code):

  GET    /healthz                          unauthenticated liveness
  GET    /v1/models                        list configured model_ids (with modality)
  GET    /v1/audio/voices                  list TTS voices by model
  GET    /api/ps                           list currently loaded model_ids
  DELETE /api/ps/{model_id}                evict one model from VRAM/RAM
  POST   /v1/unload                        evict all loaded models
  POST   /v1/audio/transcriptions          OpenAI-compatible ASR
  POST   /v1/audio/speech                  OpenAI-compatible TTS

The DELETE /api/ps/{model_id} path accepts URL-encoded model_ids so the LiteLLM
resource manager's existing `model_id.replace("/", "%2F")` call works against
both speaches and this service.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import mimetypes
import os
import secrets
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from importlib.util import find_spec
from typing import Annotated, Any, Literal
from urllib.parse import unquote

from anyio import CancelScope
from fastapi import (
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field, ValidationError
from starlette.responses import StreamingResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__, config
from . import downloads as downloads_mod
from . import files as files_mod
from . import replicas, scheduler
from . import tts as tts_mod
from .asr_streaming import (
    EVENT_CANCEL,
    EVENT_END,
    EVENT_ENDPOINT,
    EVENT_FINAL,
    EVENT_PARTIAL,
    MAX_CONTROL_MESSAGE_BYTES,
    StreamConfig,
    StreamingProtocolError,
    StreamSessionState,
    TranscriptEvent,
    decode_json_message,
    pack_event,
    parse_control_message,
    parse_start_message,
)
from .audio import (
    AudioConversionError,
    NotStereoError,
    to_wav_16k_mono,
    to_wav_16k_split_lr,
)
from .auth import BearerAuthMiddleware
from .errors import CudaOutOfMemoryError, ModelAdmissionError
from .logging import configure as configure_logging
from .logging import maintain_daily_logs
from .mcp_server import build_mcp_server
from .model_weights import weights_cached
from .model_workers import WorkerBackend, isolate_models
from .models import is_asr_backend, is_streaming_asr_backend, is_tts_backend
from .models.base import TranscribeResult
from .models.reference_tts import EMOTION_VOICE, VOICE_CONTROLS
from .speech_config import SpeechConfig, options_for

_SERVICE_TAG = "Service"
_MODEL_TAG = "Models"
_SPEECH_TAG = "Speech"
_TRANSCRIPTION_TAG = "Transcription"
_FILE_TAG = "Files"
_BINARY_SCHEMA = {"type": "string", "format": "binary"}


_VERBOSE_FORMATS = {"verbose_json", "srt", "vtt"}


log = logging.getLogger("talkies.server")


def _resolve_device(req: str) -> str:
    if req != "auto":
        return req
    if find_spec("torch") is None:
        return "cpu"
    try:
        probe = subprocess.run(
            [
                sys.executable,
                "-c",
                "import torch; raise SystemExit(not torch.cuda.is_available())",
            ],
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        log.warning("CUDA probe failed, using CPU", exc_info=True)
        return "cpu"
    return "cuda" if probe.returncode == 0 else "cpu"


REGISTRY = config.load_registry()
DEVICE = _resolve_device(config.DEVICE)
if (
    config.SCHEDULER
    and any(
        item.device == scheduler.CUDA for item in config.SCHEDULER.instances.values()
    )
    and not DEVICE.startswith(scheduler.CUDA)
):
    raise ValueError("CUDA scheduler instances require a CUDA Talkies server")
BACKENDS = isolate_models(REGISTRY, DEVICE)

_STREAM_CLOSE_NORMAL = 1000
_STREAM_CLOSE_PROTOCOL_ERROR = 4400
_STREAM_CLOSE_IDLE_TIMEOUT = 4408
_STREAM_CLOSE_NOT_FOUND = 4404
_STREAM_CLOSE_CONFLICT = 4409
_STREAM_CLOSE_LIMIT = 4429
_STREAM_CLOSE_INTERNAL_ERROR = 4500
_STREAM_MAX_BUFFER_FRAMES = 256
_STREAM_MAX_PENDING_MESSAGES = 1


async def _ensure_weights(model: str) -> None:
    if config.MODEL_DOWNLOAD != "on-demand":
        return
    entry = REGISTRY[model]
    if await asyncio.to_thread(
        weights_cached, config.MODELS_DIR / entry.get("model_slug", model), entry
    ):
        return
    env = dict(os.environ)
    env.pop("HF_HUB_OFFLINE", None)
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "talkies.model_weights", "--", model, env=env
    )
    with CancelScope(shield=True):
        code = await process.wait()
    if code:
        raise HTTPException(
            status_code=503, detail="model weights could not be downloaded"
        )


_model_lock = asyncio.Lock()
_active_requests: dict[str, int] = {}
_active_streams: dict[str, int] = {}
_reservations: dict[str, replicas.Reservation] = {}
_idle_tokens: dict[str, str] = {}
_RESOURCE_CAPACITY = "insufficient_memory"
_RESOURCE_TELEMETRY = "memory_telemetry_unavailable"
_EVICTION_REQUIRED = "idle_eviction_required"
_AUTO_OOM = "auto_vram_out_of_memory"
_CUDA_DRAIN_SECONDS = 2.0
_CUDA_DRAIN_POLL_SECONDS = 0.1


def _active_stream_count(model_id: str | None = None) -> int:
    if model_id is None:
        return sum(_active_streams.values())
    return _active_streams.get(model_id, 0)


def _active_request_count(model_id: str | None = None) -> int:
    if model_id is None:
        return sum(_active_requests.values())
    return _active_requests.get(model_id, 0)


def _models_conflict(model_id: str, sibling_id: str) -> bool:
    if model_id == sibling_id:
        return False
    if settings := config.SCHEDULER:
        model = settings.instances[model_id]
        sibling = settings.instances[sibling_id]
        return model.device == sibling.device == scheduler.CUDA and (
            model.auto_vram or sibling.auto_vram
        )
    return (
        model_id not in config.PARALLEL_MODELS
        or sibling_id not in config.PARALLEL_MODELS
    )


def _purge_reservations() -> None:
    now = time.monotonic()
    for token, reservation in list(_reservations.items()):
        if reservation.expires_at <= now:
            del _reservations[token]


def _check_capacity(model_id: str, streaming: bool) -> None:
    _purge_reservations()
    pending_streams = sum(r.kind == "stream" for r in _reservations.values())
    if (
        streaming
        and _active_stream_count() + pending_streams >= config.STREAM_MAX_CONNECTIONS
    ):
        raise ModelAdmissionError(
            "connection_limit", "stream connection limit reached", 429
        )
    occupied = {mid for mid, count in _active_requests.items() if count > 0}
    occupied.update(r.model for r in _reservations.values())
    if any(_models_conflict(model_id, sibling) for sibling in occupied):
        raise ModelAdmissionError(
            "model_busy", "another model has active inference requests", 409
        )
    limit = int(REGISTRY[model_id]["max_concurrency"])
    pending = sum(r.model == model_id for r in _reservations.values())
    occupied_slots = _active_request_count(model_id) + pending
    if config.SCHEDULER and occupied_slots and not BACKENDS[model_id].loaded():
        raise ModelAdmissionError(
            "connection_limit" if streaming else "model_capacity",
            "model is still loading",
            429,
        )
    if occupied_slots >= limit:
        raise ModelAdmissionError(
            "connection_limit" if streaming else "model_capacity",
            f"model concurrency limit reached ({limit})",
            429,
        )


def _allocation(model_id: str) -> scheduler.Allocation:
    assert config.SCHEDULER is not None
    backend = BACKENDS[model_id]
    reserved = sum(slot.model == model_id for slot in _reservations.values())
    return scheduler.Allocation(
        model_id,
        config.SCHEDULER.instances[model_id],
        backend.loaded(),
        _active_request_count(model_id) + reserved,
        backend.last_used_secs_ago(),
    )


def _scheduler_gpu(gpus: list[replicas.GPUStatus]) -> replicas.GPUStatus | None:
    assert config.SCHEDULER is not None
    gpu_uuid = config.SCHEDULER.gpu_uuid
    if gpu_uuid:
        return next((gpu for gpu in gpus if gpu.uuid == gpu_uuid), None)
    return gpus[0] if len(gpus) == 1 else None


async def _admit_memory(model_id: str, *, evict: bool) -> None:
    settings = config.SCHEDULER
    if settings is None:
        return
    limits = scheduler.Memory(settings.ram_budget_mib, settings.vram_budget_mib or 0)
    placement = settings.instances[model_id]
    attempted: set[str] = set()
    while True:
        allocations = [_allocation(name) for name in BACKENDS]
        target = next(item for item in allocations if item.name == model_id)
        ram = scheduler.ram_available_mib()
        gpu = (
            _scheduler_gpu(await replicas.gpu_status(fresh=True))
            if placement.device == scheduler.CUDA
            else None
        )
        vram = gpu.memory_free_mib if gpu is not None else None
        if ram is None or (placement.device == scheduler.CUDA and vram is None):
            raise ModelAdmissionError(
                _RESOURCE_TELEMETRY, "required memory telemetry is unavailable", 503
            )
        vram_available = (vram or 0) - settings.vram_headroom_mib
        if placement.auto_vram and target.loaded:
            assert settings.vram_budget_mib is not None
            if gpu is None or gpu.memory_used_mib is None:
                raise ModelAdmissionError(
                    _RESOURCE_TELEMETRY, "required CUDA telemetry is unavailable", 503
                )
            vram_available = min(
                vram_available, settings.vram_budget_mib - gpu.memory_used_mib - 1
            )
        available = scheduler.Memory(ram - settings.ram_headroom_mib, vram_available)
        plan = scheduler.eviction_plan(target, allocations, limits, available)
        if plan == []:
            return
        if not plan or plan[0] in attempted:
            missing = scheduler.shortage(target, allocations, limits, available)
            limited = (
                "RAM and VRAM"
                if missing.ram and missing.vram
                else ("RAM" if missing.ram else "VRAM")
            )
            raise ModelAdmissionError(
                _RESOURCE_CAPACITY, f"insufficient {limited} for this model", 429
            )
        if not evict:
            raise ModelAdmissionError(
                _EVICTION_REQUIRED, "this request needs an idle model evicted", 429
            )
        victim = plan[0]
        attempted.add(victim)
        _scheduler_event(
            "scheduler_idle_eviction",
            victim,
            requested_model_id=model_id,
            reason=_RESOURCE_CAPACITY,
        )
        with CancelScope(shield=True):
            await BACKENDS[victim].unload()
        _idle_tokens.pop(victim, None)


async def _activate_model(model_id: str, streaming: bool) -> None:
    siblings = (
        []
        if config.SCHEDULER
        else [
            backend
            for sibling_id, backend in BACKENDS.items()
            if _models_conflict(model_id, sibling_id)
            and (backend.loaded() or isinstance(backend, WorkerBackend))
        ]
    )
    if siblings:
        # Keep the scheduler closed until every eviction finishes, even when
        # one sibling fails or the caller disconnects during eviction.
        eviction = asyncio.gather(
            *(backend.unload() for backend in siblings), return_exceptions=True
        )
        with CancelScope(shield=True):
            try:
                outcomes = await asyncio.shield(eviction)
            except asyncio.CancelledError:
                await eviction
                raise
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
    _idle_tokens[model_id] = secrets.token_urlsafe(18)
    _active_requests[model_id] = _active_request_count(model_id) + 1
    if streaming:
        _active_streams[model_id] = _active_stream_count(model_id) + 1


async def _reserve_model(
    model_id: str,
    *,
    streaming: bool = False,
    evict: bool = True,
) -> None:
    async with _model_lock:
        _check_capacity(model_id, streaming)
        await _admit_memory(model_id, evict=evict)
        await _activate_model(model_id, streaming)


async def _claim_model(model_id: str, kind: replicas.Kind, token: str) -> None:
    async with _model_lock:
        _purge_reservations()
        slot = _reservations.get(token)
        if slot is None or slot.model != model_id or slot.kind != kind:
            raise ModelAdmissionError(
                "model_busy", "invalid or expired model reservation", 409
            )
        del _reservations[token]
        await _admit_memory(model_id, evict=False)
        await _activate_model(model_id, kind == "stream")


def _scheduler_event(event: str, model_id: str, **fields: Any) -> None:
    log.info(
        event,
        extra={
            "event": event,
            "model_id": model_id,
            "instance_id": config.INSTANCE_ID,
            **fields,
        },
    )


async def _auto_gpu_sample() -> replicas.GPUStatus:
    settings = config.SCHEDULER
    assert settings is not None
    gpu = _scheduler_gpu(await replicas.gpu_status(fresh=True))
    if gpu is None or gpu.memory_free_mib is None or gpu.memory_used_mib is None:
        raise ModelAdmissionError(
            _RESOURCE_TELEMETRY, "required CUDA telemetry is unavailable", 503
        )
    return gpu


def _auto_vram_room(gpu: replicas.GPUStatus) -> bool:
    settings = config.SCHEDULER
    assert settings is not None and settings.vram_budget_mib is not None
    assert gpu.memory_free_mib is not None and gpu.memory_used_mib is not None
    # Without a model profile, conservatively apply the cap to total device use.
    return (
        gpu.memory_used_mib < settings.vram_budget_mib
        and gpu.memory_free_mib > settings.vram_headroom_mib
    )


async def _await_cuda_release(baseline: replicas.GPUStatus) -> None:
    deadline = time.monotonic() + _CUDA_DRAIN_SECONDS
    assert baseline.memory_free_mib is not None
    while True:
        sample = await _auto_gpu_sample()
        assert sample.memory_free_mib is not None
        if sample.memory_free_mib >= baseline.memory_free_mib:
            return
        if time.monotonic() >= deadline:
            return
        await asyncio.sleep(_CUDA_DRAIN_POLL_SECONDS)


async def _evict_for_cuda_retry(model_id: str) -> bool:
    async with _model_lock:
        _purge_reservations()
        candidates = [
            allocation
            for name in BACKENDS
            if name != model_id
            and (allocation := _allocation(name)).evictable
            and allocation.placement.device == scheduler.CUDA
        ]
        if not candidates:
            return False
        victim = max(candidates, key=lambda item: item.idle_seconds or 0)
        _scheduler_event(
            "scheduler_idle_eviction",
            victim.name,
            reason=_AUTO_OOM,
            requested_model_id=model_id,
        )
        await BACKENDS[victim.name].unload()
        _idle_tokens.pop(victim.name, None)
        return True


async def _prepare_managed_model(
    model_id: str,
    *,
    retry_oom: bool,
    previous_oom: bool = False,
) -> None:
    settings = config.SCHEDULER
    backend = BACKENDS[model_id]
    if settings is None or backend.loaded():
        return
    placement = settings.instances[model_id]
    await _ensure_weights(model_id)
    if previous_oom and not await _evict_for_cuda_retry(model_id):
        raise ModelAdmissionError(
            _AUTO_OOM, "CUDA memory is exhausted and no idle worker can be evicted", 429
        )
    attempt = 2 if previous_oom else 1
    while True:
        before = await _auto_gpu_sample() if placement.auto_vram else None
        _scheduler_event(
            "scheduler_model_load_started",
            model_id,
            device=placement.device,
            auto_vram=placement.auto_vram,
            attempt=attempt,
            vram_free_mib=before.memory_free_mib if before else None,
            ram_available_mib=scheduler.ram_available_mib(),
        )
        try:
            if before is not None and not _auto_vram_room(before):
                raise CudaOutOfMemoryError("GPU is already at its memory threshold")
            await backend.get_model()
            after = await _auto_gpu_sample() if placement.auto_vram else None
            if after is not None and not _auto_vram_room(after):
                raise CudaOutOfMemoryError(
                    "model load crossed the GPU memory threshold"
                )
        except CudaOutOfMemoryError as exc:
            _scheduler_event(
                "scheduler_cuda_capacity", model_id, attempt=attempt, reason=str(exc)
            )
            with CancelScope(shield=True):
                await backend.unload()
                if before is not None:
                    await _await_cuda_release(before)
            if (
                placement.auto_vram
                and retry_oom
                and attempt == 1
                and await _evict_for_cuda_retry(model_id)
            ):
                attempt += 1
                continue
            code = (
                _AUTO_OOM
                if placement.auto_vram and attempt == 1
                else _RESOURCE_CAPACITY
            )
            raise ModelAdmissionError(
                code, "insufficient CUDA memory to load this model", 429
            ) from exc
        except BaseException as exc:
            _scheduler_event(
                "scheduler_model_load_failed",
                model_id,
                attempt=attempt,
                error_type=type(exc).__name__,
            )
            with CancelScope(shield=True):
                await backend.unload()
            if isinstance(exc, FileNotFoundError):
                raise ModelAdmissionError(
                    "model_unavailable", "model files are unavailable", 503
                ) from exc
            raise
        _scheduler_event(
            "scheduler_model_load_finished",
            model_id,
            device=placement.device,
            attempt=attempt,
            vram_free_mib=after.memory_free_mib if after else None,
        )
        return


async def _ready_local(
    model_id: str,
    *,
    streaming: bool,
    evict: bool = True,
    previous_oom: bool = False,
) -> None:
    await _reserve_model(model_id, streaming=streaming, evict=evict)
    try:
        await _prepare_managed_model(
            model_id, retry_oom=evict, previous_oom=previous_oom
        )
    except BaseException:
        await _release_model(model_id, streaming=streaming)
        raise


async def _admit(
    model_id: str,
    kind: replicas.Kind,
    token: str | None,
) -> replicas.RemoteSlot | None:
    streaming = kind == "stream"
    if token is not None:
        await _claim_model(model_id, kind, token)
        try:
            await _prepare_managed_model(model_id, retry_oom=True)
        except BaseException:
            await _release_model(model_id, streaming=streaming)
            raise
        return None
    settings = config.SCHEDULER
    if settings is None or not config.REPLICAS:
        try:
            await _ready_local(model_id, streaming=streaming)
        except ModelAdmissionError as error:
            if settings is not None:
                _scheduler_event("scheduler_refused", model_id, reason=error.code)
            raise
        return None
    placement = settings.instances[model_id]
    try:
        await _ready_local(model_id, streaming=streaming, evict=False)
    except ModelAdmissionError as error:
        local_error = error
    else:
        return None
    slot = await replicas.reserve_remote(
        model_id,
        kind,
        warm_only=True,
        model_slug=placement.model,
        device=placement.device,
    )
    if slot is not None:
        _scheduler_event(
            "scheduler_routed",
            model_id,
            replica_id=slot.peer_id,
            warm=True,
            reason=local_error.code,
        )
        return slot
    if local_error.code in {_EVICTION_REQUIRED, _AUTO_OOM}:
        try:
            await _ready_local(
                model_id,
                streaming=streaming,
                previous_oom=local_error.code == _AUTO_OOM,
            )
        except ModelAdmissionError as error:
            local_error = error
        else:
            return None
    slot = await replicas.reserve_remote(
        model_id,
        kind,
        model_slug=placement.model,
        device=placement.device,
    )
    if slot is not None:
        _scheduler_event(
            "scheduler_routed",
            model_id,
            replica_id=slot.peer_id,
            warm=False,
            reason=local_error.code,
        )
        return slot
    _scheduler_event("scheduler_refused", model_id, reason=local_error.code)
    raise local_error


async def _release_model(model_id: str, *, streaming: bool = False) -> None:
    with CancelScope(shield=True):
        async with _model_lock:
            requests = _active_request_count(model_id)
            if requests > 1:
                _active_requests[model_id] = requests - 1
            else:
                _active_requests.pop(model_id, None)
            if not streaming:
                return
            streams = _active_stream_count(model_id)
            if streams > 1:
                _active_streams[model_id] = streams - 1
            else:
                _active_streams.pop(model_id, None)


def _check_cluster_token(token: str | None) -> None:
    if not config.CLUSTER_TOKEN:
        raise HTTPException(404, "replica routing is disabled")
    if token is None or not hmac.compare_digest(
        token.encode(), config.CLUSTER_TOKEN.encode()
    ):
        raise HTTPException(403, "invalid cluster token")


ClusterHeader = Annotated[
    str | None, Header(alias=replicas.CLUSTER_HEADER, include_in_schema=False)
]
ReservationHeader = Annotated[
    str | None, Header(alias=replicas.RESERVATION_HEADER, include_in_schema=False)
]
StagedInputHeader = Annotated[
    str | None, Header(alias=replicas.STAGED_INPUT_HEADER, include_in_schema=False)
]


class ReservationRequest(BaseModel):
    model: str = Field(min_length=1, max_length=256)
    kind: replicas.Kind
    warm_only: bool = False
    model_slug: str | None = None
    device: scheduler.Device | None = None


async def _idle_sweeper() -> None:
    """Unload backends idle longer than TALKIES_MODEL_TTL."""
    while True:
        try:
            await asyncio.sleep(config.SWEEPER_INTERVAL_SECONDS)
            ttl = config.MODEL_IDLE_TIMEOUT_SECONDS
            if ttl <= 0:
                continue
            for model_id, backend in BACKENDS.items():
                last = backend.last_used_secs_ago()
                if last is None:
                    continue
                if last < ttl:
                    continue
                try:
                    async with _model_lock:
                        _purge_reservations()
                        idle = backend.last_used_secs_ago()
                        if (
                            idle is None
                            or idle < ttl
                            or _active_request_count(model_id)
                            or any(r.model == model_id for r in _reservations.values())
                        ):
                            continue
                        await backend.unload()
                        _idle_tokens.pop(model_id, None)
                        _scheduler_event(
                            "model_unloaded",
                            model_id,
                            reason="idle_timeout",
                            idle_seconds=idle,
                        )
                except Exception:  # noqa: BLE001
                    log.exception("idle sweeper: unload %s failed", model_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("idle sweeper iteration failed")


_sweeper_task: asyncio.Task[None] | None = None


# Forward-declared so _lifespan can drive its session_manager.run() — the
# actual FastMCP instance is built (and assigned here) further down, after
# `load_audio_from_path` / `run_transcription_pipeline` exist, since both
# are injected as callables into the MCP tools.
MCP_SERVER: Any = None


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    files_mod.ensure_base(config.FILES_DIR)
    if config.SCHEDULER and any(
        item.device == scheduler.CUDA for item in config.SCHEDULER.instances.values()
    ):
        gpu = _scheduler_gpu(await replicas.gpu_status(fresh=True))
        if gpu is None or gpu.uuid is None or gpu.memory_free_mib is None:
            raise ValueError(
                "CUDA scheduler requires one visible GPU or a valid gpu_uuid"
            )
    if config.SCHEDULER and scheduler.ram_available_mib() is None:
        raise ValueError("the scheduler requires Linux RAM telemetry")
    if settings := config.SCHEDULER:
        if any(item.auto_vram for item in settings.instances.values()):
            hard_limit = scheduler.hard_ram_limit_mib()
            if (
                hard_limit is None
                or settings.ram_budget_mib + settings.ram_headroom_mib > hard_limit
            ):
                raise ValueError(
                    "auto_vram requires a finite cgroup v2 RAM limit that covers "
                    "ram_budget_mib plus ram_headroom_mib"
                )
    if config.REPLICA_SHARED_DATA:
        config.REPLICA_INPUTS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        if config.REPLICA_INPUTS_DIR.is_symlink():
            raise ValueError("replica inputs directory must not be a symlink")
    log.info(
        "talkies starting: device=%s models=%s ttl=%.0fs files_dir=%s auth=%s",
        DEVICE,
        list(BACKENDS.keys()),
        config.MODEL_IDLE_TIMEOUT_SECONDS,
        config.FILES_DIR,
        "on" if config.AUTH_TOKEN else "off",
    )

    for model_id in config.PRELOAD:
        if model_id not in BACKENDS:
            log.warning("preload: unknown model %s — skipping", model_id)
            continue
        log.info("preload: %s", model_id)
        try:
            if config.SCHEDULER is None:
                await _ensure_weights(model_id)
                await BACKENDS[model_id].get_model()
                continue
            await _ready_local(model_id, streaming=False)
            await _release_model(model_id)
        except Exception:  # noqa: BLE001
            log.exception("preload %s failed", model_id)

    global _sweeper_task
    _sweeper_task = asyncio.create_task(_idle_sweeper(), name="talkies-sweeper")
    log_retention = asyncio.create_task(
        maintain_daily_logs(), name="talkies-log-retention"
    )
    try:
        # MCP's streamable HTTP transport needs its session manager
        # running for the lifetime of the app.
        async with MCP_SERVER.session_manager.run():
            yield
    finally:
        log_retention.cancel()
        await asyncio.gather(log_retention, return_exceptions=True)
        if _sweeper_task is not None:
            _sweeper_task.cancel()
            try:
                await _sweeper_task
            except (asyncio.CancelledError, Exception):
                pass
        for backend in BACKENDS.values():
            if isinstance(backend, WorkerBackend):
                await backend.unload()


app = FastAPI(
    title="talkies",
    version=__version__,
    description=(
        "OpenAI-compatible speech wrapper — /v1/audio/transcriptions over "
        "Whisper / Parakeet / Canary ASR + /v1/audio/speech over Kokoro TTS. "
        "Lazy-loads models on first request, idle-unloads after TALKIES_MODEL_TTL."
    ),
    lifespan=_lifespan,
)


class _MCPSlashRewriteMiddleware:
    """Rewrite ``/v1/mcp`` to ``/v1/mcp/`` before routing.

    Starlette's ``Mount("/v1/mcp", ...)`` serves requests at ``/v1/mcp/*``
    but emits a 307 redirect for the bare ``/v1/mcp`` form. Compliant
    clients re-POST to the new location, but enough MCP clients / curl
    scripts trip on it that rewriting the path here is cheaper than the
    docs churn of "remember the trailing slash".
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http" and scope.get("path") == "/v1/mcp":
            scope = dict(scope)
            scope["path"] = "/v1/mcp/"
            scope["raw_path"] = b"/v1/mcp/"
        await self.app(scope, receive, send)


# Optional bearer auth covers EVERY route — including the mounted MCP
# sub-app. Pass-through when AUTH_TOKEN is empty (the historical default).
app.add_middleware(BearerAuthMiddleware, token=config.AUTH_TOKEN)
# Outermost: normalise `/v1/mcp` -> `/v1/mcp/` so the Mount redirect
# never fires. Has to wrap the auth middleware so the rewritten path is
# what auth + routing see.
app.add_middleware(_MCPSlashRewriteMiddleware)


@app.get(
    "/healthz",
    tags=[_SERVICE_TAG],
    summary="Check service health",
    description=(
        "Check that Talkies is responding and see its device and configured model "
        "IDs."
    ),
)
def healthz() -> dict[str, Any]:
    return {"ok": True, "device": DEVICE, "models": list(BACKENDS.keys())}


def _modality_of(model_id: str) -> str:
    backend = BACKENDS[model_id]
    if is_tts_backend(backend):
        return "tts"
    return "asr"


@app.get(
    "/v1/models",
    tags=[_MODEL_TAG],
    summary="List available models",
    description=(
        "Return model IDs, capabilities and concurrency limits. Select a "
        "transcription or speech model by its ID in the corresponding request."
    ),
)
def list_models() -> dict[str, Any]:
    return {
        "object": "list",
        "data": [
            {
                "id": mid,
                "object": "model",
                "owned_by": "talkies",
                "modality": _modality_of(mid),
                "max_concurrency": REGISTRY[mid]["max_concurrency"],
                "model_slug": REGISTRY[mid].get("model_slug", mid),
                "device": REGISTRY[mid].get("device") or _legacy_model_device(mid),
            }
            for mid in BACKENDS.keys()
        ],
    }


@app.get(
    "/v1/audio/voices",
    tags=[_SPEECH_TAG],
    summary="List speech voices",
)
def list_voices() -> dict[str, Any]:
    """List available TTS voices across all loaded TTS models.

    Returned shape: ``{"voices": [{"voice": str, "model": str,
    "default": bool, "origin": str?}]}``. Pass any ``voice`` value to
    ``POST /v1/audio/speech`` together with its ``model`` slug — voices
    are not interchangeable across models (each TTS engine owns its own
    catalog).

    ``origin`` is set to ``"builtin"`` (shipped in the image) or
    ``"custom"`` (mounted via ``/data/custom-voices/``) for backends that
    expose a ``voice_origins()`` method; omitted otherwise.
    """
    out: list[dict[str, Any]] = []
    for mid, backend in BACKENDS.items():
        if not is_tts_backend(backend):
            continue
        try:
            default = backend.default_voice()
            catalog = backend.voices()
        except RuntimeError as exc:
            log.warning("voice listing failed for %s: %s", mid, exc)
            continue
        origins: dict[str, str] = {}
        if hasattr(backend, "voice_origins"):
            try:
                origins = backend.voice_origins()
            except Exception:  # noqa: BLE001
                log.exception("voice_origins() failed for %s", mid)
        for v in catalog:
            entry: dict[str, Any] = {"voice": v, "model": mid, "default": v == default}
            if v in origins:
                entry["origin"] = origins[v]
            out.append(entry)
    return {"voices": out}


@app.get(
    "/api/ps",
    tags=[_MODEL_TAG],
    summary="List loaded models",
    description=(
        "Inspect the models currently in memory. The available-models list also "
        "includes models that can load on demand."
    ),
)
async def list_loaded() -> replicas.ProcessStatus:
    local = await _local_status()
    peers = await asyncio.gather(
        *(
            replicas.peer_status(replica_id, origin)
            for replica_id, origin in config.REPLICAS.items()
        )
    )
    instances = [local, *peers]
    return replicas.ProcessStatus(
        models=[model for instance in instances for model in instance.models],
        instances=instances,
    )


def _legacy_model_device(model_id: str) -> str:
    executor = REGISTRY[model_id].get("executor", "whisper")
    if executor in {"vosk", "tinyasr", "piper", "leokani", "sanotts", "outetts"}:
        return scheduler.CPU
    if executor == "parakeet_cpp":
        return "auto"
    return DEVICE


async def _local_status() -> replicas.InstanceStatus:
    settings = config.SCHEDULER
    gpus = await replicas.gpu_status() if DEVICE.startswith(scheduler.CUDA) else []
    selected = _scheduler_gpu(gpus) if settings else None
    ram = replicas.MemoryStatus(available_mib=scheduler.ram_available_mib())
    vram = replicas.MemoryStatus(
        available_mib=selected.memory_free_mib if selected else None,
    )
    if settings:
        ram.budget_mib = settings.ram_budget_mib
        ram.headroom_mib = settings.ram_headroom_mib
        vram.budget_mib = settings.vram_budget_mib
        vram.headroom_mib = settings.vram_headroom_mib
    async with _model_lock:
        _purge_reservations()
        models = []
        committed = scheduler.Memory(0, 0)
        for mid, backend in BACKENDS.items():
            selected_placement = settings.instances[mid] if settings else None
            loaded = backend.loaded()
            active = _active_request_count(mid)
            reserved = sum(r.model == mid for r in _reservations.values())
            if not (loaded or active or reserved):
                continue
            idle = backend.last_used_secs_ago()
            status: Literal["running", "loading", "reserved", "idle"]
            if active:
                status = "running" if loaded else "loading"
            elif reserved:
                status = "reserved"
            else:
                status = "idle"
            evictable = loaded and not (active or reserved)
            allocation = scheduler.committed(_allocation(mid)) if settings else None
            if allocation is not None:
                committed += allocation
            idle_token = None
            if evictable:
                if mid not in _idle_tokens:
                    _idle_tokens[mid] = secrets.token_urlsafe(18)
                idle_token = _idle_tokens[mid]
            device = (
                selected_placement.device
                if selected_placement
                else _legacy_model_device(mid)
            )
            ram_profile = selected_placement.ram if selected_placement else None
            vram_profile = selected_placement.vram if selected_placement else None
            models.append(
                replicas.ModelStatus(
                    id=mid,
                    model_slug=REGISTRY[mid].get("model_slug", mid),
                    repo=backend.repo,
                    replica_id=config.INSTANCE_ID,
                    device=device,
                    gpu_uuid=(
                        selected.uuid if selected and device == scheduler.CUDA else None
                    ),
                    status=status,
                    loaded=loaded,
                    idle_seconds=idle if evictable else None,
                    active_requests=active,
                    active_streams=_active_stream_count(mid),
                    pending_reservations=reserved,
                    max_concurrency=REGISTRY[mid]["max_concurrency"],
                    evictable=evictable,
                    idle_token=idle_token,
                    worker_rss_mib=(
                        scheduler.worker_rss_mib(backend.worker_pid)
                        if isinstance(backend, WorkerBackend)
                        else None
                    ),
                    ram_resident_estimate_mib=(
                        ram_profile.resident_mib if ram_profile else None
                    ),
                    vram_resident_estimate_mib=(
                        vram_profile.resident_mib if vram_profile else None
                    ),
                    ram_committed_mib=allocation.ram if allocation else None,
                    vram_committed_mib=(
                        allocation.vram if allocation and vram_profile else None
                    ),
                    auto_vram=bool(selected_placement and selected_placement.auto_vram),
                )
            )
        if settings:
            ram.committed_mib = committed.ram
            vram.committed_mib = committed.vram
    return replicas.InstanceStatus(
        replica_id=config.INSTANCE_ID,
        reachable=True,
        device=DEVICE,
        models=models,
        gpus=gpus,
        scheduler_gpu_uuid=selected.uuid if selected else None,
        ram=ram,
        vram=vram,
    )


@app.get(replicas.ROOT + "/status", include_in_schema=False)
async def replica_status(
    cluster_token: ClusterHeader = None,
) -> replicas.InstanceStatus:
    _check_cluster_token(cluster_token)
    return await _local_status()


@app.post(replicas.ROOT + "/reservations", status_code=201, include_in_schema=False)
async def reserve_replica(
    body: ReservationRequest, cluster_token: ClusterHeader = None
) -> dict[str, Any]:
    _check_cluster_token(cluster_token)
    backend = BACKENDS.get(body.model)
    streaming = body.kind == "stream"
    if backend is None or (
        body.kind == "speech"
        and not is_tts_backend(backend)
        or body.kind == "transcription"
        and not is_asr_backend(backend)
        or streaming
        and (
            not REGISTRY[body.model].get("streaming", True)
            or not is_streaming_asr_backend(backend)
        )
    ):
        raise HTTPException(404, "requested model or operation is not supported")
    entry = REGISTRY[body.model]
    if body.model_slug is not None and (
        entry.get("model_slug", body.model) != body.model_slug
        or entry.get("device") != body.device
    ):
        raise HTTPException(404, "replica placement does not match the request")
    async with _model_lock:
        if body.warm_only and not backend.loaded():
            raise HTTPException(409, "model is not resident on the replica")
        try:
            _check_capacity(body.model, streaming)
            await _admit_memory(body.model, evict=not body.warm_only)
        except ModelAdmissionError as exc:
            if config.SCHEDULER:
                _scheduler_event(
                    "scheduler_replica_refused", body.model, reason=exc.code
                )
            raise HTTPException(exc.status_code, exc.detail) from exc
        token = secrets.token_urlsafe(24)
        _reservations[token] = replicas.Reservation(
            body.model, body.kind, time.monotonic() + config.RESERVATION_TTL_SECONDS
        )
    if config.SCHEDULER:
        _scheduler_event("scheduler_replica_reserved", body.model, kind=body.kind)
    return {"replica_id": config.INSTANCE_ID, "reservation": token}


@app.delete(replicas.ROOT + "/reservations", status_code=204, include_in_schema=False)
async def cancel_replica(
    cluster_token: ClusterHeader = None, reservation: ReservationHeader = None
) -> Response:
    _check_cluster_token(cluster_token)
    async with _model_lock:
        _purge_reservations()
        if reservation is not None:
            _reservations.pop(reservation, None)
    return Response(status_code=204)


async def _send_stream_error(
    websocket: WebSocket,
    code: str,
    detail: str,
    close_code: int,
) -> None:
    await websocket.send_json(pack_event("error", code=code, detail=detail))
    await websocket.close(code=close_code, reason=detail)


async def _receive_stream_json(
    websocket: WebSocket,
    timeout_seconds: float,
) -> object:
    message = await asyncio.wait_for(
        websocket.receive(),
        timeout=timeout_seconds,
    )
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code", _STREAM_CLOSE_NORMAL))
    text = message.get("text")
    if text is None:
        raise StreamingProtocolError(
            "invalid_message",
            "expected a JSON text message",
        )
    return decode_json_message(text)


async def _start_streaming_backend(
    backend: Any,
    stream_config: StreamConfig,
) -> Any:
    executor = REGISTRY[stream_config.model].get("executor", "whisper")
    if executor == "parakeet_cpp":
        return await backend.start_stream(
            language=stream_config.language,
            max_frame_bytes=config.STREAM_MAX_FRAME_BYTES,
        )
    return await backend.start_stream(stream_config)


async def _send_backend_events(
    websocket: WebSocket,
    output: object,
    state: StreamSessionState,
    stream_config: StreamConfig,
    force_final: bool = False,
) -> None:
    outputs = output if isinstance(output, list) else [output]
    for item in outputs:
        if isinstance(item, TranscriptEvent):
            if item.event_type == EVENT_PARTIAL and not stream_config.interim_results:
                continue
            await websocket.send_json(item.to_dict())
            continue
        if not isinstance(item, dict):
            raise RuntimeError("streaming backend returned an invalid event")
        event_type = EVENT_FINAL if force_final else EVENT_PARTIAL
        if not force_final and item.get("eou") is True:
            event_type = EVENT_ENDPOINT
        if event_type == EVENT_PARTIAL and not stream_config.interim_results:
            continue
        words = item.get("words") if stream_config.word_timestamps else []
        if not isinstance(words, list):
            words = []
        text = str(item.get("text", "")).strip()
        if event_type == EVENT_PARTIAL and not text and not words:
            continue
        event = state.transcript_event(
            event_type,
            text,
            words=[word for word in words if isinstance(word, dict)],
        )
        await websocket.send_json(event.to_dict())


@app.websocket("/v1/audio/transcriptions/stream")
async def transcribe_stream(websocket: WebSocket) -> None:
    await websocket.accept()
    session: Any | None = None
    stream_config: StreamConfig | None = None
    reserved = False
    state = StreamSessionState(
        max_buffer_bytes=config.STREAM_MAX_BUFFER_BYTES,
        max_buffer_frames=_STREAM_MAX_BUFFER_FRAMES,
    )
    frame_count = 0
    try:
        start_message = await _receive_stream_json(
            websocket,
            config.STREAM_IDLE_TIMEOUT_SECONDS,
        )
        stream_config = parse_start_message(start_message)
        if stream_config.model not in BACKENDS:
            await _send_stream_error(
                websocket,
                "unknown_model",
                "requested model is not configured",
                _STREAM_CLOSE_NOT_FOUND,
            )
            return
        backend = BACKENDS[stream_config.model]
        if not REGISTRY[stream_config.model].get(
            "streaming", True
        ) or not is_streaming_asr_backend(backend):
            await _send_stream_error(
                websocket,
                "streaming_not_supported",
                "requested model does not support streaming",
                _STREAM_CLOSE_CONFLICT,
            )
            return

        reservation = websocket.headers.get(replicas.RESERVATION_HEADER)
        if reservation is not None:
            try:
                _check_cluster_token(websocket.headers.get(replicas.CLUSTER_HEADER))
            except HTTPException:
                await _send_stream_error(
                    websocket, "server_error", "replica authorization failed", 4401
                )
                return
        try:
            slot = await _admit(stream_config.model, "stream", reservation)
        except ModelAdmissionError:
            if reservation is not None or config.SCHEDULER is not None:
                raise
            async with replicas.remote_slot(stream_config.model, "stream") as slot:
                if slot is None:
                    raise
                await replicas.relay(websocket, slot, json.dumps(start_message))
                return
        if slot is not None:
            try:
                await replicas.relay(websocket, slot, json.dumps(start_message))
            finally:
                await replicas.cancel_remote(slot)
            return
        reserved = True
        await _ensure_weights(stream_config.model)
        session = await _start_streaming_backend(backend, stream_config)
        await websocket.send_json(
            pack_event(
                "ready",
                model=stream_config.model,
                encoding=stream_config.encoding,
                sample_rate=stream_config.sample_rate,
                channels=stream_config.channels,
            )
        )

        while True:
            message = await asyncio.wait_for(
                websocket.receive(),
                timeout=config.STREAM_IDLE_TIMEOUT_SECONDS,
            )
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", _STREAM_CLOSE_NORMAL))
            frame = message.get("bytes")
            if frame is not None:
                state.reserve_frame(
                    frame,
                    max_frame_bytes=config.STREAM_MAX_FRAME_BYTES,
                )
                if state.audio_seconds > config.STREAM_MAX_DURATION_SECONDS:
                    state.release_frame(len(frame))
                    raise StreamingProtocolError(
                        "duration_limit",
                        "stream duration limit reached",
                    )
                frame_count += 1
                try:
                    output = await session.feed(frame)
                finally:
                    state.release_frame(len(frame))
                await _send_backend_events(
                    websocket,
                    output,
                    state,
                    stream_config,
                )
                continue

            text = message.get("text")
            if text is None:
                raise StreamingProtocolError(
                    "invalid_message",
                    "message must be binary PCM or JSON control",
                )
            control_message = decode_json_message(text)
            control = parse_control_message(control_message)
            if control == EVENT_CANCEL:
                await session.cancel()
                await websocket.send_json(
                    pack_event(
                        "stats",
                        audio_seconds=state.audio_seconds,
                        frames=frame_count,
                        canceled=True,
                    )
                )
                await websocket.close(code=_STREAM_CLOSE_NORMAL)
                return
            if control == EVENT_END:
                final_event = await session.finalize()
                await _send_backend_events(
                    websocket,
                    final_event,
                    state,
                    stream_config,
                    force_final=True,
                )
                await websocket.send_json(
                    pack_event(
                        "stats",
                        audio_seconds=state.audio_seconds,
                        frames=frame_count,
                        canceled=False,
                    )
                )
                await websocket.close(code=_STREAM_CLOSE_NORMAL)
                return
    except asyncio.TimeoutError:
        if session is not None:
            await session.cancel()
        await _send_stream_error(
            websocket,
            "idle_timeout",
            "stream timed out waiting for client data",
            _STREAM_CLOSE_IDLE_TIMEOUT,
        )
    except (StreamingProtocolError, ModelAdmissionError) as exc:
        if session is not None:
            await session.cancel()
        close_code = _STREAM_CLOSE_PROTOCOL_ERROR
        if exc.code in {"connection_limit", _RESOURCE_CAPACITY, _AUTO_OOM}:
            close_code = _STREAM_CLOSE_LIMIT
        if exc.code == _RESOURCE_TELEMETRY:
            close_code = _STREAM_CLOSE_INTERNAL_ERROR
        if exc.code == "model_busy":
            close_code = _STREAM_CLOSE_CONFLICT
        await _send_stream_error(
            websocket,
            exc.code,
            exc.detail,
            close_code,
        )
    except WebSocketDisconnect:
        if session is not None:
            await session.cancel()
    except Exception:  # noqa: BLE001
        log.exception("streaming transcription failed")
        if session is not None:
            await session.cancel()
        await _send_stream_error(
            websocket,
            "server_error",
            "streaming transcription failed",
            _STREAM_CLOSE_INTERNAL_ERROR,
        )
    finally:
        with CancelScope(shield=True):
            try:
                if session is not None:
                    await session.close()
            finally:
                if reserved and stream_config is not None:
                    await _release_model(stream_config.model, streaming=True)


@app.delete(
    "/api/ps/{model_id:path}",
    tags=[_MODEL_TAG],
    summary="Unload a model",
    description=(
        "Release the loaded model with the given ID. A model with active "
        "inference requests cannot be unloaded. Pass the idle_token from "
        "GET /api/ps to reject a stale eviction decision."
    ),
)
async def unload_one(
    model_id: str,
    replica_id: str | None = None,
    cluster_token: ClusterHeader = None,
    idle_token: Annotated[str | None, Query(max_length=128)] = None,
) -> Response:
    decoded = unquote(model_id)
    if cluster_token is not None:
        _check_cluster_token(cluster_token)
        if replica_id != config.INSTANCE_ID:
            raise HTTPException(404, "replica identity mismatch")
    if replica_id is not None and replica_id != config.INSTANCE_ID:
        origin = config.REPLICAS.get(replica_id)
        if origin is None:
            raise HTTPException(404, "unknown replica ID")
        if idle_token is not None:
            return await replicas.peer_unload(origin, decoded, replica_id, idle_token)
        return await replicas.peer_unload(origin, decoded, replica_id)
    backend = BACKENDS.get(decoded)
    if backend is None:
        return JSONResponse({"detail": f"unknown model {decoded!r}"}, status_code=404)
    async with _model_lock:
        _purge_reservations()
        if _active_request_count(decoded) or any(
            r.model == decoded for r in _reservations.values()
        ):
            return JSONResponse(
                {"detail": "model has active inference requests"},
                status_code=409,
            )
        if not backend.loaded():
            return JSONResponse({"detail": "not loaded"}, status_code=404)
        expected = _idle_tokens.get(decoded)
        if idle_token is not None and (
            expected is None
            or not hmac.compare_digest(idle_token.encode(), expected.encode())
        ):
            return JSONResponse({"detail": "model idle state changed"}, status_code=409)
        await backend.unload()
        _idle_tokens.pop(decoded, None)
        _scheduler_event(
            "model_unloaded",
            decoded,
            reason="conditional_unload" if idle_token is not None else "manual_unload",
        )
    return JSONResponse({"unloaded": decoded}, status_code=200)


class UnloadResult(BaseModel):
    unloaded: list[str] = Field(
        description="IDs of the models released by this request."
    )


@app.post(
    "/v1/unload",
    tags=[_MODEL_TAG],
    summary="Unload all models",
    description=(
        "Stop model workers and release their CPU and GPU memory. "
        "Workers restart on demand."
    ),
    responses={
        409: {"description": "A model is serving active inference or a stream."}
    },
)
async def unload_all() -> UnloadResult:
    async with _model_lock:
        _purge_reservations()
        if _active_request_count() or _reservations:
            raise HTTPException(
                status_code=409,
                detail="models have active inference requests",
            )
        unloaded = [
            model_id for model_id, backend in BACKENDS.items() if backend.loaded()
        ]
        for model_id, backend in BACKENDS.items():
            if isinstance(backend, WorkerBackend) or backend.loaded():
                await backend.unload()
                _idle_tokens.pop(model_id, None)
                if model_id in unloaded:
                    _scheduler_event("model_unloaded", model_id, reason="bulk_unload")
    return UnloadResult(unloaded=unloaded)


@app.post(
    "/unload",
    tags=[_MODEL_TAG],
    summary="Unload all models (legacy)",
    description="Use POST /v1/unload for new clients.",
    operation_id="unload_all_unload_post",
    deprecated=True,
)
async def unload_all_legacy() -> dict[str, Any]:
    return (await unload_all()).model_dump()


_DIARIZATION_TRUE = {"true", "1", "yes", "on"}


def _parse_diarization(raw: str | None) -> bool:
    if raw is None:
        return False
    return raw.strip().lower() in _DIARIZATION_TRUE


async def load_audio_from_path(file_path: str) -> tuple[bytes, str]:
    """Return ``(raw_bytes, original_name)`` for a URL or staged-file path.

    Raises ``downloads_mod.DownloadError`` / ``files_mod.FilePathError`` for
    bad input, ``FileNotFoundError`` if a staged path is missing. The
    ``TALKIES_MAX_UPLOAD_BYTES`` cap intentionally does NOT apply here —
    the file already lives on disk (or got fetched into the cache under
    the URL-download cap), and this function just hands the bytes back.
    """
    if downloads_mod.is_url(file_path):
        src_path = await downloads_mod.ensure_downloaded(file_path)
    else:
        rel = files_mod.sanitize_path(file_path)
        src_path = files_mod.resolve_under(config.FILES_DIR, rel)
        if not src_path.is_file():
            raise FileNotFoundError(f"file_path not found: {file_path}")
    raw = await asyncio.to_thread(src_path.read_bytes)
    return raw, src_path.name


class SpeechRequest(BaseModel):
    """OpenAI-compatible POST body for ``/v1/audio/speech``.

    ``instructions`` controls speech style for backends that support it
    (Qwen3-TTS: passed as the ``instruct`` parameter to ``generate_voice_clone``;
    works best in ICL mode i.e. when a ``.txt`` transcript exists for the voice).
    Ignored by Kokoro, which has no instruction-prompt input.
    ``speed`` clamped to 0.25-4.0 (matches OpenAI's documented range).
    """

    model: str = Field(
        description="ID of a configured speech model from GET /v1/models.",
    )
    input: str = Field(description="Text to read aloud.")
    voice: str | None = Field(
        default=None,
        description="Voice ID for this model. Omit to use its default voice.",
    )
    response_format: str | None = Field(
        default=None,
        description=(
            "Audio encoding. Use mp3, opus, aac, flac, wav or pcm. "
            "The default is mp3."
        ),
    )
    speed: float | None = Field(
        default=None,
        ge=0.25,
        le=4.0,
        description="Playback speed multiplier. A value of 1 is normal speed.",
    )
    instructions: str | None = Field(
        default=None,
        description="Delivery or style instructions for models that support them.",
    )
    config: SpeechConfig | None = Field(
        default=None, description="Optional model-specific speech settings."
    )
    emotion_voice: str | None = Field(
        default=None,
        max_length=256,
        description="A separate custom voice recording for IndexTTS emotion.",
    )
    voice_controls: dict[str, float] | None = Field(
        default=None,
        max_length=6,
        description="Named delivery controls and doses for ZONOS3-Mini.",
    )
    # Non-OpenAI extra params — OpenAI SDKs send via extra_body={...}; cURL just
    # adds JSON keys. All are silently ignored by backends that don't use them
    # (Kokoro). Qwen3-TTS reads them across all three modes.
    #
    # `language`           — spoken language (Qwen3 custom_voice / voice_design;
    #                        base mode reads voice's sibling .lang file first).
    # `temperature`        — sampler temperature (Qwen3 only; default 0.9).
    # `top_k`              — top-k truncation (Qwen3 only; default 50).
    # `top_p`              — nucleus sampling (Qwen3 only; default 1.0).
    # `repetition_penalty` — penalize codec-token repeats (Qwen3 only; default 1.05).
    # `max_new_tokens`     — codec-step cap (Qwen3 only; default 2048 = model max).
    # `do_sample`          — false = greedy decode (Qwen3 only; default true).
    language: str | None = Field(
        default=None,
        description="Optional spoken language for a backend that accepts it.",
    )
    temperature: float | None = Field(
        default=None,
        ge=0.0,
        le=2.0,
        description="Sampling temperature for Qwen3 speech.",
    )
    top_k: int | None = Field(
        default=None,
        ge=1,
        le=1000,
        description="Maximum number of candidate tokens during Qwen3 sampling.",
    )
    top_p: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Cumulative probability cutoff for Qwen3 sampling.",
    )
    repetition_penalty: float | None = Field(
        default=None,
        ge=0.5,
        le=2.0,
        description="Penalty applied to repeated codec tokens by Qwen3.",
    )
    max_new_tokens: int | None = Field(
        default=None,
        ge=1,
        le=2048,
        description="Maximum number of codec tokens produced by Qwen3.",
    )
    do_sample: bool | None = Field(
        default=None,
        description="Use sampling in Qwen3. Set false for greedy decoding.",
    )


def _speech_extra(model: str, body: SpeechRequest) -> dict[str, Any]:
    if body.config is None:
        return {}
    schema = options_for(REGISTRY[model].get("executor", ""))
    try:
        extra = schema.model_validate(body.config.extra).model_dump(exclude_none=True)
    except ValidationError as exc:
        fields = ", ".join(
            ".".join(str(part) for part in error["loc"]) for error in exc.errors()
        )
        raise HTTPException(
            status_code=422,
            detail=f"invalid config.extra field(s) for {model}: {fields}",
        ) from exc
    duplicate = {key for key in extra if getattr(body, key, None) is not None}
    if duplicate:
        raise HTTPException(
            status_code=422,
            detail=f"set {', '.join(sorted(duplicate))} only once",
        )
    return extra


@app.get(
    "/v1/audio/speech/config/{model_id:path}",
    tags=[_SPEECH_TAG],
    summary="Get model-specific speech settings",
    description="Return the JSON Schema for this model's config.extra object.",
)
def speech_config(model_id: str) -> dict[str, Any]:
    model = unquote(model_id)
    backend = BACKENDS.get(model)
    if backend is None:
        raise HTTPException(status_code=404, detail="unknown model")
    if not is_tts_backend(backend):
        raise HTTPException(status_code=400, detail="model does not synthesize speech")
    return options_for(REGISTRY[model].get("executor", "")).model_json_schema()


@app.post(
    "/v1/audio/speech",
    tags=[_SPEECH_TAG],
    summary="Synthesize speech",
    description=(
        "Turn text into speech using a configured model. Pick a voice from that "
        "model's voice list. PCM can stream incrementally when the backend "
        "supports it."
    ),
    openapi_extra={
        "requestBody": {
            "content": {
                "application/json": {
                    "example": {
                        "model": "kokoro-82m",
                        "input": "The recording starts now.",
                        "response_format": "wav",
                    }
                }
            }
        }
    },
    response_class=Response,
    responses={
        200: {
            "description": "Audio in the requested format.",
            "content": {
                tts_mod.content_type_for(fmt): {"schema": _BINARY_SCHEMA}
                for fmt in tts_mod.SUPPORTED_FORMATS
            },
        }
    },
)
async def speech(
    body: SpeechRequest,
    cluster_token: ClusterHeader = None,
    reservation: ReservationHeader = None,
) -> Response:
    if reservation is not None:
        _check_cluster_token(cluster_token)
    model = body.model
    if log.isEnabledFor(logging.DEBUG):
        # Full request body — DEBUG only, PII-bearing (input text +
        # instructions). Logged before validation so rejected requests are
        # captured too. `input_len` stays visible at higher levels' mental
        # model; the raw text is DEBUG-gated.
        log.debug(
            "tts request",
            extra={
                "endpoint": "/v1/audio/speech",
                "req_model": model,
                "req_voice": body.voice,
                "req_response_format": body.response_format,
                "req_speed": body.speed,
                "req_language": body.language,
                "req_instructions": body.instructions,
                "req_sampling": {
                    "temperature": body.temperature,
                    "top_k": body.top_k,
                    "top_p": body.top_p,
                    "repetition_penalty": body.repetition_penalty,
                    "max_new_tokens": body.max_new_tokens,
                    "do_sample": body.do_sample,
                },
                "input_len": len(body.input),
                "input_text": body.input,
            },
        )
    if model not in BACKENDS:
        raise HTTPException(
            status_code=404,
            detail=f"unknown model {model!r}; configured: {list(BACKENDS.keys())}",
        )
    backend = BACKENDS[model]
    if not is_tts_backend(backend):
        raise HTTPException(
            status_code=400,
            detail=f"model {model!r} is not a TTS model — try /v1/audio/transcriptions",
        )

    extra = _speech_extra(model, body)
    fmt = (body.response_format or "mp3").lower()
    if fmt not in tts_mod.SUPPORTED_FORMATS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"unsupported response_format {fmt!r}; supported: "
                f"{list(tts_mod.SUPPORTED_FORMATS)}"
            ),
        )

    if not body.input.strip():
        raise HTTPException(status_code=400, detail="input text is empty")

    speed = body.speed if body.speed is not None else 1.0

    # PCM streaming path — only when the backend natively supports it
    # (currently Qwen3-TTS only). Yields int16 LE PCM chunks as they are
    # decoded; no container header. The X-Sample-Rate header signals the
    # waveform parameters to the client.
    # Non-OpenAI sampling knobs (Qwen3-TTS only — Kokoro silently drops).
    # Pack into a single dict so the backend signature stays clean as we
    # add or remove knobs over time.
    sampling: dict[str, Any] = {
        k: v
        for k, v in {
            "temperature": body.temperature,
            "top_k": body.top_k,
            "top_p": body.top_p,
            "repetition_penalty": body.repetition_penalty,
            "max_new_tokens": body.max_new_tokens,
            "do_sample": body.do_sample,
            EMOTION_VOICE: body.emotion_voice,
            VOICE_CONTROLS: body.voice_controls,
        }.items()
        if v is not None
    }
    sampling.update(extra)

    try:
        slot = await _admit(model, "speech", reservation)
    except ModelAdmissionError as exc:
        slot = None
        if reservation is None and config.SCHEDULER is None:
            slot = await replicas.reserve_remote(model, "speech")
        if slot is None:
            raise HTTPException(exc.status_code, exc.detail) from exc
    if slot is not None:
        try:
            return await replicas.speech(slot, body.model_dump())
        except BaseException:
            await replicas.cancel_remote(slot)
            raise

    try:
        await _ensure_weights(model)
        try:
            default_voice = backend.default_voice()
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        voice = body.voice or default_voice
        catalog = backend.voices()
        if voice not in catalog:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"unknown voice {voice!r} for model {model!r}; "
                    f"{len(catalog)} voice(s) available — call GET /v1/audio/voices "
                    "to list them"
                ),
            )
    except BaseException:
        await _release_model(model)
        raise

    if fmt == "pcm" and hasattr(backend, "synthesize_stream"):
        chunk_size = config.QWEN3_STREAM_CHUNK_SIZE
        if log.isEnabledFor(logging.DEBUG):
            log.debug(
                "tts stream start",
                extra={
                    "resp_model": model,
                    "resp_voice": voice,
                    "resp_format": fmt,
                    "resp_sample_rate": backend.sample_rate,  # type: ignore[union-attr]
                    "chunk_size": chunk_size,
                },
            )

        async def _pcm_stream() -> AsyncIterator[bytes]:
            try:
                async with aclosing(
                    backend.synthesize_stream(
                        body.input,
                        voice=voice,
                        speed=speed,
                        instructions=body.instructions,
                        language=body.language,
                        sampling=sampling,
                        chunk_size=chunk_size,
                    )
                ) as chunks:
                    async for chunk in chunks:
                        yield chunk
            except (ValueError, FileNotFoundError, RuntimeError) as exc:
                # Headers are already committed; log and stop the stream.
                log.error("qwen3_tts streaming error (stream aborted): %s", exc)
            finally:
                with CancelScope(shield=True):
                    await _release_model(model)

        return StreamingResponse(
            _pcm_stream(),
            media_type="application/octet-stream",
            headers={"X-Sample-Rate": str(backend.sample_rate)},  # type: ignore
        )

    try:
        try:
            synth = await backend.synthesize(
                body.input,
                voice=voice,
                speed=speed,
                instructions=body.instructions,
                language=body.language,
                sampling=sampling,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        try:
            audio_bytes, content_type = await tts_mod.encode_audio(
                synth.pcm_int16, synth.sample_rate, fmt
            )
        except tts_mod.TTSEncodingError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        if log.isEnabledFor(logging.DEBUG):
            log.debug(
                "tts response",
                extra={
                    "resp_model": model,
                    "resp_voice": voice,
                    "resp_format": fmt,
                    "resp_sample_rate": synth.sample_rate,
                    "resp_bytes": len(audio_bytes),
                    "resp_content_type": content_type,
                },
            )
        return Response(content=audio_bytes, media_type=content_type)
    finally:
        await _release_model(model)


@app.post(
    "/v1/audio/transcriptions",
    tags=[_TRANSCRIPTION_TAG],
    summary="Transcribe audio",
    description=(
        "Send a multipart request with either a file upload or a file_path "
        "containing a staged path or an HTTP(S) URL. Select a transcription "
        "model. The requested format determines whether the response is JSON, "
        "plain text or subtitles."
    ),
    openapi_extra={
        "requestBody": {
            "content": {
                "multipart/form-data": {
                    "example": {
                        "model": "whisper-large-v3-turbo",
                        "file_path": "uploads/interview.wav",
                        "response_format": "verbose_json",
                    }
                }
            }
        }
    },
    responses={
        200: {
            "description": "Transcript or subtitles in the requested response format.",
            "content": {
                "application/json": {"schema": {"type": "object"}},
                "text/plain": {"schema": {"type": "string"}},
                "application/x-subrip": {"schema": {"type": "string"}},
                "text/vtt": {"schema": {"type": "string"}},
            },
        }
    },
)
async def transcribe(
    file: UploadFile | None = File(
        default=None, description="Audio to upload. Omit when using file_path."
    ),
    file_path: str | None = Form(
        default=None, description="Staged path or URL. Omit with a file upload."
    ),
    model: str = Form(..., description="ID of a configured transcription model."),
    language: str | None = Form(
        default=None, description="Language hint for models that support it."
    ),
    response_format: str = Form(
        default="json", description="Transcript format such as json, text, srt or vtt."
    ),
    prompt: str | None = Form(
        default=None, description="Accepted for OpenAI compatibility and ignored."
    ),
    temperature: float | None = Form(
        default=None, description="Accepted for OpenAI compatibility and ignored."
    ),
    timestamp_granularities: list[str] = Form(
        default=[],
        alias="timestamp_granularities[]",
        description="OpenAI timestamp option. Verbose JSON returns both levels.",
    ),
    diarization: str | None = Form(
        default=None, description="Set true to transcribe stereo channels separately."
    ),
    cluster_token: ClusterHeader = None,
    reservation: ReservationHeader = None,
    staged_input: StagedInputHeader = None,
) -> Any:
    if reservation is not None:
        _check_cluster_token(cluster_token)
    if staged_input is not None and (
        reservation is None or not config.REPLICA_SHARED_DATA
    ):
        raise HTTPException(
            400, "shared input requires a replica reservation and shared data"
        )
    if log.isEnabledFor(logging.DEBUG):
        log.debug(
            "asr request",
            extra={
                "endpoint": "/v1/audio/transcriptions",
                "req_model": model,
                "req_language": language,
                "req_response_format": response_format,
                "req_diarization": diarization,
                "req_timestamp_granularities": timestamp_granularities,
                "req_prompt": prompt,
                "req_temperature": temperature,
                "req_has_upload": file is not None and (file.filename or "") != "",
                "req_file_path": file_path,
            },
        )
    del prompt, temperature  # accepted for OpenAI compatibility, not used

    has_upload = file is not None and (file.filename or "") != ""
    has_path = file_path is not None and file_path.strip() != ""
    if sum((has_upload, has_path, staged_input is not None)) != 1:
        raise HTTPException(
            status_code=400,
            detail="must specify exactly one of `file` (multipart upload) "
            "or `file_path` (path under /v1/files)",
        )

    if model not in BACKENDS:
        raise HTTPException(
            status_code=404,
            detail=f"unknown model {model!r}; configured: {list(BACKENDS.keys())}",
        )
    if not is_asr_backend(BACKENDS[model]):
        raise HTTPException(
            status_code=400,
            detail=f"model {model!r} is not an ASR model — try /v1/audio/speech",
        )

    do_diarize = _parse_diarization(diarization)

    raw: bytes | None = None
    original_name = file_path or ""
    if has_upload:
        assert file is not None  # for type checkers; has_upload guarantees this
        raw = await file.read(config.MAX_UPLOAD_BYTES + 1)
        if len(raw) > config.MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"upload too large ({len(raw)} bytes "
                    f"> {config.MAX_UPLOAD_BYTES})"
                ),
            )
        original_name = file.filename or "audio"

    try:
        payload = await run_transcription_pipeline(
            raw=raw,
            original_name=original_name,
            model=model,
            language=language,
            response_format=response_format,
            do_diarize=do_diarize,
            granularities=timestamp_granularities,
            source_path=None if has_upload else file_path,
            reservation=reservation,
            staged_input=staged_input,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (downloads_mod.DownloadError, files_mod.FilePathError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except KeyError as exc:
        # Race: model went away between the 404 check above and the
        # pipeline's own check (config reload, etc.). Map to 404.
        raise HTTPException(
            status_code=404,
            detail=f"unknown model {exc.args[0]!r}",
        ) from exc
    except NotStereoError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except AudioConversionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    fmt = (response_format or "json").lower()
    if log.isEnabledFor(logging.DEBUG):
        transcript = payload.get("text") if isinstance(payload, dict) else payload
        log.debug(
            "asr transcript",
            extra={
                "resp_model": model,
                "resp_format": fmt,
                "resp_source": original_name,
                "resp_bytes": len(raw) if raw is not None else None,
                "transcript": transcript,
            },
        )
    return _wrap_payload(payload, fmt=fmt)


async def run_transcription_pipeline(
    *,
    raw: bytes | None,
    original_name: str,
    model: str,
    language: str | None,
    response_format: str,
    do_diarize: bool,
    granularities: list[str] | None = None,
    source_path: str | None = None,
    reservation: str | None = None,
    staged_input: str | None = None,
) -> str | dict[str, Any]:
    """Admit and run one HTTP or MCP transcription request."""
    if model not in BACKENDS:
        raise KeyError(model)

    async def forward(slot: replicas.RemoteSlot) -> str | dict[str, Any]:
        fields = {
            "model": model,
            "language": language,
            "response_format": response_format,
            "diarization": str(do_diarize).lower(),
            "file_path": source_path,
        }
        return await replicas.transcribe(
            slot, fields, raw, original_name, granularities or []
        )

    try:
        slot = await _admit(model, "transcription", reservation)
    except ModelAdmissionError as exc:
        if reservation is None and config.SCHEDULER is None:
            async with replicas.remote_slot(model, "transcription") as slot:
                if slot is not None:
                    return await forward(slot)
        raise HTTPException(exc.status_code, exc.detail) from exc
    if slot is not None:
        try:
            return await forward(slot)
        finally:
            await replicas.cancel_remote(slot)
    try:
        if staged_input is not None:
            path = files_mod.resolve_under(
                config.REPLICA_INPUTS_DIR, files_mod.sanitize_path(staged_input)
            )
            with path.open("rb") as stream:
                raw = await asyncio.to_thread(stream.read, config.MAX_UPLOAD_BYTES + 1)
            if len(raw) > config.MAX_UPLOAD_BYTES:
                raise HTTPException(413, "shared input exceeds the upload limit")
            original_name = path.name
        elif raw is None:
            assert source_path is not None
            raw, original_name = await load_audio_from_path(source_path)
        await _ensure_weights(model)
        return await _run_reserved_transcription_pipeline(
            raw=raw,
            original_name=original_name,
            model=model,
            language=language,
            response_format=response_format,
            do_diarize=do_diarize,
            granularities=granularities,
        )
    finally:
        await _release_model(model)


async def _run_reserved_transcription_pipeline(
    *,
    raw: bytes,
    original_name: str,
    model: str,
    language: str | None,
    response_format: str,
    do_diarize: bool,
    granularities: list[str] | None = None,
) -> str | dict[str, Any]:
    """Run the post-audio-resolution transcribe flow; return the raw payload.

    Returns:
      str for fmt in {text/txt/srt/vtt}; dict for fmt in {json/verbose_json}.

    Raises:
      KeyError                — unknown model slug (caller maps to 404)
      NotStereoError          — diarization=true on a mono / >2ch input (400)
      AudioConversionError    — ffmpeg couldn't decode the bytes (400)

    Shared between the HTTP endpoint and the MCP ``transcribe`` tool so
    both stay in lock-step on eviction, language defaults, and the render.
    """
    if model not in BACKENDS:
        raise KeyError(model)
    backend = BACKENDS[model]
    entry = REGISTRY[model]
    source_lang = language or entry.get("default_source_lang")
    target_lang = entry.get("default_target_lang", source_lang)
    task = entry.get("default_task", "asr")
    fmt = (response_format or "json").lower()
    # Timestamps are needed for verbose_json (always) and srt/vtt (built from
    # segments). Cheaper formats (text/json) skip the timestamp pass — except
    # under diarization, where we use per-segment timestamps to interleave
    # L/R speakers chronologically. Without timestamps the text/json output
    # would degenerate to "L: <all L text>\nR: <all R text>" blocks.
    needs_timestamps = fmt in _VERBOSE_FORMATS or do_diarize
    grans = list(granularities or [])

    if do_diarize:
        l_path, r_path = await asyncio.to_thread(
            to_wav_16k_split_lr, raw, original_name
        )
        try:
            duration = await asyncio.to_thread(_wav_duration_seconds, l_path)
            # Transcribe channels sequentially through the same backend so the
            # model only sits resident once.
            l_res = await backend.transcribe(
                l_path,
                source_lang=source_lang,
                target_lang=target_lang,
                task=task,
                with_timestamps=needs_timestamps,
            )
            r_res = await backend.transcribe(
                r_path,
                source_lang=source_lang,
                target_lang=target_lang,
                task=task,
                with_timestamps=needs_timestamps,
            )
        finally:
            for p in (l_path, r_path):
                try:
                    os.unlink(p)
                except OSError:
                    pass

        result = _merge_lr_results(l_res, r_res)
        if duration is not None and result.duration is None:
            result.duration = duration
        if result.language is None:
            result.language = source_lang
        return _render_payload(
            result, fmt=fmt, task=task, granularities=grans, diarized=True
        )

    wav_path = await asyncio.to_thread(to_wav_16k_mono, raw, original_name)
    try:
        duration = await asyncio.to_thread(_wav_duration_seconds, wav_path)
        result = await backend.transcribe(
            wav_path,
            source_lang=source_lang,
            target_lang=target_lang,
            task=task,
            with_timestamps=needs_timestamps,
        )
    finally:
        try:
            os.unlink(wav_path)
        except OSError:
            pass

    if duration is not None and result.duration is None:
        result.duration = duration
    if result.language is None:
        result.language = source_lang
    return _render_payload(
        result, fmt=fmt, task=task, granularities=grans, diarized=False
    )


def _wrap_payload(payload: str | dict[str, Any], *, fmt: str) -> Any:
    """Translate the pipeline payload into the FastAPI response object."""
    if fmt in ("text", "txt"):
        return PlainTextResponse(str(payload))
    if fmt == "srt":
        return PlainTextResponse(str(payload), media_type="application/x-subrip")
    if fmt == "vtt":
        return PlainTextResponse(str(payload), media_type="text/vtt")
    return payload


def _resolve_files_path(raw: str) -> Any:
    try:
        rel = files_mod.sanitize_path(raw)
        return files_mod.resolve_under(config.FILES_DIR, rel), str(rel)
    except files_mod.FilePathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get(
    "/v1/files",
    tags=[_FILE_TAG],
    summary="List staged files",
    description="Return the relative paths and sizes of files in the staging area.",
)
def files_list() -> dict[str, Any]:
    return {"files": files_mod.list_files(config.FILES_DIR)}


@app.put(
    "/v1/files/{path:path}",
    tags=[_FILE_TAG],
    summary="Upload a staged file",
    description=(
        "Send the file as raw bytes. Use the relative path from the URL as "
        "file_path in a later transcription request."
    ),
    status_code=201,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": _BINARY_SCHEMA}},
        }
    },
    responses={
        201: {
            "description": "Staged file path and size in bytes.",
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "required": ["path", "size"],
                        "properties": {
                            "path": {"type": "string"},
                            "size": {"type": "integer"},
                        },
                    }
                }
            },
        }
    },
)
async def files_put(path: str, request: Request) -> JSONResponse:
    dest, rel_str = _resolve_files_path(path)
    body = await request.body()
    if len(body) > config.MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"upload too large ({len(body)} bytes > {config.MAX_UPLOAD_BYTES})",
        )
    await asyncio.to_thread(files_mod.write_atomic, dest, body)
    return JSONResponse(
        {"path": rel_str, "size": len(body)},
        status_code=201,
    )


@app.get(
    "/v1/files/{path:path}",
    tags=[_FILE_TAG],
    summary="Download a staged file",
    description="Return the stored bytes for the requested staging path.",
    response_class=FileResponse,
    responses={
        200: {
            "description": "Staged file bytes. Content-Type follows the filename.",
            "content": {"application/octet-stream": {"schema": _BINARY_SCHEMA}},
        }
    },
)
def files_get(path: str) -> FileResponse:
    src, rel_str = _resolve_files_path(path)
    if src.is_symlink() or not src.is_file():
        raise HTTPException(status_code=404, detail=f"file not found: {rel_str}")
    mime, _ = mimetypes.guess_type(src.name)
    return FileResponse(
        path=str(src),
        media_type=mime or "application/octet-stream",
        filename=src.name,
    )


@app.delete(
    "/v1/files/{path:path}",
    tags=[_FILE_TAG],
    summary="Delete a staged file",
    description=(
        "Remove the file at the requested staging path. The response identifies "
        "the deleted file."
    ),
)
def files_delete(path: str) -> JSONResponse:
    target, rel_str = _resolve_files_path(path)
    if target.is_symlink() or not target.is_file():
        raise HTTPException(status_code=404, detail=f"file not found: {rel_str}")
    try:
        target.unlink()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"unlink failed: {exc}") from exc
    files_mod.prune_empty_parents(target, config.FILES_DIR)
    return JSONResponse({"deleted": rel_str}, status_code=200)


def _render_payload(
    result: TranscribeResult,
    *,
    fmt: str,
    task: str,
    granularities: list[str],
    diarized: bool,
) -> str | dict[str, Any]:
    """Convert a TranscribeResult into the raw payload for the response.

    Returns a string for plain-text formats (text/txt/srt/vtt) and a dict
    for JSON formats (json/verbose_json). The HTTP wrapper / MCP tool then
    decides how to serialise + transport it.
    """
    if fmt in ("text", "txt"):
        return _diarized_text(result) if diarized else result.text
    if fmt == "verbose_json":
        return _verbose_json_response(result, task=task, granularities=granularities)
    if fmt == "srt":
        return _segments_to_srt(_segments_for_subtitles(result), diarized=diarized)
    if fmt == "vtt":
        return _segments_to_vtt(_segments_for_subtitles(result), diarized=diarized)
    if diarized:
        return {"text": _diarized_text(result)}
    return {"text": result.text}


def _tag_channel(items: list[dict], channel: str) -> list[dict]:
    """Return a fresh list with `channel` annotated on each segment/word."""
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        copy = dict(item)
        copy["channel"] = channel
        out.append(copy)
    return out


def _merge_lr_results(
    l_res: TranscribeResult, r_res: TranscribeResult
) -> TranscribeResult:
    """Combine left+right per-channel results into one diarized TranscribeResult.

    Segments and words are tagged with channel ("L"/"R") and merged by start
    time so the timeline reads chronologically across speakers. Text is
    rebuilt by walking the merged segments and prefixing each with its
    channel (one transcript line per channel switch / segment), matching the
    text/srt/vtt output shape.
    """
    l_segs = _tag_channel(list(l_res.segments), "L")
    r_segs = _tag_channel(list(r_res.segments), "R")
    merged_segs = sorted(
        l_segs + r_segs, key=lambda s: (float(s.get("start") or 0), s["channel"])
    )
    # Re-id after merge so downstream consumers see contiguous ids.
    for idx, seg in enumerate(merged_segs):
        seg["id"] = idx

    l_words = _tag_channel(list(l_res.words), "L")
    r_words = _tag_channel(list(r_res.words), "R")
    merged_words = sorted(
        l_words + r_words, key=lambda w: (float(w.get("start") or 0), w["channel"])
    )

    if merged_segs:
        # Plain-text / json output collapses consecutive same-channel segments
        # into one turn line so the reader sees "L: <whole sentence>" instead
        # of one short line per breath. Verbose_json / srt / vtt keep the raw
        # granular segments — clients reading those need the per-segment
        # timestamps. See _merge_consecutive_same_channel for the rule.
        turn_text_lines: list[str] = []
        cur_channel: str | None = None
        cur_parts: list[str] = []
        for seg in merged_segs:
            chan = seg["channel"]
            piece = str(seg.get("text", "")).strip()
            if not piece:
                continue
            if chan != cur_channel:
                if cur_channel is not None and cur_parts:
                    turn_text_lines.append(
                        f"{cur_channel}: {' '.join(cur_parts).strip()}"
                    )
                cur_channel = chan
                cur_parts = [piece]
            else:
                cur_parts.append(piece)
        if cur_channel is not None and cur_parts:
            turn_text_lines.append(f"{cur_channel}: {' '.join(cur_parts).strip()}")
        text = "\n".join(turn_text_lines)
    else:
        # Backends that don't emit segments (SALM): fall back to whole-channel
        # text blocks, one per channel that produced output.
        parts: list[str] = []
        if l_res.text.strip():
            parts.append(f"L: {l_res.text.strip()}")
        if r_res.text.strip():
            parts.append(f"R: {r_res.text.strip()}")
        text = "\n".join(parts)

    duration = max(
        (d for d in (l_res.duration, r_res.duration) if d is not None), default=None
    )
    language = l_res.language or r_res.language

    return TranscribeResult(
        text=text,
        segments=merged_segs,
        words=merged_words,
        language=language,
        duration=duration,
        supports_timestamps=(l_res.supports_timestamps or r_res.supports_timestamps),
    )


def _diarized_text(result: TranscribeResult) -> str:
    """Render the channel-prefixed text body. `_merge_lr_results` already
    formats text this way; this is a thin alias for clarity at call sites.
    """
    return result.text


def _wav_duration_seconds(wav_path: str) -> float | None:
    """Return duration of a 16-bit mono PCM WAV in seconds."""
    import wave

    try:
        with wave.open(wav_path, "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            if not rate:
                return None
            return frames / float(rate)
    except (OSError, wave.Error):
        return None


def _verbose_json_response(
    result: TranscribeResult,
    *,
    task: str,
    granularities: list[str],
) -> dict[str, Any]:
    """Build OpenAI-shaped verbose_json. Whisper-only fields are null-filled
    so clients reading e.g. segment.avg_logprob don't crash.

    Note on granularities: OpenAI defaults to `segment` only, with `word`
    opt-in via `timestamp_granularities[]=word`. The LiteLLM proxy collapses
    repeated form fields to a single value (last wins), so a client asking
    for both via LiteLLM arrives here as `['word']`. To avoid that footgun
    we always emit both — it's free for us since the backend computes both
    in the same pass, and clients that only read one are unaffected.
    """
    del granularities  # always emit both; see docstring

    segments_out: list[dict] = []
    for seg in result.segments:
        item: dict[str, Any] = {
            "id": seg.get("id", 0),
            "seek": 0,
            "start": seg["start"],
            "end": seg["end"],
            "text": seg.get("text", ""),
            "tokens": [],
            "temperature": 0.0,
            "avg_logprob": None,
            "compression_ratio": None,
            "no_speech_prob": None,
        }
        if "channel" in seg:
            item["channel"] = seg["channel"]
        segments_out.append(item)

    return {
        "task": "translate" if task == "ast" else "transcribe",
        "language": result.language or "en",
        "duration": result.duration if result.duration is not None else 0.0,
        "text": result.text,
        "segments": segments_out,
        "words": list(result.words),
    }


def _segments_for_subtitles(result: TranscribeResult) -> list[dict]:
    if result.segments:
        return result.segments
    # Fallback: one segment spanning the full audio duration.
    end = result.duration if result.duration is not None else 0.0
    return [{"id": 0, "start": 0.0, "end": end, "text": result.text}]


def _format_srt_timestamp(seconds: float) -> str:
    total_ms = int(round(seconds * 1000))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _format_vtt_timestamp(seconds: float) -> str:
    return _format_srt_timestamp(seconds).replace(",", ".")


def _seg_text(seg: dict, *, diarized: bool) -> str:
    text = str(seg.get("text", "")).strip()
    if diarized:
        channel = seg.get("channel")
        if channel:
            return f"{channel}: {text}"
    return text


def _segments_to_srt(segments: list[dict], *, diarized: bool = False) -> str:
    lines: list[str] = []
    for idx, seg in enumerate(segments, start=1):
        lines.append(str(idx))
        lines.append(
            f"{_format_srt_timestamp(seg['start'])} --> "
            f"{_format_srt_timestamp(seg['end'])}"
        )
        lines.append(_seg_text(seg, diarized=diarized))
        lines.append("")
    return "\n".join(lines)


def _segments_to_vtt(segments: list[dict], *, diarized: bool = False) -> str:
    lines: list[str] = ["WEBVTT", ""]
    for seg in segments:
        lines.append(
            f"{_format_vtt_timestamp(seg['start'])} --> "
            f"{_format_vtt_timestamp(seg['end'])}"
        )
        lines.append(_seg_text(seg, diarized=diarized))
        lines.append("")
    return "\n".join(lines)


# MCP server wiring. Built once at import time so the lifespan can drive
# its session manager and FastAPI routes know about the mount.
MCP_SERVER = build_mcp_server(
    backends=BACKENDS,
    registry=REGISTRY,
    transcribe_runner=run_transcription_pipeline,
)
app.mount("/v1/mcp", MCP_SERVER.streamable_http_app())


def main() -> int:
    configure_logging(config.LOG_DIR)
    import uvicorn

    log.info("talkies: starting on 0.0.0.0:8000")
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=8000,
        log_config=None,
        workers=1 if config.CLUSTER_TOKEN else None,
        ws_max_size=max(
            config.STREAM_MAX_FRAME_BYTES,
            MAX_CONTROL_MESSAGE_BYTES,
        ),
        ws_max_queue=_STREAM_MAX_PENDING_MESSAGES,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
