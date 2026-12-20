"""Logging with a redaction filter so tokens and keys never reach log output."""

import logging
import re

_PATTERNS = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-~+/=]+"), r"\1[REDACTED]"),
    (re.compile(r"ya29\.[A-Za-z0-9._\-]+"), "[REDACTED_GOOGLE_ACCESS_TOKEN]"),
    (re.compile(r"1//[A-Za-z0-9._\-]+"), "[REDACTED_GOOGLE_REFRESH_TOKEN]"),
    (re.compile(r"cak_[A-Za-z0-9_\-]{20,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]+"), "[REDACTED_ANTHROPIC_KEY]"),
    (re.compile(r'(?i)("?(refresh_token|access_token|client_secret|code)"?\s*[:=]\s*"?)[^"&\s,}]+'), r"\1[REDACTED]"),
]


def redact(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.addFilter(RedactingFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    # Uvicorn's access log includes query strings (the OAuth callback carries `code`),
    # so route it through the same redacting handler.
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers = [handler]
        lg.propagate = False
    # httpx logs full request URLs at INFO; keep it quiet.
    logging.getLogger("httpx").setLevel(logging.WARNING)
