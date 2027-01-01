from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
import types
import wave
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from talkies.asr_streaming import (
    EVENT_FINAL,
    EVENT_PARTIAL,
    StreamConfig,
    TranscriptEvent,
)

_MODELS_PACKAGE = types.ModuleType("talkies.models")
_MODELS_PACKAGE.__path__ = [
    str(Path(__file__).resolve().parents[1] / "src" / "talkies" / "models")
]
sys.modules.setdefault("talkies.models", _MODELS_PACKAGE)

from talkies.models.base import TranscribeResult


class _FakeStreamSession:
    def __init__(self) -> None:
        self.canceled = False
        self.closed = False
        self.feed_count = 0

    async def feed(self, frame: bytes) -> list[TranscriptEvent]:
        self.feed_count += 1
        return [
            TranscriptEvent(
                event_type=EVENT_PARTIAL,
                revision=self.feed_count,
                text="hello",
                audio_seconds=len(frame) / 32000,
            )
        ]

    async def finalize(self) -> TranscriptEvent:
        return TranscriptEvent(
            event_type=EVENT_FINAL,
            revision=self.feed_count + 1,
            text="hello world",
            audio_seconds=0.01,
            is_final=True,
        )

    async def cancel(self) -> None:
        self.canceled = True

    async def close(self) -> None:
        self.closed = True


class _FakeBackend:
    repo = "example/stream-model"

    def __init__(self) -> None:
        self.sessions: list[_FakeStreamSession] = []
        self.configs: list[StreamConfig] = []
        self.transcribe_calls: list[dict[str, object]] = []
        self.unload_count = 0

    async def start_stream(self, config: StreamConfig) -> _FakeStreamSession:
        session = _FakeStreamSession()
        self.configs.append(config)
        self.sessions.append(session)
        return session

    async def transcribe(
        self,
        audio_path: str,
        *,
        source_lang: str | None,
        target_lang: str | None,
        task: str,
        with_timestamps: bool = False,
    ) -> TranscribeResult:
        self.transcribe_calls.append(
            {
                "audio_path": audio_path,
                "source_lang": source_lang,
                "target_lang": target_lang,
                "task": task,
                "with_timestamps": with_timestamps,
            }
        )
        return TranscribeResult(text="file transcript", language=source_lang)

    async def unload(self) -> None:
        self.unload_count += 1

    def loaded(self) -> bool:
        return self.unload_count == 0

    def last_used_secs_ago(self) -> float:
        return 0.0


class _FakeTTSBackend:
    repo = "example/tts-model"
    sample_rate = 24000

    def default_voice(self) -> str:
        return "voice"

    def voices(self) -> list[str]:
        return ["voice"]

    async def synthesize(self, *args, **kwargs):
        return types.SimpleNamespace(pcm_int16=b"pcm", sample_rate=self.sample_rate)

    async def synthesize_stream(self, *args, **kwargs):
        yield b"chunk-one"
        yield b"chunk-two"

    async def unload(self) -> None:
        return None

    def loaded(self) -> bool:
        return False

    def last_used_secs_ago(self) -> float:
        return 0.0


class _DummySessionManager:
    @asynccontextmanager
    async def run(self):
        yield


class _DummyMCPServer:
    def __init__(self) -> None:
        self.session_manager = _DummySessionManager()

    def streamable_http_app(self):
        async def app(scope, receive, send) -> None:
            await send(
                {
                    "type": "http.response.start",
                    "status": 404,
                    "headers": [],
                }
            )
            await send({"type": "http.response.body", "body": b""})

        return app


