"""Shared failure policy for the dashboard and its offline jobs. No UI imports."""

import json
import logging
import os
import re
import time
import traceback
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

LOG = logging.getLogger("subway_pulse")
TRANSIENT = {"timeout", "connection", "rate_limit", "temporary_service"}
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}
MESSAGES = {
    "app": "Subway Pulse couldn’t finish loading.",
    "date": "Choose a date in the available range.",
    "stations": "The station list is temporarily unavailable.",
    "station": "Choose a station from the list.",
    "batch": "Network forecasts are temporarily unavailable.",
    "history": "Historical ridership data is temporarily unavailable.",
    "weather": "Live weather is temporarily unavailable.",
    "forecast": "Station forecasts are temporarily unavailable.",
    "model": "Station forecasts are temporarily unavailable.",
    "chart": "The hourly chart is temporarily unavailable.",
    "table": "Hourly data is temporarily unavailable.",
    "map": "The subway map is temporarily unavailable.",
    "csv": "Unable to download station data.",
    "refresh": "Automatic updates are paused.",
    "unknown": "Something went wrong. Please try again.",
}


class InvalidData(ValueError):
    """Only use fixed validation messages here, never raw input or provider text."""


class NoRecords(InvalidData):
    """A valid query returned no rows for the selected day."""


@dataclass(frozen=True)
class Context:
    station: int | None = None
    day: object = None
    period: str | None = None
    mode: str | None = None


@dataclass(frozen=True)
class Issue:
    component: str
    category: str

    @property
    def message(self):
        if self.category == "empty":
            if self.component == "history":
                return "Historical ridership data is unavailable for this date."
            if self.component == "batch":
                return "No network forecast for this date."
        return MESSAGES.get(self.component, MESSAGES["unknown"])

    @property
    def can_retry(self):
        return self.category not in {"empty", "invalid_input", "rejected", "configuration"}


def status_code(error):
    return getattr(getattr(error, "response", None), "status_code", None)


def classify(error):
    if isinstance(error, NoRecords):
        return "empty"
    if isinstance(error, InvalidData):
        return "invalid_data"
    if isinstance(error, FileNotFoundError):
        return "missing"
    if isinstance(error, PermissionError):
        return "configuration"
    status = status_code(error)
    if status:
        if status == 429:
            return "rate_limit"
        return "temporary_service" if status in RETRY_STATUS else "rejected"
    # Inspect the hierarchy without requiring optional HTTP/SQL drivers at startup.
    kinds = {t.__name__ for t in type(error).__mro__}
    if kinds & {"SSLError", "InvalidURL", "InvalidSchema", "TooManyRedirects"}:
        return "configuration"
    if kinds & {"Timeout", "TimeoutError"}:
        return "timeout"
    if kinds & {"ConnectionError", "ChunkedEncodingError"}:
        return "connection"
    if kinds & {"SQLAlchemyError", "DatabaseError"}:
        cause = getattr(error, "orig", None)
        state = getattr(cause, "sqlstate", None) or getattr(cause, "pgcode", None)
        if (
            getattr(error, "connection_invalidated", False)
            or isinstance(cause, (TimeoutError, ConnectionError))
            or state in {"08001", "08006", "57P03", "53300"}
        ):
            return "connection"
        return "database"
    if kinds & {"ValueError", "KeyError", "ArrowInvalid", "JSONDecodeError"}:
        return "invalid_data"
    return "unexpected"


def diagnostic(error):
    """Capture every traceback frame and chained cause without source, locals or raw payloads.

    Third-party exceptions can embed complete requests, SQL, credentials or rows in
    their message or repr. Allow only typed fields and our static validation reasons.
    """
    seen, chain = set(), []
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        item = {
            "type": type(error).__name__,
            "module": type(error).__module__,
            "category": classify(error),
            "frames": [
                [Path(frame.filename).name, frame.lineno, frame.name]
                for frame in traceback.extract_tb(error.__traceback__)
            ],
        }
        if isinstance(error, InvalidData):
            item["reason"] = str(error)
        if isinstance(getattr(error, "errno", None), int):
            item["errno"] = error.errno
            if 0 < error.errno < 256:
                item["reason"] = os.strerror(error.errno)
        cause = getattr(error, "orig", None)
        state = getattr(cause, "sqlstate", None) or getattr(cause, "pgcode", None)
        if isinstance(state, str) and re.fullmatch("[A-Z0-9]{5}", state):
            item["sqlstate"] = state
        if isinstance(status_code(error), int):
            item["http_status"] = status_code(error)
        chain.append(item)
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return chain


def report(component, error, context=Context(), *, attempt=None):
    context = context or Context()
    issue = Issue(component, classify(error))
    event = {
        "time": datetime.now(UTC).isoformat(),
        "component": component,
        "category": issue.category,
        "attempt": attempt,
        "station": int(context.station) if isinstance(context.station, int) else None,
        "date": str(context.day) if re.fullmatch(r"\d{4}-\d\d-\d\d", str(context.day)) else None,
        "hour": context.period if re.fullmatch(r"All day|\d\d:00", str(context.period)) else None,
        "mode": context.mode if context.mode in ("history", "live", "batch", "daily") else None,
        "exception": diagnostic(error),
    }
    LOG.log(
        logging.WARNING if attempt or issue.category == "empty" else logging.ERROR,
        "subway_pulse %s",
        json.dumps(event),
    )
    return issue


@dataclass
class Boundary:
    issue: Issue | None = None


@contextmanager
def boundary(component, context=Context()):
    """Convert any ordinary component failure exactly once, at its owner.

    Control flow such as Streamlit stop/rerun and process interrupts inherits
    from BaseException and must escape the boundary.
    """
    outcome = Boundary()
    try:
        yield outcome
    except Exception as error:  # noqa: BLE001 - deliberate final component boundary
        outcome.issue = report(component, error, context() if callable(context) else context)


def retry_read(operation, component, context=Context()):
    """One bounded retry budget. Never pass a write or a transaction here."""
    for attempt in range(1, 4):
        try:
            return operation()
        except Exception as error:
            if attempt == 3 or classify(error) not in TRANSIENT:
                raise
            delay = 0.35 * 2 ** (attempt - 1)
            headers = getattr(getattr(error, "response", None), "headers", {})
            wait = headers.get("Retry-After")
            if wait:
                # Don't hammer an endpoint or keep the UI waiting through a long quota window.
                if not wait.isdigit() or int(wait) > 3:
                    raise
                delay = max(delay, int(wait))
            report(component, error, context, attempt=attempt)
            time.sleep(delay)


def request_json(session, url, params, *, timeout, component, context=Context()):
    def get():
        response = session.get(url, params=params, timeout=timeout)
        response.raise_for_status()
        return response.json()

    return retry_read(get, component, context)


def run_job(component, job, *args, context=Context()):
    """Keep job failures nonzero without dumping driver diagnostics into CI output."""
    with boundary(component, context) as job_status:
        result = job(*args)
    if job_status.issue:
        raise SystemExit(1)
    return result
