from __future__ import annotations

import asyncio
import gzip
import json
import logging
import sys
import types
import wave
from array import array
from pathlib import Path
from typing import Any

import pytest

# Import the module under test without executing the eager backend factory in
# talkies.models.__init__.py. The dev image excludes the ML stack it imports.
_MODELS_PACKAGE = types.ModuleType("talkies.models")
_MODELS_PACKAGE.__path__ = [
    str(Path(__file__).resolve().parents[1] / "src" / "talkies" / "models")
]
sys.modules["talkies.models"] = _MODELS_PACKAGE

from talkies.asr_streaming import (  # noqa: E402
    EVENT_ENDPOINT,
    EVENT_FINAL,
    EVENT_PARTIAL,
    StreamConfig,
    StreamingProtocolError,
)
from talkies.models import tinyasr  # noqa: E402
from talkies.models.tinyasr import (  # noqa: E402
    _CAPI,
    TinyASRBackend,
    join_words,
    pcm16_to_float,
    segments_from_words,
)

SAMPLE_RATE = 16_000
PCM16_BYTES = 2
SECOND_OF_SILENCE = b"\x00\x00" * SAMPLE_RATE
MODEL_ID = "tinyasr-test"
BACKEND_LOGGER = f"talkies.tinyasr.{MODEL_ID}"
MODELS_HANDLE = 1001
LANGUAGE_ID_HANDLE = 2001
FIRST_SESSION_HANDLE = 3001
FILE_HANDLE = 4001
ASR_BYTES = b"recognizer pack"
VAD_BYTES = b"silero vad"
PARAGRAPH_BYTES = b"tinypar"
LANGUAGE_ID_BYTES = b"tinylid"
DETECT_BAD_ARGUMENTS = -1
NO_SPEECH = 0
DETECTED = 1


def _word(text: str, start: float, end: float, join: bool = False) -> dict[str, Any]:
    word: dict[str, Any] = {"text": text, "start": start, "end": end}
    if join:
        word["join"] = True
    return word


def _json(*items: dict[str, Any]) -> bytes:
    return json.dumps(list(items)).encode("utf-8")


def _silence(samples: int) -> bytes:
    return b"\x00" * (samples * PCM16_BYTES)


