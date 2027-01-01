"""JSON structured logging — level via LOG_LEVEL or TALKIES_LOG_LEVEL.

Each record carries timestamp, level, logger name, message, source file,
line number, function name, plus any `extra={...}` fields. FATAL is mapped
to CRITICAL. Default level INFO.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import stat
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import TextIO

_RESERVED = {
    "name",
    "msg",
    "args",
    "levelname",
    "levelno",
    "pathname",
    "filename",
    "module",
    "exc_info",
    "exc_text",
    "stack_info",
    "lineno",
    "funcName",
    "created",
    "msecs",
    "relativeCreated",
    "thread",
    "threadName",
    "processName",
    "process",
    "taskName",
    "message",
    "asctime",
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
        payload: dict[str, object] = {
            "ts": ts,
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "file": record.filename,
            "line": record.lineno,
            "func": record.funcName,
        }
        for key, val in record.__dict__.items():
            if key in _RESERVED or key.startswith("_"):
                continue
            try:
                json.dumps(val)
                payload[key] = val
            except (TypeError, ValueError):
                payload[key] = repr(val)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack"] = self.formatStack(record.stack_info)
        return json.dumps(payload, ensure_ascii=False)


# Accepted level names → stdlib numeric level. The user-facing set is
# debug / info / warn / error / fatal; `warning` and `critical` are also
# accepted so the stdlib canonical names work too.
_LEVEL_ALIASES = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARN": logging.WARNING,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "FATAL": logging.CRITICAL,
    "CRITICAL": logging.CRITICAL,
}
_DEFAULT_LEVEL_NAME = "INFO"
_USER_FACING_LEVELS = ("debug", "info", "warn", "error", "fatal")


def _resolve_level() -> int:
    raw = (
        (
            os.environ.get("TALKIES_LOG_LEVEL")
            or os.environ.get("LOG_LEVEL")
            or _DEFAULT_LEVEL_NAME
        )
        .strip()
        .upper()
    )
    if raw not in _LEVEL_ALIASES:
        raise ValueError(
            f"TALKIES_LOG_LEVEL={raw!r} is not a valid level; "
            f"choose one of {_USER_FACING_LEVELS}"
        )
    return _LEVEL_ALIASES[raw]


_KEEP_LOG_DAYS = 7
_LOG_NAME = re.compile(r"talkies-(\d{4}-\d{2}-\d{2})\.jsonl")
_ONE_DAY = timedelta(days=1)


class DailyFileHandler(logging.Handler):
    def __init__(self, directory: Path) -> None:
        super().__init__()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if directory.is_symlink() or directory.parent.is_symlink():
            raise ValueError("Talkies log directories must not be symlinks")
        self.directory = directory
        self._day: date | None = None
        self._stream: TextIO | None = None
        self.prune(datetime.now(timezone.utc).date())

    def prune(self, today: date) -> None:
        cutoff = today - timedelta(days=_KEEP_LOG_DAYS - 1)
        self.acquire()
        try:
            if self._day is not None and self._day < today:
                self._close_stream()
            for path in self.directory.iterdir():
                match = _LOG_NAME.fullmatch(path.name)
                if match is None:
                    continue
                try:
                    log_date = date.fromisoformat(match[1])
                    if log_date < cutoff and stat.S_ISREG(path.lstat().st_mode):
                        path.unlink(missing_ok=True)
                except (FileNotFoundError, ValueError):
                    continue
        finally:
            self.release()

    def _close_stream(self) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None
        self._day = None

    def close(self) -> None:
        self.acquire()
        try:
            self._close_stream()
            super().close()
        finally:
            self.release()

    def emit(self, record: logging.LogRecord) -> None:
        day = datetime.now(timezone.utc).date()
        try:
            if self._day != day:
                self.prune(day)
                self._close_stream()
                path = self.directory / f"talkies-{day.isoformat()}.jsonl"
                flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
                fd = os.open(path, flags | os.O_NONBLOCK, 0o600)
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    os.close(fd)
                    raise OSError("Talkies log path is not a regular file")
                self._stream = os.fdopen(fd, "a", encoding="utf-8")
                self._day = day
            assert self._stream is not None
            self._stream.write(self.format(record) + "\n")
            self._stream.flush()
        except OSError:
            self.handleError(record)


async def maintain_daily_logs() -> None:
    while True:
        now = datetime.now(timezone.utc)
        midnight = datetime.combine(now.date() + _ONE_DAY, time.min, timezone.utc)
        await asyncio.sleep((midnight - now).total_seconds())
        today = datetime.now(timezone.utc).date()
        for handler in logging.getLogger().handlers:
            if isinstance(handler, DailyFileHandler):
                try:
                    await asyncio.to_thread(handler.prune, today)
                except OSError:
                    logging.getLogger("talkies.logging").exception(
                        "daily log cleanup failed"
                    )


def configure(directory: Path | None = None) -> None:
    level = _resolve_level()
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    if directory is not None:
        daily = DailyFileHandler(directory)
        daily.setFormatter(JsonFormatter())
        root.addHandler(daily)
    root.setLevel(level)
    # Quiet noisy libs unless we're at DEBUG
    # python_multipart floods at DEBUG with one record per parse callback —
    # not useful unless debugging multipart itself.
    logging.getLogger("python_multipart").setLevel(logging.INFO)
    if level > logging.DEBUG:
        for name in ("urllib3", "huggingface_hub", "filelock", "asyncio"):
            logging.getLogger(name).setLevel(logging.WARNING)
    else:
        # DEBUG logs FULL request + response content at the HTTP boundary —
        # TTS input text / instructions, cloned-voice reference transcripts,
        # ASR transcripts. That's PII. Warn loudly so nobody ships DEBUG to
        # production and discovers user speech in their log aggregator.
        logging.getLogger("talkies.logging").warning(
            "DEBUG level active — request/response BODIES (incl. transcripts "
            "+ TTS input text) are logged in full. This exposes PII. Do not "
            "run DEBUG in production.",
        )
