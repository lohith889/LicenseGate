"""Removes secrets from text before it reaches logs, errors or stored records.

Two layers: a pattern for virtual keys (their shape is known), and a registry of exact secret
values (vendor keys are registered the moment they are decrypted or submitted).
"""

from __future__ import annotations

import logging
import re
import threading

VIRTUAL_KEY_RE = re.compile(r"\blg_(dev|staging|prod)_([a-z0-9-]{1,40})_[A-Za-z0-9]{32}\b")
DECOY_RE = re.compile(r"lg_decoy_[A-Za-z0-9_-]{32,64}")
_MIN_SECRET_LEN = 6  # shorter values would over-redact ordinary text


class Redactor:
    def __init__(self) -> None:
        self._secrets: set[str] = set()
        self._lock = threading.Lock()

    def register(self, secret: str | None) -> None:
        if secret and len(secret) >= _MIN_SECRET_LEN:
            with self._lock:
                self._secrets.add(secret)

    def redact(self, text: str) -> str:
        text = DECOY_RE.sub("[redacted-decoy]", text)
        text = VIRTUAL_KEY_RE.sub(lambda m: f"lg_{m.group(1)}_{m.group(2)}_***", text)
        with self._lock:
            secrets = sorted(self._secrets, key=len, reverse=True)
        for secret in secrets:
            if secret in text:
                text = text.replace(secret, "***")
        return text


REDACTOR = Redactor()


class RedactingFilter(logging.Filter):
    """Rewrites each record's final message through the redactor."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        record.msg = REDACTOR.redact(message)
        record.args = None
        if record.exc_text:
            record.exc_text = REDACTOR.redact(record.exc_text)
        return True


_installed = False


def install_log_redaction() -> None:
    """Redact every log record when it is created, whatever logger or handler it reaches.

    A logger-level filter would miss records propagated from child loggers, so the record factory
    is wrapped instead. Handler filters on the root handlers also redact formatted tracebacks.
    """
    global _installed
    if not _installed:
        previous = logging.getLogRecordFactory()

        def factory(*args: object, **kwargs: object) -> logging.LogRecord:
            record = previous(*args, **kwargs)
            try:
                record.msg = REDACTOR.redact(record.getMessage())
                record.args = None
            except Exception:  # noqa: BLE001 - never let logging crash the caller
                record.msg = "[log message dropped: could not be formatted for redaction]"
                record.args = None
            return record

        logging.setLogRecordFactory(factory)
        _installed = True
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(RedactingFilter())
