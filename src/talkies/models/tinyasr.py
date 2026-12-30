"""TinyASR backend: a ctypes wrapper around libtinyasr.so.

Drives TelegramMessenger/TinyASR language packs through the C API of
dkaraush/tinyasr (Apache-2.0), built from a pinned commit into
``/opt/tinyasr/lib/libtinyasr.so`` by both Dockerfiles. It runs on CPU only.

A registry entry downloads one recognizer pack (``models/<pack>.tzf.gz``)
plus Silero VAD, and optionally the paragraph model (``tinypar``) and the
spoken language identifier (``tinylid``). The files ship gzipped; the backend
decompresses them in memory and hands the bytes to the library, which copies
them, so nothing is written next to the snapshot.

TinyASR recognizes exactly one language per session and never guesses it.
``auto`` (or no language) on a multilingual pack asks ``tinylid`` which of the
pack's languages is spoken: over the first minute of a file, or once a live
stream has buffered a few seconds of audio. Live partials start after that
detection; pass a language to skip it.

Live sessions map TinyASR events onto the Talkies protocol: ``partial`` (the
open sentence) becomes ``partial``, each ``commit`` (a finished sentence)
becomes ``endpoint``, and the words committed by ``finish`` become ``final``.
File transcription runs TinyASR's full-context pass, which is slower than live
decoding and more accurate.
"""

from __future__ import annotations

import asyncio
import ctypes
import gc
import gzip
import json
import logging
import sys
import threading
import time
import wave
from array import array
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..asr_streaming import (
    EVENT_ENDPOINT,
    EVENT_FINAL,
    EVENT_PARTIAL,
    StreamConfig,
    StreamingProtocolError,
    TranscriptEvent,
    validate_pcm_frame,
)
from .base import TranscribeResult

LIB_PATH = "/opt/tinyasr/lib/libtinyasr.so"
# The C API and model file version libtinyasr.so must report; packs from
# another version fail to load, so a mismatch is refused up front.
API_VERSION = 10

PACK_PATTERN = "models/*.tzf.gz"
VAD_FILE = "models/silero_vad.onnx.gz"
PARAGRAPH_FILE = "models/tinypar.tpar.gz"
LANGUAGE_ID_FILE = "models/tinylid.bin.gz"

LANGUAGE_AUTO = "auto"
# Codes the Talkies stream start message cannot carry, mapped to the pack's
# own spelling. Lookups are case-insensitive, as in the library.
LANGUAGE_ALIASES = {
    "sr-latn": "sr_latn",
    "nb": "no-Bokmål",
    "nn": "no-Nynorsk",
    "apc": "ar-Levantine",
}

SAMPLE_RATE = 16_000
_PCM16_SAMPLE_BYTES = 2
_PCM16_SCALE = 32_768.0
_FLOAT_BYTES = 4
_ERROR_BYTES = 512
_LANGUAGE_BYTES = 32
# 0 selects the library default: beam 4 for full-context passes.
_DEFAULT_BEAM = 0
_LOW_CPU_OFF = 0
_DETECTED = 1

# A live stream on "auto" buffers this much audio before asking tinylid, and
# falls back to the pack's first language when no speech is heard by the cap.
STREAM_DETECT_SECONDS = 3.0
STREAM_DETECT_MAX_SECONDS = 10.0
# tinylid hears at most the first 30 s of speech; a minute of a file covers
# leading silence or music.
FILE_DETECT_SECONDS = 60.0
FILE_CHUNK_SECONDS = 30.0

_EVENT_COMMIT = "commit"
_EVENT_PARTIAL = "partial"
# Words that tinypar inserts at line and paragraph breaks.
_PARAGRAPH_BREAK = "\n"
# Same pause the parakeet_cpp backend uses to cut segments.
_SEGMENT_GAP_SECONDS = 0.5

_FALLBACK_NO_SPEECH = "no_speech_detected"
_FALLBACK_NO_LANGUAGE_ID = "language_id_not_downloaded"