@pytest.fixture
def streaming_server(monkeypatch, tmp_path: Path):
    registry_path = tmp_path / "models.json"
    registry_path.write_text(
        json.dumps(
            {
                "models": {
                    "stream-model": {
                        "repo": "example/stream-model",
                        "executor": "vosk",
                    }
                }
            }
        )
    )
    monkeypatch.setenv("TALKIES_MODELS_FILE", str(registry_path))
    monkeypatch.setenv("TALKIES_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TALKIES_STREAM_MAX_CONNECTIONS", "1")

    backend = _FakeBackend()
    models_module = types.ModuleType("talkies.models")
    models_module.__path__ = [
        str(Path(__file__).resolve().parents[1] / "src" / "talkies" / "models")
    ]
    models_module.build_backends = lambda registry, device: {"stream-model": backend}
    models_module.is_asr_backend = lambda candidate: hasattr(candidate, "transcribe")
    models_module.is_streaming_asr_backend = lambda candidate: hasattr(
        candidate,
        "start_stream",
    )
    models_module.is_tts_backend = lambda candidate: False

    mcp_module = types.ModuleType("talkies.mcp_server")
    mcp_module.build_mcp_server = lambda **kwargs: _DummyMCPServer()

    replaced = {
        name: sys.modules.get(name)
        for name in (
            "talkies.config",
            "talkies.downloads",
            "talkies.files",
            "talkies.mcp_server",
            "talkies.models",
            "talkies.model_workers",
            "talkies.replicas",
            "talkies.server",
            "talkies.tts",
        )
    }
    for name in replaced:
        sys.modules.pop(name, None)
    talkies_package = importlib.import_module("talkies")
    package_attributes = {
        name: getattr(talkies_package, name, None)
        for name in (
            "config",
            "downloads",
            "files",
            "mcp_server",
            "models",
            "model_workers",
            "replicas",
            "server",
            "tts",
        )
    }
    for name in package_attributes:
        if hasattr(talkies_package, name):
            delattr(talkies_package, name)
    sys.modules["talkies.models"] = models_module
    sys.modules["talkies.mcp_server"] = mcp_module
    talkies_package.models = models_module
    talkies_package.mcp_server = mcp_module
    model_workers = importlib.import_module("talkies.model_workers")
    monkeypatch.setattr(model_workers, "isolate_models", models_module.build_backends)
    server = importlib.import_module("talkies.server")
    yield server, backend
    for name in replaced:
        sys.modules.pop(name, None)
    for name, module in replaced.items():
        if module is not None:
            sys.modules[name] = module
    for name in package_attributes:
        if hasattr(talkies_package, name):
            delattr(talkies_package, name)
    for name, module in package_attributes.items():
        if module is not None:
            setattr(talkies_package, name, module)


def _start_message(model: str = "stream-model") -> dict[str, Any]:
    return {
        "type": "start",
        "model": model,
        "encoding": "pcm_s16le",
        "sample_rate": 16000,
        "channels": 1,
        "word_timestamps": True,
    }


def test_stream_happy_path_emits_ready_partial_final_and_stats(
    streaming_server,
) -> None:
    server, backend = streaming_server
    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as websocket:
            websocket.send_json(_start_message())
            assert websocket.receive_json()["type"] == "ready"
            websocket.send_bytes(b"\x00\x00" * 160)
            assert websocket.receive_json()["type"] == "partial"
            websocket.send_json({"type": "end"})
            final = websocket.receive_json()
            stats = websocket.receive_json()

    assert final["type"] == "final"
    assert final["text"] == "hello world"
    assert stats == {
        "type": "stats",
        "audio_seconds": 0.01,
        "frames": 1,
        "canceled": False,
    }
    assert backend.configs[0].word_timestamps is True
    assert backend.sessions[0].closed is True


def test_file_transcription_accepts_a_streaming_asr_backend(
    streaming_server,
    monkeypatch,
    tmp_path: Path,
) -> None:
    server, backend = streaming_server
    normalized_wav = tmp_path / "normalized.wav"
    with wave.open(str(normalized_wav), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16_000)
        wav_file.writeframes(b"\x00\x00" * 160)
    monkeypatch.setattr(
        server,
        "to_wav_16k_mono",
        lambda raw, original_name: str(normalized_wav),
    )

    with TestClient(server.app) as client:
        response = client.post(
            "/v1/audio/transcriptions",
            data={"model": "stream-model", "response_format": "json"},
            files={"file": ("audio.wav", b"not-read-by-fake-converter", "audio/wav")},
        )

    assert response.status_code == 200
    assert response.json() == {"text": "file transcript"}
    assert backend.transcribe_calls == [
        {
            "audio_path": str(normalized_wav),
            "source_lang": None,
            "target_lang": None,
            "task": "asr",
            "with_timestamps": False,
        }
    ]
    assert server._active_request_count("stream-model") == 0


def test_model_admission_allows_two_and_rejects_third(streaming_server) -> None:
    server, _ = streaming_server
    server.REGISTRY["stream-model"]["max_concurrency"] = 2

    async def scenario() -> None:
        await server._reserve_model("stream-model")
        await server._reserve_model("stream-model", streaming=True)
        assert server._active_request_count("stream-model") == 2
        assert server._active_stream_count("stream-model") == 1
        with pytest.raises(server.ModelAdmissionError) as raised:
            await server._reserve_model("stream-model")
        assert raised.value.code == "model_capacity"
        assert raised.value.status_code == 429
        await server._release_model("stream-model", streaming=True)
        await server._release_model("stream-model")
        assert server._active_request_count("stream-model") == 0
        assert server._active_stream_count("stream-model") == 0

    asyncio.run(scenario())


def test_model_admission_blocks_sibling_without_eviction(streaming_server) -> None:
    server, _ = streaming_server
    sibling = _FakeBackend()
    server.BACKENDS["sibling"] = sibling
    server.REGISTRY["sibling"] = {
        "repo": sibling.repo,
        "executor": "vosk",
        "max_concurrency": 1,
    }

    async def scenario() -> None:
        await server._reserve_model("stream-model")
        sibling.unload_count = 0
        with pytest.raises(server.ModelAdmissionError) as raised:
            await server._reserve_model("sibling")
        assert raised.value.code == "model_busy"
        assert sibling.unload_count == 0
        await server._release_model("stream-model")

    try:
        asyncio.run(scenario())
    finally:
        server.BACKENDS.pop("sibling", None)
        server.REGISTRY.pop("sibling", None)


