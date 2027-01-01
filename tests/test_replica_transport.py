"""Loopback-only test of two Talkies processes with lightweight model stubs."""

from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import time
import types
import wave
from contextlib import ExitStack
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx
import uvicorn
from websockets.sync.client import connect

_API_TOKEN = "transport-test-api-token"
_CLUSTER_TOKEN = "transport-test-cluster-token"
_MODEL = "stream-model"
_STREAM = "/v1/audio/transcriptions/stream"


def _start_message() -> dict:
    return {
        "type": "start",
        "model": _MODEL,
        "encoding": "pcm_s16le",
        "sample_rate": 16000,
        "channels": 1,
    }


def _serve(fd: int) -> None:
    from test_server_streaming import _DummyMCPServer, _FakeBackend, _FakeTTSBackend

    from talkies.models.base import TranscribeResult

    class Backend(_FakeBackend):
        resident = False

        def loaded(self) -> bool:
            return self.resident

        async def unload(self) -> None:
            self.resident = False
            await super().unload()

        async def start_stream(self, config):
            self.resident = True
            return await super().start_stream(config)

        async def transcribe(self, *args, **kwargs):
            self.resident = True
            return TranscribeResult(text=os.environ["TALKIES_INSTANCE_ID"])

    models = sys.modules["talkies.models"]
    models.build_backends = lambda registry, device: {
        _MODEL: Backend(),
        "voice-model": _FakeTTSBackend(),
    }
    models.is_asr_backend = lambda backend: hasattr(backend, "transcribe")
    models.is_tts_backend = lambda backend: hasattr(backend, "synthesize")
    models.is_streaming_asr_backend = lambda backend: hasattr(backend, "start_stream")

    mcp = types.ModuleType("talkies.mcp_server")
    mcp.build_mcp_server = lambda **kwargs: _DummyMCPServer()
    sys.modules[mcp.__name__] = mcp

    from talkies import model_workers

    model_workers.isolate_models = models.build_backends
    from talkies import server

    def stage_audio(data, name):
        with NamedTemporaryFile(delete=False) as handle:
            handle.write(data)
            return handle.name

    server.to_wav_16k_mono = stage_audio
    uvicorn.run(server.app, fd=fd, log_level="warning")


def _wav() -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b"\x00\x00" * 160)
    return output.getvalue()


def _listen() -> socket.socket:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    return listener


def _stop(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _start(stack, listener, environment, logfile) -> str:
    port = listener.getsockname()[1]
    with logfile.open("wb") as log:
        process = subprocess.Popen(
            [sys.executable, __file__, str(listener.fileno())],
            env={**os.environ, **environment},
            pass_fds=(listener.fileno(),),
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    stack.callback(_stop, process)
    listener.close()
    origin = f"http://127.0.0.1:{port}"
    until = time.monotonic() + 10
    while time.monotonic() < until and process.poll() is None:
        try:
            if httpx.get(origin + "/healthz", timeout=0.25, trust_env=False).is_success:
                return origin
        except httpx.RequestError:
            pass
        time.sleep(0.05)
    raise AssertionError(logfile.read_text())


def test_replica_asr_upload_and_websocket_share_the_admission_limit(tmp_path):
    registry = tmp_path / "models.json"
    registry.write_text(
        json.dumps(
            {
                "models": {
                    _MODEL: {"repo": "example/model", "executor": "vosk"},
                    "voice-model": {"repo": "example/voice", "executor": "kokoro"},
                }
            }
        )
    )
    common = {
        "TALKIES_MODELS_FILE": str(registry),
        "TALKIES_DEVICE": "cpu",
        "TALKIES_DATA_DIR": str(tmp_path),
        "TALKIES_AUTH_TOKEN": _API_TOKEN,
        "TALKIES_CLUSTER_TOKEN": _CLUSTER_TOKEN,
        "TALKIES_REPLICA_SHARED_DATA": "1",
        "TALKIES_REPLICAS": "",
        "TALKIES_STREAM_MAX_CONNECTIONS": "1",
        "TALKIES_MODEL_MAX_CONCURRENCY": "1",
        "TALKIES_PRELOAD": "",
    }
    headers = {"Authorization": f"Bearer {_API_TOKEN}"}
    with ExitStack() as stack:
        replica = _start(
            stack,
            _listen(),
            {**common, "TALKIES_INSTANCE_ID": "replica"},
            tmp_path / "replica.log",
        )
        master = _start(
            stack,
            _listen(),
            {
                **common,
                "TALKIES_INSTANCE_ID": "master",
                "TALKIES_REPLICAS": json.dumps({"replica": replica}),
            },
            tmp_path / "master.log",
        )
        client = stack.enter_context(
            httpx.Client(base_url=master, headers=headers, trust_env=False)
        )
        url = master.replace("http://", "ws://", 1) + _STREAM
        with connect(url, additional_headers=headers, proxy=None) as local:
            local.send(json.dumps(_start_message()))
            ready = json.loads(local.recv(timeout=5))
            assert ready["type"] == "ready", (
                ready,
                (tmp_path / "master.log").read_text(),
            )
            upload = client.post(
                "/v1/audio/transcriptions",
                data={"model": _MODEL},
                files={"file": ("sample.wav", _wav(), "audio/wav")},
            )
            assert upload.status_code == 200 and upload.json() == {"text": "replica"}
            assert not list((tmp_path / "replica-inputs").iterdir())
            with client.stream(
                "POST",
                "/v1/audio/speech",
                json={
                    "model": "voice-model",
                    "input": "test speech",
                    "response_format": "pcm",
                },
            ) as speech:
                assert (
                    speech.status_code == 200
                    and speech.headers["x-sample-rate"] == "24000"
                )
                assert b"".join(speech.iter_bytes()) == b"chunk-onechunk-two"

            with connect(url, additional_headers=headers, proxy=None) as remote:
                remote.send(json.dumps(_start_message()))
                assert json.loads(remote.recv(timeout=5))["type"] == "ready"
                status = client.get("/api/ps").json()
                assert {
                    row["replica_id"]: row["active_streams"] for row in status["models"]
                } == {
                    "master": 1,
                    "replica": 1,
                }
                assert (
                    client.delete(
                        f"/api/ps/{_MODEL}", params={"replica_id": "replica"}
                    ).status_code
                    == 409
                )
                remote.send(bytes(320))
                assert json.loads(remote.recv(timeout=5))["type"] == "partial"
                remote.send('{"type":"end"}')
                assert json.loads(remote.recv(timeout=5))["type"] == "final"
                assert json.loads(remote.recv(timeout=5))["type"] == "stats"
            assert (
                client.delete(
                    f"/api/ps/{_MODEL}", params={"replica_id": "replica"}
                ).status_code
                == 200
            )
            assert client.delete(f"/api/ps/{_MODEL}").status_code == 409


if __name__ == "__main__":
    _serve(int(sys.argv[1]))
