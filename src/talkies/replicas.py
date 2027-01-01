"""Talkies peer transport and single-use reservations."""

from __future__ import annotations

import asyncio
import csv
import logging
import re
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx
from anyio import CancelScope
from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from . import config

Kind = Literal["speech", "transcription", "stream"]
CLUSTER_HEADER = "X-Talkies-Cluster-Token"
RESERVATION_HEADER = "X-Talkies-Reservation"
STAGED_INPUT_HEADER = "X-Talkies-Staged-Input"
ROOT = "/internal/replicas"
_RESERVE = ROOT + "/reservations"
_CONTROL_TIMEOUT = 3.0
_INFERENCE_TIMEOUT = 4 * 3600.0
_CAPACITY_STATUSES = frozenset({404, 409, 429, 503})
log = logging.getLogger("talkies.replicas")


class ModelStatus(BaseModel):
    id: str
    repo: str
    replica_id: str
    device: str
    status: Literal["loading", "running", "idle", "reserved"]
    loaded: bool
    idle_seconds: float | None
    active_requests: int
    active_streams: int
    pending_reservations: int
    max_concurrency: int
    model_slug: str | None = None
    gpu_uuid: str | None = None
    worker_rss_mib: int | None = None
    ram_resident_estimate_mib: int | None = None
    vram_resident_estimate_mib: int | None = None
    ram_committed_mib: int | None = None
    vram_committed_mib: int | None = None
    auto_vram: bool = False
    evictable: bool = False
    idle_token: str | None = None


class GPUStatus(BaseModel):
    index: int
    uuid: str | None = None
    name: str
    memory_used_mib: int | None
    memory_free_mib: int | None
    memory_total_mib: int | None
    utilization_percent: int | None


class MemoryStatus(BaseModel):
    budget_mib: int | None = None
    headroom_mib: int = 0
    committed_mib: int | None = None
    available_mib: int | None = None


class InstanceStatus(BaseModel):
    replica_id: str
    reachable: bool
    device: str | None = None
    models: list[ModelStatus] = Field(default_factory=list)
    gpus: list[GPUStatus] = Field(default_factory=list)
    scheduler_gpu_uuid: str | None = None
    ram: MemoryStatus = Field(default_factory=MemoryStatus)
    vram: MemoryStatus = Field(default_factory=MemoryStatus)


class ProcessStatus(BaseModel):
    resource_contract_version: Literal[1] = 1
    models: list[ModelStatus]
    instances: list[InstanceStatus]


@dataclass(frozen=True)
class Reservation:
    model: str
    kind: Kind
    expires_at: float


@dataclass(frozen=True)
class RemoteSlot:
    peer_id: str
    origin: str
    token: str

    def headers(self) -> dict[str, str]:
        return {**peer_headers(), RESERVATION_HEADER: self.token}


def peer_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {config.AUTH_TOKEN}",
        CLUSTER_HEADER: config.CLUSTER_TOKEN,
    }


def _control_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=_CONTROL_TIMEOUT, trust_env=False)


async def reserve_remote(
    model: str,
    kind: Kind,
    *,
    warm_only: bool = False,
    model_slug: str | None = None,
    device: str | None = None,
) -> RemoteSlot | None:
    if not config.REPLICAS:
        return None
    request: dict[str, Any] = {"model": model, "kind": kind}
    if model_slug is not None:
        request.update(model_slug=model_slug, device=device, warm_only=warm_only)
    async with _control_client() as client:
        for peer_id, origin in config.REPLICAS.items():
            try:
                response = await client.post(
                    origin + _RESERVE,
                    headers=peer_headers(),
                    json=request,
                )
                if response.status_code in _CAPACITY_STATUSES:
                    continue
                response.raise_for_status()
                record = response.json()
                token = record.get("reservation") if isinstance(record, dict) else None
                if (
                    isinstance(token, str)
                    and 16 <= len(token) <= 128
                    and record.get("replica_id") == peer_id
                ):
                    return RemoteSlot(peer_id, origin, token)
                log.warning("unexpected reservation response from %s", peer_id)
            except (httpx.HTTPError, ValueError):
                log.warning("could not reserve model on %s", peer_id)
    return None