def test_parallel_models_share_residency_and_keep_admission_limits(
    streaming_server,
    monkeypatch,
    tmp_path: Path,
) -> None:
    server, primary = streaming_server
    peer = _FakeBackend()
    other = _FakeBackend()
    for model, backend in (("peer", peer), ("other", other)):
        server.BACKENDS[model] = backend
        server.REGISTRY[model] = {
            "repo": backend.repo,
            "executor": "vosk",
            "max_concurrency": 1,
        }
    monkeypatch.setattr(
        server.config, "PARALLEL_MODELS", frozenset({"stream-model", "peer"})
    )
    monkeypatch.setattr(server, "_wav_duration_seconds", lambda path: None)
    normalized_wav = tmp_path / "normalized.wav"
    normalized_wav.write_bytes(b"test audio")
    monkeypatch.setattr(
        server, "to_wav_16k_mono", lambda raw, original_name: str(normalized_wav)
    )

    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as websocket:
            websocket.send_json(_start_message())
            assert websocket.receive_json()["type"] == "ready"
            response = client.post(
                "/v1/audio/transcriptions",
                data={"model": "peer"},
                files={"file": ("audio.wav", b"audio", "audio/wav")},
            )
            assert response.status_code == 200
            assert response.json() == {"text": "file transcript"}
            assert primary.unload_count == 0
            assert peer.unload_count == 0
            assert other.unload_count == 1

            for model, status, detail in (
                ("other", 409, "another model has active inference requests"),
                ("stream-model", 429, "model concurrency limit reached (1)"),
            ):
                response = client.post(
                    "/v1/audio/transcriptions",
                    data={"model": model},
                    files={"file": ("audio.wav", b"audio", "audio/wav")},
                )
                assert response.status_code == status
                assert response.json() == {"detail": detail}
            assert client.post("/v1/unload").status_code == 409
            websocket.send_json({"type": "end"})
            assert websocket.receive_json()["type"] == "final"
            assert websocket.receive_json()["type"] == "stats"

        assert client.delete("/api/ps/peer").status_code == 200
        assert primary.unload_count == 0
        assert peer.unload_count == 1

        response = client.post(
            "/v1/audio/transcriptions",
            data={"model": "other"},
            files={"file": ("audio.wav", b"audio", "audio/wav")},
        )
        assert response.status_code == 200
        assert response.json() == {"text": "file transcript"}
        assert primary.unload_count == 1
        assert peer.unload_count == 1


def test_http_transcription_returns_429_at_model_capacity(
    streaming_server,
) -> None:
    server, backend = streaming_server
    server._active_requests["stream-model"] = 1

    try:
        with TestClient(server.app) as client:
            response = client.post(
                "/v1/audio/transcriptions",
                data={"model": "stream-model", "response_format": "json"},
                files={"file": ("audio.wav", b"audio", "audio/wav")},
            )
    finally:
        server._active_requests.clear()

    assert response.status_code == 429
    assert response.json() == {"detail": "model concurrency limit reached (1)"}
    assert backend.transcribe_calls == []


def test_pipeline_failure_releases_model_capacity(
    streaming_server,
    monkeypatch,
    tmp_path: Path,
) -> None:
    server, backend = streaming_server
    normalized_wav = tmp_path / "normalized.wav"
    normalized_wav.write_bytes(b"not-a-real-wav")
    monkeypatch.setattr(
        server,
        "to_wav_16k_mono",
        lambda raw, original_name: str(normalized_wav),
    )
    monkeypatch.setattr(server, "_wav_duration_seconds", lambda path: None)

    async def fail_transcribe(*args, **kwargs):
        raise RuntimeError("backend failed")

    backend.transcribe = fail_transcribe

    with pytest.raises(RuntimeError, match="backend failed"):
        asyncio.run(
            server.run_transcription_pipeline(
                raw=b"audio",
                original_name="audio.wav",
                model="stream-model",
                language=None,
                response_format="json",
                do_diarize=False,
            )
        )

    assert server._active_request_count("stream-model") == 0