class _CAPI:
    """Lazy singleton: bind libtinyasr.so once per process."""

    _instance: _CAPI | None = None

    def __init__(self, lib_path: str) -> None:
        self.lib = ctypes.CDLL(lib_path)
        lib = self.lib
        void_p = ctypes.c_void_p
        char_p = ctypes.c_char_p
        size_t = ctypes.c_size_t
        u32 = ctypes.c_uint32
        floats = ctypes.POINTER(ctypes.c_float)
        signatures: dict[str, tuple[Any, list[Any]]] = {
            "tinyasr_version": (u32, []),
            "tinyasr_load": (void_p, [char_p, size_t, char_p, size_t, char_p, size_t]),
            "tinyasr_set_para": (
                ctypes.c_int,
                [void_p, char_p, size_t, char_p, size_t],
            ),
            "tinyasr_free": (None, [void_p]),
            "tinyasr_lang_count": (u32, [void_p]),
            "tinyasr_lang": (char_p, [void_p, u32]),
            "tinyasr_session_new": (
                void_p,
                [void_p, char_p, void_p, u32, ctypes.c_int, char_p, size_t],
            ),
            "tinyasr_session_push": (char_p, [void_p, floats, size_t]),
            "tinyasr_session_finish": (char_p, [void_p]),
            "tinyasr_session_free": (None, [void_p]),
            "tinyasr_file_new": (void_p, [void_p, char_p, u32, char_p, size_t]),
            "tinyasr_file_push": (None, [void_p, floats, size_t]),
            "tinyasr_file_finish": (None, [void_p]),
            "tinyasr_file_next": (char_p, [void_p]),
            "tinyasr_file_free": (None, [void_p]),
            "tinylid_load": (void_p, [char_p, size_t]),
            "tinylid_set_vad": (ctypes.c_int32, [void_p, char_p, size_t]),
            "tinylid_free": (None, [void_p]),
            "tinylid_detect": (
                ctypes.c_int32,
                [void_p, floats, size_t, char_p, char_p, size_t, ctypes.c_void_p],
            ),
        }
        for name, (restype, argtypes) in signatures.items():
            function = getattr(lib, name)
            function.restype = restype
            function.argtypes = argtypes
        self.version = int(lib.tinyasr_version())

    @classmethod
    def get(cls) -> _CAPI:
        if cls._instance is None:
            cls._instance = cls(LIB_PATH)
        return cls._instance


@dataclass(frozen=True)
class _LoadedModels:
    models: int
    language_id: int | None
    languages: tuple[str, ...]