async def cancel_remote(slot: RemoteSlot) -> None:
    # A claim removes the lease, so this cannot release in-flight inference.
    with CancelScope(shield=True):
        async with _control_client() as client:
            try:
                await client.delete(slot.origin + _RESERVE, headers=slot.headers())
            except httpx.HTTPError:
                log.warning("could not cancel reservation on %s", slot.peer_id)


@asynccontextmanager
async def remote_slot(model: str, kind: Kind) -> AsyncIterator[RemoteSlot | None]:
    slot = await reserve_remote(model, kind)
    try:
        yield slot
    finally:
        if slot is not None:
            await cancel_remote(slot)


async def peer_status(peer_id: str, origin: str) -> InstanceStatus:
    async with _control_client() as client:
        try:
            response = await client.get(
                origin + ROOT + "/status", headers=peer_headers()
            )
            response.raise_for_status()
            status = InstanceStatus.model_validate_json(response.content)
            if (
                status.reachable
                and status.replica_id == peer_id
                and all(model.replica_id == peer_id for model in status.models)
            ):
                return status
        except (httpx.HTTPError, ValidationError):
            pass
    return InstanceStatus(replica_id=peer_id, reachable=False)


async def peer_unload(
    origin: str,
    model_id: str,
    peer_id: str,
    idle_token: str | None = None,
) -> Response:
    from urllib.parse import quote

    params = {"replica_id": peer_id}
    if idle_token is not None:
        params["idle_token"] = idle_token
    async with _control_client() as client:
        try:
            response = await client.delete(
                origin + "/api/ps/" + quote(model_id, safe=""),
                params=params,
                headers=peer_headers(),
            )
        except httpx.HTTPError as exc:
            raise HTTPException(503, "replica did not confirm unload") from exc
    if response.status_code >= 500 or response.status_code < 200:
        raise HTTPException(503, "replica did not confirm unload")
    return Response(
        response.content,
        status_code=response.status_code,
        media_type="application/json",
    )


def _inference_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(_INFERENCE_TIMEOUT, connect=_CONTROL_TIMEOUT),
        trust_env=False,
    )


async def speech(slot: RemoteSlot, body: dict[str, Any]) -> StreamingResponse:
    client = _inference_client()
    request = client.build_request(
        "POST", slot.origin + "/v1/audio/speech", headers=slot.headers(), json=body
    )
    try:
        upstream = await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(503, "replica speech request failed") from exc
    except BaseException:
        with CancelScope(shield=True):
            await client.aclose()
        raise

    return _SpeechRelay(client, upstream, slot)


class _SpeechRelay(StreamingResponse):
    def __init__(
        self, client: httpx.AsyncClient, upstream: httpx.Response, slot: RemoteSlot
    ) -> None:
        super().__init__(
            upstream.aiter_bytes(),
            status_code=upstream.status_code,
            headers={
                name: upstream.headers[name]
                for name in ("content-type", "x-sample-rate")
                if name in upstream.headers
            },
        )
        self.client = client
        self.upstream = upstream
        self.slot = slot

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with CancelScope(shield=True):
                try:
                    await self.upstream.aclose()
                finally:
                    await self.client.aclose()
                    await cancel_remote(self.slot)


@asynccontextmanager
async def _staged_upload(raw: bytes | None, name: str) -> AsyncIterator[str | None]:
    if raw is None or not config.REPLICA_SHARED_DATA:
        yield None
        return
    root = config.REPLICA_INPUTS_DIR
    suffix = Path(name).suffix
    if not re.fullmatch(r"\.[a-zA-Z0-9]{1,12}", suffix):
        suffix = ".audio"
    with tempfile.TemporaryDirectory(dir=root) as directory:
        path = Path(directory) / ("input" + suffix)
        with CancelScope(shield=True):
            await asyncio.to_thread(path.write_bytes, raw)
        yield path.relative_to(root).as_posix()