def test_buffered_tts_releases_model_capacity(
    streaming_server,
    monkeypatch,
) -> None:
    server, _ = streaming_server
    backend = _FakeTTSBackend()
    server.BACKENDS["tts-model"] = backend
    server.REGISTRY["tts-model"] = {
        "repo": backend.repo,
        "executor": "kokoro",
        "max_concurrency": 1,
    }
    monkeypatch.setattr(
        server, "is_tts_backend", lambda candidate: candidate is backend
    )

    async def encode_audio(pcm, sample_rate, fmt):
        assert pcm == b"pcm"
        assert sample_rate == 24000
        assert fmt == "wav"
        return b"encoded", "audio/wav"

    monkeypatch.setattr(server.tts_mod, "encode_audio", encode_audio)
    body = server.SpeechRequest(
        model="tts-model",
        input="hello",
        voice="voice",
        response_format="wav",
    )

    try:
        response = asyncio.run(server.speech(body))
    finally:
        server.BACKENDS.pop("tts-model", None)
        server.REGISTRY.pop("tts-model", None)

    assert response.body == b"encoded"
    assert server._active_request_count("tts-model") == 0


def test_speech_config_is_discoverable_and_validated(streaming_server, monkeypatch):
    server, _ = streaming_server
    backend = _FakeTTSBackend()
    model = "qwen/test"
    monkeypatch.setitem(server.BACKENDS, model, backend)
    monkeypatch.setitem(
        server.REGISTRY, model, {"executor": "qwen3_tts", "max_concurrency": 1}
    )
    monkeypatch.setattr(
        server, "is_tts_backend", lambda candidate: candidate is backend
    )
    calls = []

    async def synthesize(*args, **kwargs):
        calls.append(kwargs["sampling"])
        return types.SimpleNamespace(pcm_int16=b"pcm", sample_rate=24000)

    async def encode(*args):
        return b"encoded", "audio/wav"

    monkeypatch.setattr(backend, "synthesize", synthesize)
    monkeypatch.setattr(server.tts_mod, "encode_audio", encode)
    payload = {"model": model, "input": "hello", "response_format": "wav"}
    with TestClient(server.app) as client:
        schema = client.get("/v1/audio/speech/config/qwen/test")
        assert schema.status_code == 200
        assert "top_k" in schema.json()["properties"]
        assert schema.json()["additionalProperties"] is False
        for extra in ({"unknown": 1}, {"top_k": "10"}, {"top_k": 0}):
            response = client.post(
                "/v1/audio/speech", json=payload | {"config": {"extra": extra}}
            )
            assert response.status_code == 422
        duplicate = {"top_k": 10, "config": {"extra": {"top_k": 11}}}
        assert (
            client.post("/v1/audio/speech", json=payload | duplicate).status_code == 422
        )
        good = {"config": {"extra": {"top_k": 12, "do_sample": False}}}
        assert client.post("/v1/audio/speech", json=payload | good).status_code == 200
    assert calls == [{"top_k": 12, "do_sample": False}]


def test_streaming_tts_holds_capacity_until_iterator_finishes(
    streaming_server,
    monkeypatch,
) -> None:
    server, _ = streaming_server
    backend = _FakeTTSBackend()
    server.BACKENDS["tts-model"] = backend
    server.REGISTRY["tts-model"] = {
        "repo": backend.repo,
        "executor": "qwen3_tts",
        "max_concurrency": 1,
    }
    monkeypatch.setattr(
        server, "is_tts_backend", lambda candidate: candidate is backend
    )
    body = server.SpeechRequest(
        model="tts-model",
        input="hello",
        voice="voice",
        response_format="pcm",
    )

    async def scenario() -> bytes:
        response = await server.speech(body)
        assert server._active_request_count("tts-model") == 1
        chunks = [chunk async for chunk in response.body_iterator]
        assert server._active_request_count("tts-model") == 0
        return b"".join(chunks)

    try:
        audio = asyncio.run(scenario())
    finally:
        server.BACKENDS.pop("tts-model", None)
        server.REGISTRY.pop("tts-model", None)

    assert audio == b"chunk-onechunk-two"


def test_stream_suppresses_empty_native_partial(streaming_server) -> None:
    server, backend = streaming_server

    async def empty_feed(_frame: bytes) -> dict[str, object]:
        return {"text": "", "words": [], "eou": False}

    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as websocket:
            websocket.send_json(_start_message())
            assert websocket.receive_json()["type"] == "ready"
            backend.sessions[0].feed = empty_feed
            websocket.send_bytes(b"\x00\x00" * 160)
            websocket.send_json({"type": "end"})
            final = websocket.receive_json()
            stats = websocket.receive_json()

    assert final["type"] == "final"
    assert stats["type"] == "stats"


def test_stream_cancel_releases_session(streaming_server) -> None:
    server, backend = streaming_server
    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as websocket:
            websocket.send_json(_start_message())
            websocket.receive_json()
            websocket.send_json({"type": "cancel"})
            stats = websocket.receive_json()

    assert stats["canceled"] is True
    assert backend.sessions[0].canceled is True
    assert backend.sessions[0].closed is True


