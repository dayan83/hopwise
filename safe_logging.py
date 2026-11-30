"""Stable HTTP-log protection and deliberately small operational diagnostics.

Install once at import, before requests start. HTTPX logs authenticated URLs and
httpcore can log headers or exception details. Omit those libraries' free text
at record creation, including future child loggers and subsequently added
handlers. Logger filters alone do not cover propagating child records.

Application failures use fixed categories, exception types and source locations;
never pass exception messages, SDK objects, questions or configuration to logs.
"""

import logging
from pathlib import Path
import re
from uuid import uuid4


def install_http_log_safety():
    """Wrap the current record factory once; never change loggers per request.

    Preserve an existing factory and unrelated records. Logging configuration
    must retain this wrapper if another integration replaces the factory later.
    """
    previous = logging.getLogRecordFactory()
    if getattr(previous, "_hopwise_http_safety", False):
        return

    def safe_record(*args, **kwargs):
        record = previous(*args, **kwargs)
        if any(record.name == name or record.name.startswith(name + ".")
               for name in ("httpx", "httpcore")):
            record.msg = "HTTP transport details omitted"
            record.args = ()
            record.exc_info = record.exc_text = record.stack_info = None
        return record

    safe_record._hopwise_http_safety = True
    logging.setLogRecordFactory(safe_record)


def report_failure(category: str, error: Exception, *, request_id: str | None = None) -> str:
    """Return a support reference, logging no raw exception text or locals."""
    if category not in {"startup_configuration_error", "ptv_api_error",
                        "invalid_configuration_or_data", "agent_error", "unexpected_error"}:
        category = "unexpected_error"
    reference = (request_id if isinstance(request_id, str) and re.fullmatch(r"[0-9a-f]{32}", request_id)
                 else uuid4().hex)
    frame = error.__traceback__
    while frame is not None and frame.tb_next is not None:
        frame = frame.tb_next
    filename = Path(frame.tb_frame.f_code.co_filename).name if frame else "unknown"
    line = frame.tb_lineno if frame else 0
    logging.getLogger("hopwise.app").error(
        "Hopwise failure reference=%s category=%s exception_type=%s location=%s:%s",
        reference, category, type(error).__name__, filename, line,
    )
    return reference


install_http_log_safety()
