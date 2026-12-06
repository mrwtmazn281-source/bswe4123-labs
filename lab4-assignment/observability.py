import json
import logging
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

REQUEST_ID_HEADER = "X-Request-ID"


def resolve_request_id(incoming_id: Optional[str]) -> str:
    """Use incoming request ID if present and non-empty, otherwise generate a UUID4."""
    if incoming_id and incoming_id.strip():
        return incoming_id.strip()
    return str(uuid.uuid4())


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def elapsed_ms(start_perf: float) -> float:
    return round((time.perf_counter() - start_perf) * 1000, 2)


def error_payload(
    request_id: str,
    service: str,
    code: str,
    message: str,
    details: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Unified error response format across both services."""
    payload: dict[str, Any] = {
        "error": {
            "code": code,
            "message": message,
            "service": service,
            "request_id": request_id,
            "timestamp": utc_now_iso(),
        }
    }
    if details is not None:
        payload["error"]["details"] = details
    return payload


class JsonLogger:
    """Writes one single-line JSON log entry per event."""

    def __init__(self, service_name: str, log_file: Optional[str] = None) -> None:
        self.service_name = service_name
        self.logger = logging.getLogger(f"obs.{service_name}.{id(self)}")
        self.logger.setLevel(logging.INFO)
        self.logger.handlers.clear()
        self.logger.propagate = False

        formatter = logging.Formatter("%(message)s")

        stdout_handler = logging.StreamHandler(sys.stdout)
        stdout_handler.setFormatter(formatter)
        self.logger.addHandler(stdout_handler)

        if log_file:
            file_handler = logging.FileHandler(log_file, encoding="utf-8")
            file_handler.setFormatter(formatter)
            self.logger.addHandler(file_handler)

    def log(self, event: str, request_id: str, **fields: Any) -> None:
        record: dict[str, Any] = {
            "timestamp": utc_now_iso(),
            "service": self.service_name,
            "event": event,
            "request_id": request_id,
        }
        record.update(fields)
        self.logger.info(json.dumps(record, ensure_ascii=False, default=str))
        