def test_stream_rejects_unknown_model_without_leaking_registry(
    streaming_server,
) -> None:
    server, _ = streaming_server
    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as websocket:
            websocket.send_json(_start_message("missing-model"))
            error = websocket.receive_json()

    assert error == {
        "type": "error",
        "code": "unknown_model",
        "detail": "requested model is not configured",
    }


def test_stream_rejects_model_marked_file_only(streaming_server) -> None:
    server, backend = streaming_server
    server.REGISTRY["stream-model"]["streaming"] = False

    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as websocket:
            websocket.send_json(_start_message())
            error = websocket.receive_json()

    assert error["code"] == "streaming_not_supported"
    assert backend.sessions == []


def test_stream_rejects_oversized_frame(streaming_server) -> None:
    server, backend = streaming_server
    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as websocket:
            websocket.send_json(_start_message())
            websocket.receive_json()
            websocket.send_bytes(b"\x00\x00" * 32769)
            error = websocket.receive_json()

    assert error["code"] == "frame_too_large"
    assert backend.sessions[0].canceled is True


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("not-json", "invalid_json"),
        ('{"type":"start","type":"end"}', "duplicate_field"),
        (
            '{"type":"start","model":"stream-model","encoding":"pcm_s16le",'
            '"sample_rate":16000,"channels":1,"is_admin":true}',
            "unknown_field",
        ),
        (
            '{"type":"start","model":"../../etc/passwd","encoding":"pcm_s16le",'
            '"sample_rate":16000,"channels":1}',
            "invalid_model",
        ),
        ('{"type":"' + "x" * 4096 + '"}', "message_too_large"),
    ],
)
def test_stream_rejects_hostile_start_messages(
    streaming_server,
    message,
    code,
) -> None:
    server, backend = streaming_server
    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as websocket:
            websocket.send_text(message)
            error = websocket.receive_json()

    assert error["code"] == code
    assert backend.sessions == []


@pytest.mark.parametrize(
    ("frame", "code"),
    [
        (b"", "empty_audio"),
        (b"\x00", "unaligned_audio"),
    ],
)
def test_stream_rejects_invalid_pcm_frames(
    streaming_server,
    frame,
    code,
) -> None:
    server, backend = streaming_server
    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as websocket:
            websocket.send_json(_start_message())
            websocket.receive_json()
            websocket.send_bytes(frame)
            error = websocket.receive_json()

    assert error["code"] == code
    assert backend.sessions[0].canceled is True


def test_connection_limit_and_unload_conflict(streaming_server) -> None:
    server, _ = streaming_server
    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as first:
            first.send_json(_start_message())
            first.receive_json()
            response = client.delete("/api/ps/stream-model")
            assert response.status_code == 409
            assert client.post("/v1/unload").status_code == 409

            with client.websocket_connect("/v1/audio/transcriptions/stream") as second:
                second.send_json(_start_message())
                error = second.receive_json()
            assert error["code"] == "connection_limit"

            first.send_json({"type": "cancel"})
            first.receive_json()


def test_manual_unload_releases_model(streaming_server) -> None:
    server, backend = streaming_server
    with TestClient(server.app) as client:
        response = client.delete("/api/ps/stream-model")
    assert response.status_code == 200
    assert backend.unload_count == 1


def test_bulk_unload_and_legacy_alias(streaming_server) -> None:
    server, backend = streaming_server
    with TestClient(server.app) as client:
        response = client.post("/v1/unload")
        assert response.status_code == 200
        assert response.json() == {"unloaded": ["stream-model"]}
        assert client.post("/unload").json() == {"unloaded": []}
    assert backend.unload_count == 1


def test_stream_worker_exits_before_unload_returns(streaming_server) -> None:
    server, backend = streaming_server
    worker = server.WorkerBackend(backend, _FakeBackend)
    server.BACKENDS["stream-model"] = worker

    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as websocket:
            websocket.send_json(_start_message())
            assert websocket.receive_json()["type"] == "ready"
            process = worker._process._process
            assert process is not None
            pid = process.pid
            assert pid is not None and pid != os.getpid()
            assert client.post("/v1/unload").status_code == 409
            websocket.send_json({"type": "end"})
            assert websocket.receive_json()["type"] == "final"
            assert websocket.receive_json()["type"] == "stats"
        assert client.post("/v1/unload").json() == {"unloaded": ["stream-model"]}
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_pcm_worker_stream_is_released(streaming_server) -> None:
    server, _ = streaming_server
    backend = _FakeTTSBackend()
    worker = server.WorkerBackend(backend, _FakeTTSBackend)
    server.BACKENDS["stream-model"] = worker
    server.is_tts_backend = lambda candidate: hasattr(candidate, "synthesize")

    with TestClient(server.app) as client:
        response = client.post(
            "/v1/audio/speech",
            json={
                "model": "stream-model",
                "input": "test",
                "voice": "voice",
                "response_format": "pcm",
            },
        )
        assert response.status_code == 200, response.text
        assert response.content == b"chunk-onechunk-two"
        process = worker._process._process
        assert process is not None
        pid = process.pid
        assert pid is not None
        assert client.post("/v1/unload").status_code == 200
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_two_websockets_are_admitted_and_third_is_rejected(
    streaming_server,
) -> None:
    server, _ = streaming_server
    server.REGISTRY["stream-model"]["max_concurrency"] = 2
    server.config.STREAM_MAX_CONNECTIONS = 3

    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as first:
            first.send_json(_start_message())
            assert first.receive_json()["type"] == "ready"
            with client.websocket_connect("/v1/audio/transcriptions/stream") as second:
                second.send_json(_start_message())
                assert second.receive_json()["type"] == "ready"
                with client.websocket_connect(
                    "/v1/audio/transcriptions/stream"
                ) as third:
                    third.send_json(_start_message())
                    error = third.receive_json()
                assert error == {
                    "type": "error",
                    "code": "connection_limit",
                    "detail": "model concurrency limit reached (2)",
                }
                second.send_json({"type": "cancel"})
                second.receive_json()
            first.send_json({"type": "cancel"})
            first.receive_json()

    assert server._active_request_count("stream-model") == 0