class TinyASRBackend:
    """One loaded TinyASR pack shared by file passes and live sessions."""

    def __init__(
        self,
        model_id: str,
        repo: str,
        model_path: Path,
        device: str,
        max_frame_bytes: int,
        default_lang: str = LANGUAGE_AUTO,
    ) -> None:
        self.model_id = model_id
        self.repo = repo
        self.model_path = model_path
        self._device = device  # TinyASR runs on CPU only
        self._max_frame_bytes = max_frame_bytes
        self._default_lang = (default_lang or LANGUAGE_AUTO).strip() or LANGUAGE_AUTO
        self._loaded: _LoadedModels | None = None
        self._load_lock = asyncio.Lock()
        # tinylid is shared by every session; one detection runs at a time.
        self._detect_lock = threading.Lock()
        self._active_work = 0
        self._last_used: float | None = None
        self._log = logging.getLogger(f"talkies.tinyasr.{model_id}")

    def loaded(self) -> bool:
        return self._loaded is not None

    def last_used_secs_ago(self) -> float | None:
        if self._last_used is None:
            return None
        return time.monotonic() - self._last_used

    async def get_model(self) -> _LoadedModels:
        if self._loaded is not None:
            return self._loaded
        async with self._load_lock:
            if self._loaded is not None:
                return self._loaded
            self._log.info("loading TinyASR pack", extra={"repo": self.repo})
            self._loaded = await asyncio.to_thread(self._load_sync)
            self._log.info(
                "loaded TinyASR pack",
                extra={
                    "repo": self.repo,
                    "languages": list(self._loaded.languages),
                    "language_id": self._loaded.language_id is not None,
                },
            )
            return self._loaded

    def _load_sync(self) -> _LoadedModels:
        capi = _CAPI.get()
        if capi.version != API_VERSION:
            raise RuntimeError(
                f"libtinyasr.so reports API version {capi.version}; "
                f"this backend needs {API_VERSION}"
            )
        recognizer = _read_gzip(self._pack_path())
        vad = _read_gzip(self._required_file(VAD_FILE))
        error = ctypes.create_string_buffer(_ERROR_BYTES)
        models = capi.lib.tinyasr_load(
            recognizer, len(recognizer), vad, len(vad), error, _ERROR_BYTES
        )
        if not models:
            raise RuntimeError(f"tinyasr_load failed: {_error_text(error)}")
        try:
            self._load_paragraphs(capi, models)
            language_id = self._load_language_id(capi, vad)
        except BaseException:
            capi.lib.tinyasr_free(models)
            raise
        count = capi.lib.tinyasr_lang_count(models)
        languages = tuple(
            capi.lib.tinyasr_lang(models, index).decode("utf-8")
            for index in range(count)
        )
        return _LoadedModels(models, language_id, languages)

    def _pack_path(self) -> Path:
        packs = sorted(self.model_path.glob(PACK_PATTERN))
        if len(packs) != 1:
            raise FileNotFoundError(
                f"expected one TinyASR pack matching {PACK_PATTERN} under "
                f"{self.model_path}, found {len(packs)}"
            )
        return packs[0]

    def _required_file(self, relative: str) -> Path:
        path = self.model_path / relative
        if not path.is_file():
            raise FileNotFoundError(f"TinyASR file missing at {path}")
        return path

    def _load_paragraphs(self, capi: _CAPI, models: int) -> None:
        path = self.model_path / PARAGRAPH_FILE
        if not path.is_file():
            return
        paragraphs = _read_gzip(path)
        error = ctypes.create_string_buffer(_ERROR_BYTES)
        if not capi.lib.tinyasr_set_para(
            models, paragraphs, len(paragraphs), error, _ERROR_BYTES
        ):
            raise RuntimeError(f"tinyasr_set_para failed: {_error_text(error)}")

    def _load_language_id(self, capi: _CAPI, vad: bytes) -> int | None:
        path = self.model_path / LANGUAGE_ID_FILE
        if not path.is_file():
            return None
        weights = _read_gzip(path)
        language_id = capi.lib.tinylid_load(weights, len(weights))
        if not language_id:
            raise RuntimeError(f"tinylid_load failed for {path}")
        if capi.lib.tinylid_set_vad(language_id, vad, len(vad)) != 0:
            capi.lib.tinylid_free(language_id)
            raise RuntimeError("tinylid_set_vad rejected the Silero VAD file")
        return int(language_id)

    async def unload(self) -> None:
        async with self._load_lock:
            if self._loaded is None:
                return
            if self._active_work:
                raise RuntimeError(
                    f"cannot unload {self.model_id!r} while "
                    f"{self._active_work} transcription(s) are active"
                )
            loaded = self._loaded
            self._loaded = None
            self._last_used = None
        await asyncio.to_thread(_free_models, loaded)
        gc.collect()
        self._log.info("unloaded TinyASR pack", extra={"repo": self.repo})

    def resolve_language(
        self, requested: str | None, loaded: _LoadedModels
    ) -> str | None:
        """Return the pack's code for ``requested``, or None to detect it.

        Raises ValueError for a language the pack does not have.
        """
        wanted = (requested or self._default_lang).strip() or LANGUAGE_AUTO
        if wanted.lower() == LANGUAGE_AUTO:
            if len(loaded.languages) == 1:
                return loaded.languages[0]
            return None
        wanted = LANGUAGE_ALIASES.get(wanted.lower(), wanted)
        by_lower = {code.lower(): code for code in loaded.languages}
        if wanted.lower() in by_lower:
            return by_lower[wanted.lower()]
        # A plain language the pack has variants of ("uz", "ar"): the library
        # takes it and picks its first variant.
        prefix = f"{wanted.lower()}-"
        if any(code.lower().startswith(prefix) for code in loaded.languages):
            return wanted
        raise ValueError(
            f"model {self.model_id!r} does not recognize language {requested!r}; "
            f"it has {', '.join(loaded.languages)}"
        )

    def detect_language(
        self, loaded: _LoadedModels, samples: array[float]
    ) -> str | None:
        """Pick one of the pack's languages from 16 kHz float audio.

        Returns None when tinylid hears no speech yet. Without a downloaded
        tinylid it returns the pack's first language.
        """
        if loaded.language_id is None:
            return self.fallback_language(loaded, _FALLBACK_NO_LANGUAGE_ID)
        if not samples:
            return None
        candidates = ",".join(loaded.languages).encode("utf-8")
        detected = ctypes.create_string_buffer(_LANGUAGE_BYTES)
        buffer = _float_buffer(samples)
        with self._detect_lock:
            status = _CAPI.get().lib.tinylid_detect(
                loaded.language_id,
                buffer,
                len(samples),
                candidates,
                detected,
                _LANGUAGE_BYTES,
                None,
            )
        if status < 0:
            raise RuntimeError("tinylid_detect rejected its arguments")
        if status != _DETECTED:
            return None
        language = detected.value.decode("utf-8")
        self._log.debug("detected language", extra={"language": language})
        return language

    def fallback_language(self, loaded: _LoadedModels, reason: str) -> str:
        self._log.warning(
            "language not detected, using the pack's first language",
            extra={"language": loaded.languages[0], "reason": reason},
        )
        return loaded.languages[0]

    async def start_stream(self, config: StreamConfig) -> TinyASRStreamingSession:
        loaded = await self.get_model()
        try:
            language = self.resolve_language(config.language, loaded)
        except ValueError as err:
            raise StreamingProtocolError("invalid_language", str(err)) from err
        self._begin_work()
        try:
            session = TinyASRStreamingSession(
                backend=self,
                loaded=loaded,
                config=config,
                language=language,
                max_frame_bytes=self._max_frame_bytes,
                release=self._end_work_async,
            )
            if language is not None:
                await session.open()
        except BaseException:
            self._end_work()
            raise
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
        del target_lang
        if task and task != "asr":
            raise ValueError(f"TinyASR supports task='asr' only; got task={task!r}")
        loaded = await self.get_model()
        language = self.resolve_language(source_lang, loaded)
        self._begin_work()
        try:
            return await asyncio.to_thread(
                self._transcribe_sync, loaded, audio_path, language, with_timestamps
            )
        finally:
            self._end_work()

    def _transcribe_sync(
        self,
        loaded: _LoadedModels,
        audio_path: str,
        language: str | None,
        with_timestamps: bool,
    ) -> TranscribeResult:
        capi = _CAPI.get()
        with wave.open(audio_path, "rb") as wav_file:
            _require_normalized(wav_file)
            if language is None:
                head = _read_samples(wav_file, int(FILE_DETECT_SECONDS * SAMPLE_RATE))
                language = self.detect_language(loaded, head) or self.fallback_language(
                    loaded, _FALLBACK_NO_SPEECH
                )
                wav_file.rewind()
            error = ctypes.create_string_buffer(_ERROR_BYTES)
            handle = capi.lib.tinyasr_file_new(
                loaded.models,
                language.encode("utf-8"),
                _DEFAULT_BEAM,
                error,
                _ERROR_BYTES,
            )
            if not handle:
                raise RuntimeError(f"tinyasr_file_new failed: {_error_text(error)}")
            words: list[dict[str, Any]] = []
            try:
                chunk_samples = int(FILE_CHUNK_SECONDS * SAMPLE_RATE)
                while samples := _read_samples(wav_file, chunk_samples):
                    capi.lib.tinyasr_file_push(
                        handle, _float_buffer(samples), len(samples)
                    )
                    words.extend(_drain_file(capi, handle))
                capi.lib.tinyasr_file_finish(handle)
                words.extend(_drain_file(capi, handle))
            finally:
                capi.lib.tinyasr_file_free(handle)
        self._last_used = time.monotonic()
        spoken = _spoken_words(words)
        return TranscribeResult(
            text=join_words(words).strip(),
            segments=segments_from_words(words) if with_timestamps else [],
            words=spoken if with_timestamps else [],
            language=language,
            duration=None,
            supports_timestamps=bool(spoken),
        )

    def _begin_work(self) -> None:
        self._active_work += 1
        self._last_used = time.monotonic()

    def _end_work(self) -> None:
        self._active_work = max(0, self._active_work - 1)
        self._last_used = time.monotonic()

    async def _end_work_async(self) -> None:
        self._end_work()