async def transcribe(
    slot: RemoteSlot,
    fields: dict[str, str | None],
    raw: bytes | None,
    name: str,
    granularities: list[str],
) -> str | dict[str, Any]:
    multipart: list[tuple[str, tuple[str | None, str | bytes]]] = [
        (key, (None, value)) for key, value in fields.items() if value is not None
    ]
    multipart.extend(
        ("timestamp_granularities[]", (None, value)) for value in granularities
    )
    try:
        async with _staged_upload(raw, name) as staged, _inference_client() as client:
            headers = slot.headers()
            if staged is not None:
                headers[STAGED_INPUT_HEADER] = staged
            elif raw is not None:
                multipart.append(("file", (name, raw)))
            response = await client.post(
                slot.origin + "/v1/audio/transcriptions",
                headers=headers,
                files=multipart,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(503, "replica transcription request failed") from exc
    if response.status_code != 200:
        detail = "replica transcription request failed"
        try:
            error = response.json()
            if isinstance(error, dict) and isinstance(error.get("detail"), str):
                detail = error["detail"]
        except ValueError:
            pass
        status = response.status_code if 400 <= response.status_code < 600 else 503
        raise HTTPException(status, detail)
    fmt = (fields["response_format"] or "json").lower()
    if fmt in ("json", "verbose_json"):
        try:
            payload = response.json()
        except ValueError as exc:
            raise HTTPException(503, "invalid replica transcript response") from exc
        if not isinstance(payload, dict):
            raise HTTPException(503, "invalid replica transcript response")
        return payload
    return response.text


async def relay(websocket: WebSocket, slot: RemoteSlot, start: str) -> None:
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed, WebSocketException

    class DirectConnect(connect):
        def process_redirect(self, exc: Exception) -> Exception:
            return exc

    scheme = "wss" if slot.origin.startswith("https:") else "ws"
    url = (
        scheme + ":" + slot.origin.split(":", 1)[1] + "/v1/audio/transcriptions/stream"
    )
    try:
        async with DirectConnect(
            url,
            additional_headers=slot.headers(),
            proxy=None,
            open_timeout=_CONTROL_TIMEOUT,
            close_timeout=_CONTROL_TIMEOUT,
            max_size=config.MAX_UPLOAD_BYTES,
            max_queue=1,
        ) as upstream:
            await upstream.send(start)

            async def to_replica() -> None:
                while True:
                    message = await websocket.receive()
                    if message["type"] == "websocket.disconnect":
                        return
                    frame = message.get("bytes")
                    await upstream.send(frame if frame is not None else message["text"])

            async def to_client() -> None:
                async for message in upstream:
                    if isinstance(message, str):
                        await websocket.send_text(message)
                    else:
                        await websocket.send_bytes(message)

            tasks = {
                asyncio.create_task(to_replica()),
                asyncio.create_task(to_client()),
            }
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
                if upstream.close_code is not None:
                    await websocket.close(code=upstream.close_code)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except WebSocketDisconnect:
        return
    except ConnectionClosed as exc:
        if exc.rcvd is not None:
            await websocket.close(code=int(exc.rcvd.code))
        else:
            raise RuntimeError("replica stream disconnected") from exc
    except (OSError, TimeoutError, WebSocketException) as exc:
        raise RuntimeError("replica stream failed") from exc


_gpu_lock = asyncio.Lock()
_gpu_data: list[GPUStatus] = []
_gpu_sample_at = float("-inf")
_GPU_CACHE_SECONDS = 2.0


async def gpu_status(*, fresh: bool = False) -> list[GPUStatus]:
    global _gpu_sample_at, _gpu_data
    async with _gpu_lock:
        if not fresh and time.monotonic() - _gpu_sample_at < _GPU_CACHE_SECONDS:
            return _gpu_data
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                "nvidia-smi",
                (
                    "--query-gpu=index,uuid,name,memory.used,memory.free,"
                    "memory.total,utilization.gpu"
                ),
                "--format=csv,noheader,nounits",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            output, _ = await asyncio.wait_for(process.communicate(), _CONTROL_TIMEOUT)
            rows = csv.reader(output.decode().splitlines(), skipinitialspace=True)
            _gpu_data = (
                [
                    GPUStatus(
                        index=int(index),
                        name=name,
                        uuid=uuid,
                        memory_used_mib=_metric(used),
                        memory_free_mib=_metric(free),
                        memory_total_mib=_metric(total),
                        utilization_percent=_metric(utilization),
                    )
                    for index, uuid, name, used, free, total, utilization in rows
                ]
                if process.returncode == 0
                else []
            )
        except (OSError, ValueError, TimeoutError):
            _gpu_data = []
        finally:
            if process is not None and process.returncode is None:
                with CancelScope(shield=True):
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    await process.wait()
        _gpu_sample_at = time.monotonic()
        return _gpu_data


def _metric(value: str) -> int | None:
    return int(value) if value.isdecimal() else None