def test_main_bounds_uvicorn_websocket_ingress(
    streaming_server,
    monkeypatch,
) -> None:
    server, _ = streaming_server
    run_calls: list[dict[str, Any]] = []
    uvicorn_module = types.ModuleType("uvicorn")
    uvicorn_module.run = lambda app, **kwargs: run_calls.append(kwargs)
    monkeypatch.setitem(sys.modules, "uvicorn", uvicorn_module)
    monkeypatch.setattr(server, "configure_logging", lambda *_: None)

    assert server.main() == 0
    assert run_calls == [
        {
            "host": "0.0.0.0",
            "port": 8000,
            "log_config": None,
            "workers": None,
            "ws_max_size": server.config.STREAM_MAX_FRAME_BYTES,
            "ws_max_queue": 1,
        }
    ]


def _configure_replica(server, monkeypatch):
    monkeypatch.setattr(server.config, "INSTANCE_ID", "worker-a")
    monkeypatch.setattr(server.config, "CLUSTER_TOKEN", "internal-test-token")
    return {"X-Talkies-Cluster-Token": "internal-test-token"}


def test_reservations_compete_atomically_and_can_expire(streaming_server, monkeypatch):
    server, _ = streaming_server
    _configure_replica(server, monkeypatch)

    async def race() -> None:
        request = server.ReservationRequest(model="stream-model", kind="stream")
        token = server.config.CLUSTER_TOKEN
        results = await asyncio.gather(
            *(server.reserve_replica(request, token) for _ in range(12)),
            return_exceptions=True,
        )
        accepted = [result for result in results if isinstance(result, dict)]
        rejected = [result for result in results if not isinstance(result, dict)]
        assert len(accepted) == 1
        assert all(result.status_code == 429 for result in rejected)
        lease = accepted[0]["reservation"]
        with pytest.raises(server.ModelAdmissionError, match="connection limit"):
            await server._reserve_model("stream-model", streaming=True)
        with pytest.raises(server.ModelAdmissionError, match="invalid or expired"):
            await server._claim_model("stream-model", "speech", lease)
        await server._claim_model("stream-model", "stream", lease)
        with pytest.raises(server.ModelAdmissionError, match="invalid or expired"):
            await server._claim_model("stream-model", "stream", lease)
        await server.cancel_replica(token, lease)
        assert server._active_stream_count("stream-model") == 1
        await server._release_model("stream-model", streaming=True)
        expiring = await server.reserve_replica(request, token)
        past = server.time.monotonic() - 1
        server._reservations[expiring["reservation"]] = server.replicas.Reservation(
            "stream-model", "stream", past
        )
        await server._reserve_model("stream-model", streaming=True)
        await server._release_model("stream-model", streaming=True)

    asyncio.run(race())


def test_pending_replica_slot_blocks_unload_and_status_shows_counts(
    streaming_server, monkeypatch
):
    server, _ = streaming_server
    headers = _configure_replica(server, monkeypatch)
    with TestClient(server.app) as client:
        endpoint = "/internal/replicas/reservations"
        body = {"model": "stream-model", "kind": "transcription"}
        assert client.post(endpoint, json=body).status_code == 403
        acquired = client.post(endpoint, json=body, headers=headers)
        assert acquired.status_code == 201
        token = acquired.json()["reservation"]
        status = client.get("/api/ps").json()
        assert status["instances"][0]["replica_id"] == "worker-a"
        assert status["models"][0]["pending_reservations"] == 1
        assert status["models"][0]["active_requests"] == 0
        assert client.delete("/api/ps/stream-model").status_code == 409
        assert client.post("/v1/unload").status_code == 409
        assert (
            client.delete(
                endpoint, headers={**headers, "X-Talkies-Reservation": token}
            ).status_code
            == 204
        )
        assert client.delete("/api/ps/stream-model").json() == {
            "unloaded": "stream-model"
        }