class _FakeLibrary:
    """Stands in for libtinyasr.so: records calls and returns scripted output."""

    def __init__(self) -> None:
        self.languages = ["en", "ru", "uk"]
        self.load_error = b""
        self.paragraph_ok = True
        self.language_id_vad_status = 0
        self.session_error = b""
        self.file_error = b""
        self.loaded: list[tuple[bytes, bytes]] = []
        self.paragraphs: list[bytes] = []
        self.language_id_loads: list[bytes] = []
        self.freed_models: list[int] = []
        self.freed_language_ids: list[int] = []
        self.sessions: list[bytes] = []
        self.freed_sessions: list[int] = []
        self.pushes: list[int] = []
        self.push_outputs: list[bytes | None] = []
        self.finish_output: bytes | None = b"[]"
        self.detect_calls: list[tuple[int, bytes]] = []
        self.detect_results: list[tuple[int, bytes]] = []
        self.files: list[bytes] = []
        self.file_pushes: list[int] = []
        self.file_ready: list[bytes] = []
        self.file_outputs: list[list[bytes]] = []
        self.file_finish_outputs: list[bytes] = []
        self.freed_files: list[int] = []

    def tinyasr_load(self, asr, asr_len, vad, vad_len, error, error_len):
        if self.load_error:
            error.value = self.load_error
            return None
        self.loaded.append((asr[:asr_len], vad[:vad_len]))
        return MODELS_HANDLE

    def tinyasr_set_para(self, models, para, para_len, error, error_len):
        if not self.paragraph_ok:
            error.value = b"bad tinypar"
            return 0
        self.paragraphs.append(para[:para_len])
        return 1

    def tinyasr_free(self, models):
        self.freed_models.append(models)

    def tinyasr_lang_count(self, models):
        return len(self.languages)

    def tinyasr_lang(self, models, index):
        return self.languages[index].encode("utf-8")

    def tinylid_load(self, weights, length):
        self.language_id_loads.append(weights[:length])
        return LANGUAGE_ID_HANDLE

    def tinylid_set_vad(self, language_id, vad, length):
        return self.language_id_vad_status

    def tinylid_free(self, language_id):
        self.freed_language_ids.append(language_id)

    def tinylid_detect(self, language_id, audio, count, candidates, out, size, p):
        self.detect_calls.append((count, candidates))
        status, language = self.detect_results.pop(0)
        if status == DETECTED:
            out.value = language
        return status

    def tinyasr_session_new(self, models, lang, clock, beam, low_cpu, error, size):
        if self.session_error:
            error.value = self.session_error
            return None
        self.sessions.append(lang)
        return FIRST_SESSION_HANDLE + len(self.sessions) - 1

    def tinyasr_session_push(self, session, samples, count):
        self.pushes.append(count)
        if self.push_outputs:
            return self.push_outputs.pop(0)
        return b"[]"

    def tinyasr_session_finish(self, session):
        return self.finish_output

    def tinyasr_session_free(self, session):
        self.freed_sessions.append(session)

    def tinyasr_file_new(self, models, lang, beam, error, size):
        if self.file_error:
            error.value = self.file_error
            return None
        self.files.append(lang)
        return FILE_HANDLE

    def tinyasr_file_push(self, handle, samples, count):
        self.file_pushes.append(count)
        if self.file_outputs:
            self.file_ready.extend(self.file_outputs.pop(0))

    def tinyasr_file_finish(self, handle):
        self.file_ready.extend(self.file_finish_outputs)

    def tinyasr_file_next(self, handle):
        if self.file_ready:
            return self.file_ready.pop(0)
        return None

    def tinyasr_file_free(self, handle):
        self.freed_files.append(handle)


class _FakeCAPI:
    def __init__(self, lib: _FakeLibrary, version: int = tinyasr.API_VERSION) -> None:
        self.lib = lib
        self.version = version


@pytest.fixture
def lib(monkeypatch: pytest.MonkeyPatch) -> _FakeLibrary:
    fake = _FakeLibrary()
    monkeypatch.setattr(_CAPI, "_instance", _FakeCAPI(fake))
    return fake


def _write_gzip(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(payload))


def _snapshot(
    root: Path,
    packs: tuple[str, ...] = ("en-ru-uk",),
    vad: bool = True,
    paragraphs: bool = True,
    language_id: bool = True,
) -> Path:
    (root / "models").mkdir(parents=True, exist_ok=True)
    for pack in packs:
        _write_gzip(root / "models" / f"{pack}.tzf.gz", ASR_BYTES)
    if vad:
        _write_gzip(root / tinyasr.VAD_FILE, VAD_BYTES)
    if paragraphs:
        _write_gzip(root / tinyasr.PARAGRAPH_FILE, PARAGRAPH_BYTES)
    if language_id:
        _write_gzip(root / tinyasr.LANGUAGE_ID_FILE, LANGUAGE_ID_BYTES)
    return root


def _backend(
    root: Path,
    default_lang: str = "auto",
    max_frame_bytes: int = len(SECOND_OF_SILENCE),
) -> TinyASRBackend:
    return TinyASRBackend(
        model_id=MODEL_ID,
        repo="TelegramMessenger/TinyASR",
        model_path=root,
        device="cpu",
        max_frame_bytes=max_frame_bytes,
        default_lang=default_lang,
    )


def _config(
    language: str | None = None,
    interim_results: bool = True,
    word_timestamps: bool = False,
) -> StreamConfig:
    return StreamConfig(
        model=MODEL_ID,
        language=language,
        interim_results=interim_results,
        word_timestamps=word_timestamps,
    )