class TinyASRStreamingSession:
    """One live TinyASR session with exactly-once cleanup.

    With ``language=None`` the session buffers audio until tinylid has heard
    enough to pick the pack's language, then opens the native session and
    replays the buffer through it.
    """

    def __init__(
        self,
        *,
        backend: TinyASRBackend,
        loaded: _LoadedModels,
        config: StreamConfig,
        language: str | None,
        max_frame_bytes: int,
        release: Callable[[], Awaitable[None]],
    ) -> None:
        self._backend = backend
        self._loaded = loaded
        self._config = config
        self._language = language
        self._max_frame_bytes = max_frame_bytes
        self._release = release
        self._session: int | None = None
        self._pending: array[float] = array("f")
        self._next_detect_samples = int(STREAM_DETECT_SECONDS * SAMPLE_RATE)
        self._accepted_samples = 0
        self._revision = 0
        self._last_partial = ""
        self._closed = False
        self._released = False
        self._final_event: TranscriptEvent | None = None
        self._operation_lock = asyncio.Lock()

    @property
    def language(self) -> str | None:
        return self._language

    @property
    def audio_seconds(self) -> float:
        return self._accepted_samples / SAMPLE_RATE

    async def open(self) -> None:
        async with self._operation_lock:
            self._require_open()
            await asyncio.to_thread(self._open_sync)

    def _open_sync(self) -> None:
        if self._session is not None or self._language is None:
            return
        error = ctypes.create_string_buffer(_ERROR_BYTES)
        session = _CAPI.get().lib.tinyasr_session_new(
            self._loaded.models,
            self._language.encode("utf-8"),
            None,
            _DEFAULT_BEAM,
            _LOW_CPU_OFF,
            error,
            _ERROR_BYTES,
        )
        if not session:
            raise RuntimeError(f"tinyasr_session_new failed: {_error_text(error)}")
        self._session = int(session)

    async def feed(self, pcm_s16le: bytes) -> list[TranscriptEvent]:
        validate_pcm_frame(pcm_s16le, max_frame_bytes=self._max_frame_bytes)
        async with self._operation_lock:
            self._require_open()
            return await asyncio.to_thread(self._feed_sync, pcm16_to_float(pcm_s16le))

    def _feed_sync(self, samples: array[float]) -> list[TranscriptEvent]:
        self._accepted_samples += len(samples)
        if self._session is None:
            self._pending.extend(samples)
            language = self._detect_pending()
            if language is None:
                return []
            samples = self._start(language)
        output = _CAPI.get().lib.tinyasr_session_push(
            self._session, _float_buffer(samples), len(samples)
        )
        self._backend._last_used = time.monotonic()
        return self._events(_parse_events(output))

    def _detect_pending(self) -> str | None:
        """Detect once enough audio is buffered, retrying every second of audio
        until speech is heard, then fall back at the cap."""
        if len(self._pending) < self._next_detect_samples:
            return None
        self._next_detect_samples = len(self._pending) + SAMPLE_RATE
        language = self._backend.detect_language(self._loaded, self._pending)
        if language is not None:
            return language
        if len(self._pending) >= STREAM_DETECT_MAX_SECONDS * SAMPLE_RATE:
            return self._backend.fallback_language(self._loaded, _FALLBACK_NO_SPEECH)
        return None

    def _start(self, language: str) -> array[float]:
        """Open the native session and return the buffered audio to replay."""
        self._language = language
        self._open_sync()
        buffered, self._pending = self._pending, array("f")
        return buffered

    async def finalize(self) -> TranscriptEvent:
        async with self._operation_lock:
            if self._final_event is not None:
                return self._final_event
            self._require_open()
            try:
                self._final_event = await asyncio.to_thread(self._finalize_sync)
                return self._final_event
            finally:
                await self._close_once()

    def _finalize_sync(self) -> TranscriptEvent:
        capi = _CAPI.get()
        events: list[dict[str, Any]] = []
        if self._session is None:
            language = self._backend.detect_language(
                self._loaded, self._pending
            ) or self._backend.fallback_language(self._loaded, _FALLBACK_NO_SPEECH)
            buffered = self._start(language)
            if buffered:
                events.extend(
                    _parse_events(
                        capi.lib.tinyasr_session_push(
                            self._session, _float_buffer(buffered), len(buffered)
                        )
                    )
                )
        events.extend(_parse_events(capi.lib.tinyasr_session_finish(self._session)))
        committed: list[dict[str, Any]] = []
        for event in events:
            if event.get("type") == _EVENT_COMMIT:
                committed.extend(_event_words(event, "words"))
        return self._event(EVENT_FINAL, committed)

    def _events(self, raw_events: list[dict[str, Any]]) -> list[TranscriptEvent]:
        events: list[TranscriptEvent] = []
        for raw in raw_events:
            kind = raw.get("type")
            if kind == _EVENT_COMMIT:
                self._last_partial = ""
                events.append(self._event(EVENT_ENDPOINT, _event_words(raw, "words")))
                continue
            if kind != _EVENT_PARTIAL or not self._config.interim_results:
                continue
            words = _event_words(raw, "open") + _event_words(raw, "tail")
            text = join_words(words).strip()
            if not text or text == self._last_partial:
                continue
            self._last_partial = text
            events.append(self._event(EVENT_PARTIAL, words))
        return events

    def _event(self, event_type: str, words: list[dict[str, Any]]) -> TranscriptEvent:
        self._revision += 1
        return TranscriptEvent(
            event_type=event_type,
            revision=self._revision,
            text=join_words(words).strip(),
            words=_spoken_words(words) if self._config.word_timestamps else [],
            audio_seconds=self.audio_seconds,
            is_final=event_type == EVENT_FINAL,
        )

    async def cancel(self) -> None:
        await self.close()

    async def close(self) -> None:
        async with self._operation_lock:
            await self._close_once()

    async def _close_once(self) -> None:
        if self._closed:
            return
        self._closed = True
        session, self._session = self._session, None
        self._pending = array("f")
        try:
            if session is not None:
                await asyncio.to_thread(_CAPI.get().lib.tinyasr_session_free, session)
        finally:
            if not self._released:
                self._released = True
                await self._release()

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("TinyASR streaming session is closed")