def test_targeted_unload_does_not_unload_local_model(streaming_server, monkeypatch):
    server, backend = streaming_server
    _configure_replica(server, monkeypatch)
    monkeypatch.setattr(server.config, "REPLICAS", {"worker-b": "http://worker-b"})

    async def unload(origin, model, peer_id):
        assert (origin, model, peer_id) == (
            "http://worker-b",
            "stream-model",
            "worker-b",
        )
        return server.JSONResponse({"unloaded": model})

    monkeypatch.setattr(server.replicas, "peer_unload", unload)
    with TestClient(server.app) as client:
        response = client.delete(
            "/api/ps/stream-model", params={"replica_id": "worker-b"}
        )
        assert response.json() == {"unloaded": "stream-model"}
        assert backend.unload_count == 0


def test_transcription_overflow_uses_the_replica_only_when_local_capacity_is_full(
    streaming_server, monkeypatch
):
    server, _ = streaming_server
    _configure_replica(server, monkeypatch)
    calls = []

    @asynccontextmanager
    async def remote_slot(model, kind):
        assert (model, kind) == ("stream-model", "transcription")
        yield object()

    async def remote_transcribe(slot, fields, raw, original_name, granularities):
        calls.append(fields)
        assert raw is None and original_name == "staged.wav"
        assert granularities == ["word"]
        return {"text": "replica"}

    monkeypatch.setattr(server.replicas, "remote_slot", remote_slot)
    monkeypatch.setattr(server.replicas, "transcribe", remote_transcribe)

    async def run() -> None:
        await server._reserve_model("stream-model")
        try:
            result = await server.run_transcription_pipeline(
                raw=None,
                original_name="staged.wav",
                source_path="staged.wav",
                model="stream-model",
                language="en",
                response_format="json",
                do_diarize=False,
                granularities=["word"],
            )
            assert result == {"text": "replica"}
            assert calls[0]["file_path"] == "staged.wav"
        finally:
            await server._release_model("stream-model")

    asyncio.run(run())


def test_cancelled_eviction_stays_under_admission_lock(streaming_server, monkeypatch):
    server, backend = streaming_server

    async def exercise():
        entered = asyncio.Event()
        finish = asyncio.Event()

        async def unload():
            entered.set()
            await finish.wait()
            backend.unload_count += 1

        monkeypatch.setattr(backend, "unload", unload)
        monkeypatch.setitem(server.REGISTRY, "tts-model", {"max_concurrency": 1})
        monkeypatch.setitem(server.BACKENDS, "tts-model", _FakeTTSBackend())
        cancelled = asyncio.create_task(server._reserve_model("tts-model"))
        await entered.wait()
        cancelled.cancel()
        next_request = asyncio.create_task(server._reserve_model("stream-model"))
        await asyncio.sleep(0)
        assert not next_request.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        await next_request
        assert server._active_request_count("tts-model") == 0
        assert server._active_request_count("stream-model") == 1
        await server._release_model("stream-model")

    asyncio.run(exercise())


def test_supervisor_token_rejects_stale_unload(streaming_server):
    server, _ = streaming_server
    endpoint = "/api/ps/stream-model"
    with TestClient(server.app) as client:
        before = client.get("/api/ps").json()
        prior = before["models"][0]["idle_token"]
        assert before["resource_contract_version"] == 1
        assert before["models"][0]["evictable"] and prior

        with client.websocket_connect("/v1/audio/transcriptions/stream") as socket:
            socket.send_json({
                "type": "start", "model": "stream-model", "encoding": "pcm_s16le",
                "sample_rate": 16000, "channels": 1,
            })
            assert socket.receive_json()["type"] == "ready"
            busy = client.get("/api/ps").json()["models"][0]
            assert busy["idle_token"] is None and not busy["evictable"]
            assert client.delete(endpoint, params={"idle_token": prior}).status_code == 409
            socket.send_json({"type": "end"})
            assert socket.receive_json()["type"] == "final"
            assert socket.receive_json()["type"] == "stats"

        assert client.delete(endpoint, params={"idle_token": prior}).status_code == 409
        fresh = client.get("/api/ps").json()["models"][0]
        assert fresh["idle_token"] != prior
        assert client.delete(endpoint, params={"idle_token": fresh["idle_token"]}).status_code == 200