def _wav(
    path: Path,
    seconds: float,
    channels: int = 1,
    rate: int = SAMPLE_RATE,
) -> str:
    frames = int(seconds * rate)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(PCM16_BYTES)
        wav_file.setframerate(rate)
        wav_file.writeframes(_silence(frames * channels))
    return str(path)


def _transcribe(
    backend: TinyASRBackend,
    path: str,
    language: str | None,
    with_timestamps: bool = True,
    task: str = "asr",
) -> Any:
    return asyncio.run(
        backend.transcribe(
            path,
            source_lang=language,
            target_lang=None,
            task=task,
            with_timestamps=with_timestamps,
        )
    )


def _fallback_reasons(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.reason
        for record in caplog.records
        if record.name == BACKEND_LOGGER and record.levelno == logging.WARNING
    ]


def test_load_decompresses_files_in_memory_and_reads_languages(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    backend = _backend(_snapshot(tmp_path))

    loaded = asyncio.run(backend.get_model())

    assert lib.loaded == [(ASR_BYTES, VAD_BYTES)]
    assert lib.paragraphs == [PARAGRAPH_BYTES]
    assert lib.language_id_loads == [LANGUAGE_ID_BYTES]
    assert loaded.models == MODELS_HANDLE
    assert loaded.language_id == LANGUAGE_ID_HANDLE
    assert loaded.languages == ("en", "ru", "uk")
    assert backend.loaded()
    assert sorted(path.name for path in (tmp_path / "models").iterdir()) == [
        "en-ru-uk.tzf.gz",
        "silero_vad.onnx.gz",
        "tinylid.bin.gz",
        "tinypar.tpar.gz",
    ]


def test_load_skips_missing_optional_models(lib: _FakeLibrary, tmp_path: Path) -> None:
    backend = _backend(_snapshot(tmp_path, paragraphs=False, language_id=False))

    loaded = asyncio.run(backend.get_model())

    assert lib.paragraphs == []
    assert lib.language_id_loads == []
    assert loaded.language_id is None


def test_load_runs_once_for_concurrent_callers(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    backend = _backend(_snapshot(tmp_path))

    async def scenario() -> None:
        await asyncio.gather(*(backend.get_model() for _ in range(3)))

    asyncio.run(scenario())

    assert len(lib.loaded) == 1


def test_load_refuses_another_api_version(
    lib: _FakeLibrary,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_CAPI, "_instance", _FakeCAPI(lib, version=9))
    backend = _backend(_snapshot(tmp_path))

    with pytest.raises(RuntimeError, match="API version 9.*needs 10"):
        asyncio.run(backend.get_model())

    assert lib.loaded == []
    assert not backend.loaded()


@pytest.mark.parametrize("packs", [(), ("en-ru-uk", "fr-de")])
def test_load_needs_exactly_one_pack(
    lib: _FakeLibrary,
    tmp_path: Path,
    packs: tuple[str, ...],
) -> None:
    backend = _backend(_snapshot(tmp_path, packs=packs))

    with pytest.raises(FileNotFoundError, match=f"found {len(packs)}"):
        asyncio.run(backend.get_model())


def test_load_needs_silero_vad(lib: _FakeLibrary, tmp_path: Path) -> None:
    backend = _backend(_snapshot(tmp_path, vad=False))

    with pytest.raises(FileNotFoundError, match="silero_vad.onnx.gz"):
        asyncio.run(backend.get_model())


def test_load_failure_carries_the_library_error(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    lib.load_error = b"model file version 9, expected 10"
    backend = _backend(_snapshot(tmp_path))

    with pytest.raises(RuntimeError, match="model file version 9, expected 10"):
        asyncio.run(backend.get_model())

    assert not backend.loaded()


def test_failed_paragraph_model_frees_the_loaded_models(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    lib.paragraph_ok = False
    backend = _backend(_snapshot(tmp_path))

    with pytest.raises(RuntimeError, match="bad tinypar"):
        asyncio.run(backend.get_model())

    assert lib.freed_models == [MODELS_HANDLE]
    assert not backend.loaded()


def test_rejected_language_id_vad_frees_both_models(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    lib.language_id_vad_status = DETECT_BAD_ARGUMENTS
    backend = _backend(_snapshot(tmp_path))

    with pytest.raises(RuntimeError, match="tinylid_set_vad"):
        asyncio.run(backend.get_model())

    assert lib.freed_language_ids == [LANGUAGE_ID_HANDLE]
    assert lib.freed_models == [MODELS_HANDLE]


@pytest.mark.parametrize(
    ("languages", "requested", "expected"),
    [
        (["en", "ru", "uk"], "ru", "ru"),
        (["en", "ru", "uk"], "RU", "ru"),
        (["en", "ru", "uk"], "auto", None),
        (["en", "ru", "uk"], None, None),
        (["en", "ru", "uk"], "", None),
        (["bg", "sr", "sr_latn"], "sr-Latn", "sr_latn"),
        (["nl", "no-Bokmål", "no-Nynorsk"], "nb", "no-Bokmål"),
        (["nl", "no-Bokmål", "no-Nynorsk"], "NN", "no-Nynorsk"),
        (["en", "uz-Latn", "uz-Cyrl"], "uz", "uz"),
        (["am"], "auto", "am"),
        (["am"], None, "am"),
    ],
)
def test_resolve_language(
    lib: _FakeLibrary,
    tmp_path: Path,
    languages: list[str],
    requested: str | None,
    expected: str | None,
) -> None:
    lib.languages = languages
    backend = _backend(_snapshot(tmp_path))
    loaded = asyncio.run(backend.get_model())

    assert backend.resolve_language(requested, loaded) == expected


def test_resolve_language_uses_the_registry_default(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    backend = _backend(_snapshot(tmp_path), default_lang="uk")
    loaded = asyncio.run(backend.get_model())

    assert backend.resolve_language(None, loaded) == "uk"
    assert backend.resolve_language("en", loaded) == "en"


@pytest.mark.parametrize("requested", ["de", "u", "en-ru"])
def test_resolve_language_rejects_languages_the_pack_lacks(
    lib: _FakeLibrary,
    tmp_path: Path,
    requested: str,
) -> None:
    backend = _backend(_snapshot(tmp_path))
    loaded = asyncio.run(backend.get_model())

    with pytest.raises(ValueError, match="it has en, ru, uk"):
        backend.resolve_language(requested, loaded)


def test_stream_maps_partials_commits_and_finish(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    partial = {
        "type": "partial",
        "open": [_word("Hello", 0.1, 0.4)],
        "tail": [_word("world", 0.5, 0.8)],
    }
    commit = {
        "type": "commit",
        "words": [_word("Hello", 0.1, 0.4), _word("world.", 0.5, 0.8)],
    }
    lib.push_outputs = [
        _json(partial),
        _json(partial),
        _json(commit, {"type": "eou", "at": 0.9, "p": 0.97}),
    ]
    lib.finish_output = _json({"type": "commit", "words": [_word("Bye.", 1, 1.2)]})
    backend = _backend(_snapshot(tmp_path))

    async def scenario() -> list[Any]:
        session = await backend.start_stream(_config(language="ru"))
        events = []
        for _ in range(3):
            events.extend(await session.feed(_silence(160)))
        events.append(await session.finalize())
        return events

    events = asyncio.run(scenario())

    assert lib.sessions == [b"ru"]
    assert [(e.event_type, e.revision, e.text) for e in events] == [
        (EVENT_PARTIAL, 1, "Hello world"),
        (EVENT_ENDPOINT, 2, "Hello world."),
        (EVENT_FINAL, 3, "Bye."),
    ]
    assert events[-1].is_final
    assert all(event.words == [] for event in events)
    assert events[-1].audio_seconds == pytest.approx(480 / SAMPLE_RATE)
    assert lib.freed_sessions == [FIRST_SESSION_HANDLE]
    assert backend._active_work == 0


def test_stream_words_keep_times_and_drop_paragraph_breaks(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    lib.push_outputs = [
        _json(
            {
                "type": "commit",
                "words": [
                    _word("One.", 0.0, 0.3),
                    _word("\n\n", 0.3, 0.3, join=True),
                    _word("Two.", 0.4, 0.6),
                ],
            }
        )
    ]
    backend = _backend(_snapshot(tmp_path))

    async def scenario() -> Any:
        session = await backend.start_stream(
            _config(language="en", word_timestamps=True)
        )
        events = await session.feed(_silence(1))
        await session.close()
        return events[0]

    event = asyncio.run(scenario())

    assert event.text == "One.\n\nTwo."
    assert event.words == [
        {"word": "One.", "start": 0.0, "end": 0.3},
        {"word": "Two.", "start": 0.4, "end": 0.6},
    ]


def test_stream_without_interim_results_keeps_endpoints(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    lib.push_outputs = [
        _json({"type": "partial", "open": [_word("Hi", 0, 0.2)], "tail": []}),
        _json({"type": "commit", "words": [_word("Hi.", 0, 0.2)]}),
    ]
    backend = _backend(_snapshot(tmp_path))

    async def scenario() -> list[Any]:
        session = await backend.start_stream(
            _config(language="en", interim_results=False)
        )
        events = await session.feed(_silence(1))
        events += await session.feed(_silence(1))
        await session.close()
        return events

    events = asyncio.run(scenario())

    assert [event.event_type for event in events] == [EVENT_ENDPOINT]


def test_stream_rejects_a_language_the_pack_lacks(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    backend = _backend(_snapshot(tmp_path))

    with pytest.raises(StreamingProtocolError) as error:
        asyncio.run(backend.start_stream(_config(language="de")))

    assert error.value.code == "invalid_language"
    assert lib.sessions == []
    assert backend._active_work == 0


def test_stream_open_failure_releases_the_work_slot(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    lib.session_error = b"no such language"
    backend = _backend(_snapshot(tmp_path))

    with pytest.raises(RuntimeError, match="no such language"):
        asyncio.run(backend.start_stream(_config(language="en")))

    assert backend._active_work == 0


def test_stream_cleanup_runs_once(lib: _FakeLibrary, tmp_path: Path) -> None:
    lib.finish_output = _json({"type": "commit", "words": [_word("Done.", 0, 1)]})
    backend = _backend(_snapshot(tmp_path))

    async def scenario() -> tuple[Any, Any]:
        session = await backend.start_stream(_config(language="en"))
        first = await session.finalize()
        second = await session.finalize()
        await session.close()
        await session.cancel()
        with pytest.raises(RuntimeError, match="closed"):
            await session.feed(_silence(1))
        return first, second

    first, second = asyncio.run(scenario())

    assert first is second
    assert lib.freed_sessions == [FIRST_SESSION_HANDLE]
    assert backend._active_work == 0


@pytest.mark.parametrize(
    ("frame", "code"),
    [
        (b"", "empty_audio"),
        (b"\x00", "unaligned_audio"),
        (_silence(4), "frame_too_large"),
    ],
)
def test_stream_validates_frames(
    lib: _FakeLibrary,
    tmp_path: Path,
    frame: bytes,
    code: str,
) -> None:
    backend = _backend(_snapshot(tmp_path), max_frame_bytes=len(_silence(2)))

    async def scenario() -> None:
        session = await backend.start_stream(_config(language="en"))
        try:
            await session.feed(frame)
        finally:
            await session.close()

    with pytest.raises(StreamingProtocolError) as error:
        asyncio.run(scenario())

    assert error.value.code == code
    assert lib.pushes == []


def test_stream_rejects_malformed_library_output(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    lib.push_outputs = [b"{not json", b'{"type": "commit"}']
    backend = _backend(_snapshot(tmp_path))

    async def scenario() -> None:
        session = await backend.start_stream(_config(language="en"))
        try:
            with pytest.raises(RuntimeError, match="malformed"):
                await session.feed(_silence(1))
            with pytest.raises(RuntimeError, match="not a list"):
                await session.feed(_silence(1))
        finally:
            await session.close()

    asyncio.run(scenario())


def test_active_stream_blocks_unload_then_unload_frees_everything(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    backend = _backend(_snapshot(tmp_path))

    async def scenario() -> None:
        session = await backend.start_stream(_config(language="en"))
        with pytest.raises(RuntimeError, match="1 transcription"):
            await backend.unload()
        assert backend.loaded()
        await session.close()
        await backend.unload()

    asyncio.run(scenario())

    assert not backend.loaded()
    assert lib.freed_language_ids == [LANGUAGE_ID_HANDLE]
    assert lib.freed_models == [MODELS_HANDLE]


def test_auto_stream_retries_detection_each_second_then_replays_the_buffer(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    lib.detect_results = [(NO_SPEECH, b""), (DETECTED, b"uk")]
    lib.push_outputs = [_json({"type": "commit", "words": [_word("Так.", 0, 1)]})]
    backend = _backend(_snapshot(tmp_path))

    async def scenario() -> tuple[Any, list[list[Any]]]:
        session = await backend.start_stream(_config())
        batches = [await session.feed(SECOND_OF_SILENCE) for _ in range(5)]
        await session.close()
        return session, batches

    session, batches = asyncio.run(scenario())

    assert [count for count, _ in lib.detect_calls] == [
        3 * SAMPLE_RATE,
        4 * SAMPLE_RATE,
    ]
    assert lib.detect_calls[0][1] == b"en,ru,uk"
    assert session.language == "uk"
    assert lib.sessions == [b"uk"]
    assert lib.pushes == [4 * SAMPLE_RATE, SAMPLE_RATE]
    assert [len(batch) for batch in batches] == [0, 0, 0, 1, 0]
    assert batches[3][0].text == "Так."


def test_auto_stream_falls_back_to_the_first_language_at_ten_seconds(
    lib: _FakeLibrary,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    lib.detect_results = [(NO_SPEECH, b"")] * 8
    backend = _backend(_snapshot(tmp_path))
    almost_a_second = SAMPLE_RATE - 320

    async def scenario() -> None:
        session = await backend.start_stream(_config())
        for _ in range(9):
            await session.feed(SECOND_OF_SILENCE)
        await session.feed(_silence(almost_a_second))
        assert lib.sessions == []
        await session.feed(_silence(SAMPLE_RATE - almost_a_second))
        await session.close()

    with caplog.at_level(logging.WARNING, logger=BACKEND_LOGGER):
        asyncio.run(scenario())

    assert len(lib.detect_calls) == 8
    assert lib.sessions == [b"en"]
    assert lib.pushes == [10 * SAMPLE_RATE]
    assert _fallback_reasons(caplog) == ["no_speech_detected"]


def test_auto_stream_shorter_than_the_detection_window_detects_at_end(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    lib.detect_results = [(DETECTED, b"ru")]
    lib.finish_output = _json({"type": "commit", "words": [_word("Да.", 0, 0.5)]})
    backend = _backend(_snapshot(tmp_path))

    async def scenario() -> Any:
        session = await backend.start_stream(_config())
        assert await session.feed(SECOND_OF_SILENCE) == []
        return await session.finalize()

    final = asyncio.run(scenario())

    assert [count for count, _ in lib.detect_calls] == [SAMPLE_RATE]
    assert lib.sessions == [b"ru"]
    assert lib.pushes == [SAMPLE_RATE]
    assert final.text == "Да."
    assert final.revision == 1


def test_auto_stream_without_audio_skips_detection(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    backend = _backend(_snapshot(tmp_path))

    async def scenario() -> Any:
        session = await backend.start_stream(_config())
        return await session.finalize()

    final = asyncio.run(scenario())

    assert lib.detect_calls == []
    assert lib.sessions == [b"en"]
    assert lib.pushes == []
    assert final.text == ""


def test_detection_error_status_is_raised(lib: _FakeLibrary, tmp_path: Path) -> None:
    lib.detect_results = [(DETECT_BAD_ARGUMENTS, b"")]
    backend = _backend(_snapshot(tmp_path))
    loaded = asyncio.run(backend.get_model())

    with pytest.raises(RuntimeError, match="tinylid_detect"):
        backend.detect_language(loaded, array("f", [0.0]))


def test_unicode_language_codes_reach_the_library_as_utf8(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    bokmal = "no-Bokmål".encode("utf-8")
    lib.languages = ["nl", "no-Bokmål"]
    lib.detect_results = [(DETECTED, bokmal)]
    backend = _backend(_snapshot(tmp_path))

    async def scenario() -> None:
        session = await backend.start_stream(_config())
        await session.feed(SECOND_OF_SILENCE)
        await session.finalize()

    asyncio.run(scenario())

    assert lib.detect_calls[0][1] == b"nl," + bokmal
    assert lib.sessions == [bokmal]


def test_file_pass_pushes_chunks_and_joins_every_piece(
    lib: _FakeLibrary,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tinyasr, "FILE_CHUNK_SECONDS", 0.5)
    lib.file_outputs = [
        [_json(_word("First", 0.0, 0.3), _word("line.", 0.3, 0.5))],
        [_json(_word("\n\n", 0.5, 0.5, join=True), _word("你", 1.4, 1.5))],
        [],
    ]
    lib.file_finish_outputs = [_json(_word("好", 1.5, 1.6, join=True))]
    backend = _backend(_snapshot(tmp_path), default_lang="ru")

    result = _transcribe(backend, _wav(tmp_path / "clip.wav", 1.2), language="en")

    assert lib.files == [b"en"]
    assert lib.file_pushes == [8000, 8000, 3200]
    assert result.text == "First line.\n\n你好"
    assert result.language == "en"
    assert result.supports_timestamps
    assert [word["word"] for word in result.words] == ["First", "line.", "你", "好"]
    assert [(s["id"], s["text"], s["start"], s["end"]) for s in result.segments] == [
        (0, "First line.", 0.0, 0.5),
        (1, "你好", 1.4, 1.6),
    ]
    assert lib.freed_files == [FILE_HANDLE]
    assert backend._active_work == 0


def test_file_pass_without_timestamps_returns_text_only(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    lib.file_finish_outputs = [_json(_word("Hi.", 0, 0.2))]
    backend = _backend(_snapshot(tmp_path))

    result = _transcribe(
        backend,
        _wav(tmp_path / "clip.wav", 0.1),
        language="en",
        with_timestamps=False,
    )

    assert result.text == "Hi."
    assert result.words == []
    assert result.segments == []


def test_auto_file_detects_on_the_head_then_rewinds(
    lib: _FakeLibrary,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tinyasr, "FILE_DETECT_SECONDS", 0.5)
    lib.detect_results = [(DETECTED, b"uk")]
    backend = _backend(_snapshot(tmp_path))

    result = _transcribe(backend, _wav(tmp_path / "clip.wav", 2.0), language="auto")

    assert [count for count, _ in lib.detect_calls] == [SAMPLE_RATE // 2]
    assert lib.files == [b"uk"]
    assert sum(lib.file_pushes) == 2 * SAMPLE_RATE
    assert result.language == "uk"


def test_auto_file_without_speech_uses_the_first_language(
    lib: _FakeLibrary,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    lib.detect_results = [(NO_SPEECH, b"")]
    backend = _backend(_snapshot(tmp_path))

    with caplog.at_level(logging.WARNING, logger=BACKEND_LOGGER):
        result = _transcribe(backend, _wav(tmp_path / "clip.wav", 0.2), language=None)

    assert result.language == "en"
    assert lib.files == [b"en"]
    assert _fallback_reasons(caplog) == ["no_speech_detected"]


def test_auto_file_without_language_id_uses_the_first_language(
    lib: _FakeLibrary,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    backend = _backend(_snapshot(tmp_path, language_id=False))

    with caplog.at_level(logging.WARNING, logger=BACKEND_LOGGER):
        result = _transcribe(backend, _wav(tmp_path / "clip.wav", 0.2), language=None)

    assert result.language == "en"
    assert lib.detect_calls == []
    assert _fallback_reasons(caplog) == ["language_id_not_downloaded"]


def test_empty_file_gives_empty_text(lib: _FakeLibrary, tmp_path: Path) -> None:
    backend = _backend(_snapshot(tmp_path))

    result = _transcribe(backend, _wav(tmp_path / "clip.wav", 0), language="en")

    assert result.text == ""
    assert result.words == []
    assert lib.file_pushes == []


@pytest.mark.parametrize(("channels", "rate"), [(2, SAMPLE_RATE), (1, 44_100)])
def test_file_pass_requires_normalized_audio(
    lib: _FakeLibrary,
    tmp_path: Path,
    channels: int,
    rate: int,
) -> None:
    backend = _backend(_snapshot(tmp_path))
    path = _wav(tmp_path / "clip.wav", 0.1, channels=channels, rate=rate)

    with pytest.raises(RuntimeError, match="16 kHz mono"):
        _transcribe(backend, path, language="en")

    assert backend._active_work == 0


def test_file_pass_rejects_other_tasks_and_unknown_languages(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    backend = _backend(_snapshot(tmp_path))
    path = _wav(tmp_path / "clip.wav", 0.1)

    with pytest.raises(ValueError, match="task='asr' only"):
        _transcribe(backend, path, language="en", task="translate")
    with pytest.raises(ValueError, match="does not recognize language 'de'"):
        _transcribe(backend, path, language="de")

    assert lib.files == []


def test_file_open_failure_releases_the_work_slot(
    lib: _FakeLibrary,
    tmp_path: Path,
) -> None:
    lib.file_error = b"no such language"
    backend = _backend(_snapshot(tmp_path))

    with pytest.raises(RuntimeError, match="no such language"):
        _transcribe(backend, _wav(tmp_path / "clip.wav", 0.1), language="en")

    assert backend._active_work == 0


@pytest.mark.parametrize(
    ("words", "text"),
    [
        ([], ""),
        ([_word("a", 0, 1)], "a"),
        ([_word("a", 0, 1), _word("b", 1, 2)], "a b"),
        ([_word("你", 0, 1), _word("好", 1, 2, join=True)], "你好"),
        (
            [_word("a.", 0, 1), _word("\n", 1, 1, join=True), _word("b", 1, 2)],
            "a.\nb",
        ),
    ],
)
def test_join_words(words: list[dict[str, Any]], text: str) -> None:
    assert join_words(words) == text


def test_segments_cut_at_long_pauses_and_breaks() -> None:
    words = [
        _word("a", 0.0, 0.2),
        _word("b", 0.6, 0.8),
        _word("c", 1.4, 1.6),
        _word("\n\n", 1.6, 1.6, join=True),
        _word("d", 1.7, 1.9),
    ]

    segments = segments_from_words(words)

    assert [(s["text"], s["start"], s["end"]) for s in segments] == [
        ("a b", 0.0, 0.8),
        ("c", 1.4, 1.6),
        ("d", 1.7, 1.9),
    ]


def test_pcm16_to_float_keeps_the_signed_range() -> None:
    pcm = array("h", [-32768, 0, 16384, 32767]).tobytes()

    assert list(pcm16_to_float(pcm)) == pytest.approx([-1.0, 0.0, 0.5, 32767 / 32768])