def join_words(words: list[dict[str, Any]]) -> str:
    """Join TinyASR words, without a space before words marked ``join``."""
    parts: list[str] = []
    for word in words:
        text = str(word.get("text", ""))
        if parts and not word.get("join") and not parts[-1].endswith(_PARAGRAPH_BREAK):
            parts.append(" ")
        parts.append(text)
    return "".join(parts)


def segments_from_words(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cut segments at paragraph breaks and at pauses over half a second."""
    segments: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []
    previous_end: float | None = None
    for word in words:
        if _is_break(word):
            _close_segment(segments, current)
            current = []
            previous_end = None
            continue
        start = float(word.get("start", 0.0))
        if previous_end is not None and start - previous_end > _SEGMENT_GAP_SECONDS:
            _close_segment(segments, current)
            current = []
        current.append(word)
        previous_end = float(word.get("end", start))
    _close_segment(segments, current)
    return segments


def _close_segment(segments: list[dict[str, Any]], words: list[dict[str, Any]]) -> None:
    if not words:
        return
    segments.append(
        {
            "id": len(segments),
            "start": float(words[0].get("start", 0.0)),
            "end": float(words[-1].get("end", 0.0)),
            "text": join_words(words).strip(),
        }
    )


def _is_break(word: dict[str, Any]) -> bool:
    return not str(word.get("text", "")).strip()


def _spoken_words(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "word": str(word.get("text", "")),
            "start": float(word.get("start", 0.0)),
            "end": float(word.get("end", 0.0)),
        }
        for word in words
        if not _is_break(word)
    ]


def _event_words(event: dict[str, Any], key: str) -> list[dict[str, Any]]:
    words = event.get(key) or []
    if not isinstance(words, list) or any(not isinstance(w, dict) for w in words):
        raise RuntimeError(f"TinyASR returned invalid {key!r} words")
    return words


def _parse_events(output: bytes | None) -> list[dict[str, Any]]:
    if not output:
        return []
    try:
        events = json.loads(output)
    except json.JSONDecodeError as err:
        raise RuntimeError("TinyASR returned malformed event JSON") from err
    if not isinstance(events, list) or any(not isinstance(e, dict) for e in events):
        raise RuntimeError("TinyASR returned an event document that is not a list")
    return events


def _drain_file(capi: _CAPI, handle: int) -> list[dict[str, Any]]:
    words: list[dict[str, Any]] = []
    while (output := capi.lib.tinyasr_file_next(handle)) is not None:
        try:
            pieces = json.loads(output)
        except json.JSONDecodeError as err:
            raise RuntimeError("TinyASR returned malformed file JSON") from err
        if not isinstance(pieces, list):
            raise RuntimeError("TinyASR returned a file piece list that is not a list")
        words.extend(piece for piece in pieces if isinstance(piece, dict))
    return words


def pcm16_to_float(pcm_s16le: bytes) -> array[float]:
    samples = array("h")
    samples.frombytes(pcm_s16le)
    if sys.byteorder != "little":
        samples.byteswap()
    return array("f", (sample / _PCM16_SCALE for sample in samples))


def _read_samples(wav_file: wave.Wave_read, count: int) -> array[float]:
    return pcm16_to_float(wav_file.readframes(count))


def _require_normalized(wav_file: wave.Wave_read) -> None:
    if (
        wav_file.getnchannels() != 1
        or wav_file.getsampwidth() != _PCM16_SAMPLE_BYTES
        or wav_file.getframerate() != SAMPLE_RATE
    ):
        raise RuntimeError("TinyASR requires normalized 16 kHz mono PCM WAV audio")


def _float_buffer(samples: array[float]) -> Any:
    if not samples:
        return (ctypes.c_float * 0)()
    return (ctypes.c_float * len(samples)).from_buffer(samples)


def _read_gzip(path: Path) -> bytes:
    return gzip.decompress(path.read_bytes())


def _error_text(error: Any) -> str:
    return bytes(error.value).decode("utf-8", errors="replace") or "unknown error"


def _free_models(loaded: _LoadedModels) -> None:
    capi = _CAPI.get()
    if loaded.language_id is not None:
        capi.lib.tinylid_free(loaded.language_id)
    capi.lib.tinyasr_free(loaded.models)
