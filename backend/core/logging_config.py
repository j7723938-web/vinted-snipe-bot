"""
Logging setup with two consumers of every log record: the database (so
the "Logs" dashboard page can page through history) and any connected
"Live Logs" WebSocket clients.

The handler itself (`QueueLogHandler`) is 100% synchronous and does a single
`queue.SimpleQueue.put_nowait` - it can be called safely from anywhere
(async code, sync code, other threads) without ever blocking or needing an
event loop. All actual I/O happens in `log_flush_worker`, one dedicated
asyncio task started from the app's lifespan, which drains the queue in
small batches every second. This sidesteps the usual headache of calling
async code from inside a sync `logging.Handler.emit`.
"""

from __future__ import annotations

import asyncio
import logging
import queue
from datetime import datetime

from config import get_settings

_log_queue: "queue.SimpleQueue[logging.LogRecord]" = queue.SimpleQueue()

_VALID_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR"}


class QueueLogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            if record.exc_info and not getattr(record, "exc_tail", None):
                # 24.11.: Ende des Tracebacks mit speichern (vorher nur die Meldung -> Fehler nicht nachvollziehbar)
                import traceback

                text = "".join(traceback.format_exception(*record.exc_info))
                record.exc_tail = text[-1800:]
            _log_queue.put_nowait(record)
        except Exception:
            pass  # logging must never raise into application code


class LogBroadcaster:
    """Tiny pub/sub feeding the `/ws/logs` endpoint. Slow consumers get
    dropped frames (never block the publisher / the rest of the app)."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    async def publish(self, payload: dict) -> None:
        for q in list(self._subscribers):
            if q.full():
                continue
            await q.put(payload)


broadcaster = LogBroadcaster()


def setup_logging() -> None:
    settings = get_settings()
    root = logging.getLogger()
    root.setLevel(settings.log_level.upper())
    root.handlers.clear()

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-8s %(name)s: %(message)s"))
    root.addHandler(console_handler)
    root.addHandler(QueueLogHandler())

    # Quiet down noisy third-party loggers a bit.
    logging.getLogger("discord").setLevel(logging.WARNING)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)


async def log_flush_worker() -> None:
    """Runs for the lifetime of the app (see backend/main.py lifespan)."""
    from database.models import LogEntry, LogLevel
    from database.session import session_scope

    while True:
        drained: list[logging.LogRecord] = []
        while len(drained) < 200:
            try:
                drained.append(_log_queue.get_nowait())
            except queue.Empty:
                break

        if drained:
            try:
                async with session_scope() as db:
                    for record in drained:
                        level_name = record.levelname if record.levelname in _VALID_LEVELS else "ERROR"
                        message = record.getMessage()
                        if getattr(record, "exc_tail", None):
                            message += "\n" + record.exc_tail
                        entry = LogEntry(level=LogLevel(level_name), module=record.name, message=message)
                        db.add(entry)
                        await broadcaster.publish(
                            {
                                "level": entry.level.value,
                                "module": entry.module,
                                "message": entry.message,
                                "created_at": datetime.utcnow().isoformat(),
                            }
                        )
            except Exception:
                # Never let a logging hiccup take down the app - print
                # straight to stderr as a last resort.
                print("log_flush_worker failed to persist a batch of logs")  # noqa: T201

        await asyncio.sleep(1.0)
