"""Best-effort operational events. Callers supply only fixed text and safe IDs.

Counts describe observed attempts, never durable accounting or billing.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
import json
import logging
import math
import re
from time import monotonic
from uuid import uuid4


_context = ContextVar("monitor_context", default={})
_model_attempt = ContextVar("monitor_model_attempt", default=None)
_name = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*", re.ASCII)
_sensitive = re.compile(r"credential|password|secret|token|authorization|prompt|query|body|snippet|^(container|source)(_|$)", re.I)


def bounded(value, limit):
    value = re.sub(r"(?i)(https?://)[^/\s@]+@", r"\1[redacted]@", value)
    value = re.sub(r"(?i)bearer\s+[^\s]+", "Bearer [redacted]", value)
    value = re.sub(r"(?i)(api[_-]?key|token|password|secret|authorization)\s*[=:]\s*[^\s&]+", r"\1=[redacted]", value)
    return value.encode("utf-8", errors="replace")[:limit].decode("utf-8", errors="ignore")


class MonitorFormatter(logging.Formatter):
    def format(self, record):
        event, detail, attributes = record.msg
        if not isinstance(event, str) or len(event) > 64 or not _name.fullmatch(event):
            raise ValueError("Invalid monitor event")
        payload = dict(version=1, timestamp=datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                       app="autopredict", level={"WARNING": "WARN", "CRITICAL": "ERROR"}.get(record.levelname, record.levelname),
                       event=event, detail=bounded(detail, 2048))
        if payload["level"] not in {"DEBUG", "INFO", "WARN", "ERROR"}:
            payload["level"] = "INFO"
        safe = {}
        for key, value in attributes.items():
            if not isinstance(key, str) or not 1 <= len(key.encode("utf-8")) <= 64 or _sensitive.search(key):
                continue
            if isinstance(value, str):
                value = bounded(value, 512)
            elif not isinstance(value, (bool, int, float)) or (isinstance(value, float) and not math.isfinite(value)):
                continue
            elif isinstance(value, int) and value.bit_length() > 1024:
                continue
            if len(safe) == 16:
                break
            safe[key] = value
        def encode():
            encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            # Keep Unicode line separators escaped for line-oriented readers too.
            for separator in ("\x85", "\u2028", "\u2029"):
                encoded = encoded.replace(separator, "\\u%04x" % ord(separator))
            return encoded
        if safe:
            payload["attributes"] = safe
        # Remove whole attributes before encoding the final valid object.
        while len(encode().encode("utf-8")) > 4096:
            if safe:
                safe.popitem()
            else:
                payload["detail"] = bounded(payload["detail"], len(payload["detail"].encode("utf-8")) // 2)
        return "MONITOR " + encode()


class MonitorHandler(logging.StreamHandler):
    def handleError(self, record):
        # Logging's default error report can expose record contents.
        pass


logger = logging.getLogger("autopredict.monitor")
logger.propagate = False
logger.setLevel(logging.DEBUG)
if not logger.handlers:
    handler = MonitorHandler()
    handler.setFormatter(MonitorFormatter())
    logger.addHandler(handler)


def emit(event, detail="", *, level=logging.INFO, **attributes):
    try:
        logger.log(level, (event, detail, {**_context.get(), **attributes}))
    except Exception:
        pass


@contextmanager
def context(**attributes):
    token = _context.set({**_context.get(), **attributes})
    try:
        yield
    finally:
        _context.reset(token)


class Operation:
    """An observed attempt; even clock/identifier failures stay isolated."""

    _events = {
        "llm_call": ("llm_result", "Request started", "Request completed"),
        "web_search": ("web_search_result", "Request started", "Request completed"),
        "historical_sync_started": ("historical_sync_result", "Historical sync started", "Historical sync finished"),
        "elo_training_started": ("elo_training_result", "Elo training started", "Elo training finished"),
        "xgboost_training_started": ("xgboost_training_result", "XGBoost training started", "XGBoost training finished"),
    }

    def __init__(self, event, *, start_status=None, **attributes):
        self.started = None
        self.finished = False
        self.response_status = None
        try:
            self.result_event, detail, self.result_detail = self._events[event]
            self.attributes = dict(attributes, operation_id=uuid4().hex)
            self.started = monotonic()
            start_attributes = self.attributes if start_status is None else dict(self.attributes, status=start_status)
            emit(event, detail, **start_attributes)
        except Exception:
            self.started = None

    def finish(self, status, **result_attributes):
        try:
            if self.started is not None and not self.finished:
                self.finished = True
                emit(self.result_event, self.result_detail, **{
                    **result_attributes, **self.attributes, "status": status,
                    "duration_ms": max(0, (monotonic()-self.started)*1000),
                })
        except Exception:
            pass


async def model_request_hook(request):
    """HTTPX hook: count only dispatches, after SDK request validation."""
    try:
        if request.url.path != "/api/chat":
            return
        tracker = _model_attempt.get()
        if tracker is not None and tracker["pending"] is not None:
            previous = tracker["pending"]
            previous.finish(previous.response_status or "failed")
        attributes = dict(tracker["attributes"]) if tracker else {}
        attempt = Operation("llm_call", **attributes)
        request.extensions["autopredict_monitor"] = attempt
        if tracker is not None:
            tracker["pending"] = attempt
    except Exception:
        pass


async def model_response_hook(response):
    try:
        attempt = response.request.extensions.get("autopredict_monitor")
        if attempt is not None:
            attempt.response_status = "failed" if response.is_error else "successful"
            # Wrapped calls finish after body reading and SDK response parsing.
            # A direct client call still has an observable HTTP response.
            if _model_attempt.get() is None:
                attempt.finish(attempt.response_status)
    except Exception:
        pass


async def model_chat(client, *, workflow, **kwargs):
    if getattr(client, "_autopredict_monitor_hooks", False) is True:
        tracker = dict(attributes=dict(model=kwargs.get("model"), workflow=workflow), pending=None)
        token = _model_attempt.set(tracker)
        try:
            result = await client.chat(**kwargs)
        except Exception:
            try:
                if tracker["pending"] is not None:
                    tracker["pending"].finish("failed")
            except Exception:
                pass
            raise
        else:
            if tracker["pending"] is not None:
                tracker["pending"].finish("successful")
            return result
        finally:
            _model_attempt.reset(token)
    # Injected test clients do not have HTTP hooks; one chat invocation is their
    # request boundary. Production uses the hooks above, including SDK retries.
    operation = Operation("llm_call", model=kwargs.get("model"), workflow=workflow)
    try:
        result = await client.chat(**kwargs)
    except Exception:
        operation.finish("failed")
        raise
    operation.finish("successful")
    return result