def test_scheduler_tries_warm_peer_before_evicting_local_worker(
    streaming_server, monkeypatch,
):
    server, backend = streaming_server
    monkeypatch.setattr(server.config, "REPLICAS", {"worker-b": "http://worker-b"})
    placement = {
        "model": "stream-model",
        "device": "cpu",
        "ram": {"resident_mib": 100, "peak_mib": 150},
    }
    settings = server.scheduler.SchedulerConfig.model_validate({
        "ram_budget_mib": 200,
        "instances": {"stream-model": placement, "idle-model": placement},
    })
    other = _FakeBackend()
    monkeypatch.setattr(server.config, "SCHEDULER", settings)
    monkeypatch.setattr(server, "BACKENDS", {"stream-model": backend, "idle-model": other})
    monkeypatch.setitem(server.REGISTRY, "idle-model", server.REGISTRY["stream-model"])
    monkeypatch.setattr(server.scheduler, "ram_available_mib", lambda: 1024)
    slot = server.replicas.RemoteSlot("worker-b", "http://worker-b", "reservation")

    async def reserve_remote(model, kind, **settings):
        assert (model, kind) == ("stream-model", "stream")
        assert settings == {"warm_only": True, "model_slug": "stream-model", "device": "cpu"}
        assert other.unload_count == 0
        return slot

    async def relay(websocket, selected, raw):
        assert selected == slot
        await websocket.send_json({"type": "ready", "model": "stream-model"})
        assert json.loads(raw)["model"] == "stream-model"

    async def cancel_remote(selected):
        assert selected == slot

    monkeypatch.setattr(server.replicas, "reserve_remote", reserve_remote)
    monkeypatch.setattr(server.replicas, "relay", relay)
    monkeypatch.setattr(server.replicas, "cancel_remote", cancel_remote)
    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as socket:
            socket.send_json({
                "type": "start", "model": "stream-model", "encoding": "pcm_s16le",
                "sample_rate": 16000, "channels": 1,
            })
            assert socket.receive_json()["type"] == "ready"
    assert other.unload_count == 0


@pytest.mark.parametrize("has_idle_worker", [True, False])
def test_auto_vram_recovers_only_with_an_idle_cuda_worker(
    streaming_server, monkeypatch, caplog, has_idle_worker,
):
    server, _ = streaming_server

    class TrialBackend(_FakeBackend):
        loaded_model = False
        attempts = 0

        def loaded(self):
            return self.loaded_model

        async def get_model(self):
            self.attempts += 1
            if self.attempts == 1:
                raise server.CudaOutOfMemoryError("CUDA ran out of memory loading the model")
            self.loaded_model = True

        async def unload(self):
            self.loaded_model = False
            await super().unload()

    victim = _FakeBackend()
    trial = TrialBackend()
    memory = {"resident_mib": 100, "peak_mib": 200}
    settings = server.scheduler.SchedulerConfig.model_validate({
        "ram_budget_mib": 1024, "ram_headroom_mib": 128, "vram_budget_mib": 2048,
        "instances": {
            "stream-model": {"model": "trial", "device": "cuda", "ram": memory, "auto_vram": True},
            **({"victim": {"model": "victim", "device": "cuda", "ram": memory, "vram": memory}}
               if has_idle_worker else {}),
        },
    })
    monkeypatch.setattr(server.config, "SCHEDULER", settings)
    monkeypatch.setattr(server, "BACKENDS", {"stream-model": trial, **({"victim": victim} if has_idle_worker else {})})
    monkeypatch.setitem(server.REGISTRY, "victim", server.REGISTRY["stream-model"])
    monkeypatch.setattr(server.scheduler, "ram_available_mib", lambda: 1024)
    monkeypatch.setattr(server.scheduler, "hard_ram_limit_mib", lambda: 2048)

    async def gpu_status(**_):
        return [server.replicas.GPUStatus(
            index=0, uuid="GPU-abc", name="test", memory_used_mib=512,
            memory_free_mib=2048, memory_total_mib=2560, utilization_percent=0,
        )]

    monkeypatch.setattr(server.replicas, "gpu_status", gpu_status)
    caplog.set_level("INFO", logger="talkies.server")
    with TestClient(server.app) as client:
        with client.websocket_connect("/v1/audio/transcriptions/stream") as socket:
            socket.send_json({
                "type": "start", "model": "stream-model", "encoding": "pcm_s16le",
                "sample_rate": 16000, "channels": 1,
            })
            event = socket.receive_json()
            if has_idle_worker:
                assert event["type"] == "ready"
                assert trial.attempts == 2 and victim.unload_count == 1
                assert client.get("/api/ps").json()["models"][0]["auto_vram"]
                socket.send_json({"type": "end"})
                assert socket.receive_json()["type"] == "final"
                assert socket.receive_json()["type"] == "stats"
            else:
                assert event["code"] == "auto_vram_out_of_memory"
                assert trial.attempts == 1 and not trial.loaded()
                assert client.get("/api/ps").json()["models"] == []
    assert any(getattr(record, "event", "") == "scheduler_cuda_capacity" for record in caplog.records)
