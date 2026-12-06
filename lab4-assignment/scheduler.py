import os
import re
import time
from datetime import date
from typing import Any, Optional

import httpx
from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from observability import (
    JsonLogger,
    REQUEST_ID_HEADER,
    elapsed_ms,
    error_payload,
    resolve_request_id,
)

SERVICE_NAME = "exam_scheduler"
COURSE_CODE_PATTERN = re.compile(r"^[A-Z]{2,6}\d{3,4}$")
EXAM_ID_PATTERN = re.compile(r"^EX-\d{1,6}$")

ROOM_BOOKING_URL = os.getenv("ROOM_BOOKING_URL", "http://127.0.0.1:8001").rstrip("/")
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", "2.0"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))
LOG_FILE = os.getenv("SCHEDULER_LOG_FILE")

logger = JsonLogger(SERVICE_NAME, log_file=LOG_FILE)
app = FastAPI(title="Exam Scheduler Service")


def validate_exam_fields(data: dict[str, Any]) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []

    course_code = data.get("course_code")
    if not isinstance(course_code, str) or not COURSE_CODE_PATTERN.match(course_code.strip()):
        errors.append({
            "field": "course_code",
            "reason": "must match pattern ^[A-Z]{2,6}\\d{3,4}$ (e.g. BSWE4123)",
        })

    exam_id = data.get("exam_id")
    if not isinstance(exam_id, str) or not EXAM_ID_PATTERN.match(exam_id.strip()):
        errors.append({
            "field": "exam_id",
            "reason": "must match pattern ^EX-\\d{1,6}$ (e.g. EX-101)",
        })

    day_str = data.get("day")
    if not isinstance(day_str, str):
        errors.append({
            "field": "day",
            "reason": "must be a valid date in YYYY-MM-DD format",
        })
    else:
        try:
            parsed_day = date.fromisoformat(day_str.strip())
            if parsed_day < date.today():
                errors.append({
                    "field": "day",
                    "reason": "must not be in the past",
                })
        except ValueError:
            errors.append({
                "field": "day",
                "reason": "must be a valid date in YYYY-MM-DD format",
            })

    start_hour = data.get("start_hour")
    end_hour = data.get("end_hour")
    valid_start = isinstance(start_hour, int) and not isinstance(start_hour, bool) and 0 <= start_hour <= 23
    valid_end = isinstance(end_hour, int) and not isinstance(end_hour, bool) and 1 <= end_hour <= 24

    if not valid_start:
        errors.append({
            "field": "start_hour",
            "reason": "must be an integer between 0 and 23",
        })
    if not valid_end:
        errors.append({
            "field": "end_hour",
            "reason": "must be an integer between 1 and 24",
        })
    if valid_start and valid_end and end_hour <= start_hour:
        errors.append({
            "field": "end_hour",
            "reason": "end_hour must be after start_hour",
        })

    students = data.get("students")
    if not isinstance(students, int) or isinstance(students, bool) or not (1 <= students <= 500):
        errors.append({
            "field": "students",
            "reason": "must be an integer between 1 and 500",
        })

    return errors


@app.middleware("http")
async def track_requests(request: Request, call_next):
    request_id = resolve_request_id(request.headers.get(REQUEST_ID_HEADER))
    request.state.request_id = request_id
    start_perf = time.perf_counter()

    response = await call_next(request)
    response.headers[REQUEST_ID_HEADER] = request_id

    logger.log(
        event="request_finished",
        request_id=request_id,
        method=request.method,
        path=request.url.path,
        status_code=response.status_code,
        duration_ms=elapsed_ms(start_perf),
    )
    return response


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    request_id = getattr(request.state, "request_id", resolve_request_id(request.headers.get(REQUEST_ID_HEADER)))
    details = [
        {
            "field": ".".join(str(loc) for loc in err.get("loc", []) if loc != "body"),
            "reason": err.get("msg", "invalid value"),
        }
        for err in exc.errors()
    ]
    payload = error_payload(
        request_id=request_id,
        service=SERVICE_NAME,
        code="VALIDATION_ERROR",
        message="Invalid exam request payload",
        details=details,
    )
    return JSONResponse(status_code=422, content=payload, headers={REQUEST_ID_HEADER: request_id})


@app.get("/config")
def get_config(x_request_id: Optional[str] = Header(default=None)):
    req_id = resolve_request_id(x_request_id)
    return {
        "service": SERVICE_NAME,
        "room_booking_url": ROOM_BOOKING_URL,
        "request_timeout": REQUEST_TIMEOUT,
        "max_retries": MAX_RETRIES,
        "request_id": req_id,
    }


@app.post("/exams")
async def schedule_exam(request: Request, x_request_id: Optional[str] = Header(default=None)):
    req_id = resolve_request_id(x_request_id or getattr(request.state, "request_id", None))
    start_perf = time.perf_counter()

    try:
        body = await request.json()
    except Exception:
        payload = error_payload(
            request_id=req_id,
            service=SERVICE_NAME,
            code="INVALID_JSON",
            message="Request body must be valid JSON",
        )
        return JSONResponse(status_code=422, content=payload, headers={REQUEST_ID_HEADER: req_id})

    if not isinstance(body, dict):
        payload = error_payload(
            request_id=req_id,
            service=SERVICE_NAME,
            code="VALIDATION_ERROR",
            message="Request body must be a JSON object",
        )
        return JSONResponse(status_code=422, content=payload, headers={REQUEST_ID_HEADER: req_id})

    errors = validate_exam_fields(body)
    if errors:
        logger.log(
            event="exam_validation_failed",
            request_id=req_id,
            status_code=422,
            errors=errors,
            duration_ms=elapsed_ms(start_perf),
        )
        payload = error_payload(
            request_id=req_id,
            service=SERVICE_NAME,
            code="VALIDATION_ERROR",
            message="Exam request failed validation",
            details=errors,
        )
        return JSONResponse(status_code=422, content=payload, headers={REQUEST_ID_HEADER: req_id})

    payload_to_send = {
        "course_code": body["course_code"].strip(),
        "exam_id": body["exam_id"].strip(),
        "day": body["day"].strip(),
        "start_hour": body["start_hour"],
        "end_hour": body["end_hour"],
        "students": body["students"],
    }

    last_error_code = "UPSTREAM_ERROR"
    last_error_message = "Room booking service returned an error"
    last_upstream_status: Optional[int] = None

    total_attempts = MAX_RETRIES + 1

    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        for attempt in range(1, total_attempts + 1):
            try:
                resp = await client.post(
                    f"{ROOM_BOOKING_URL}/bookings",
                    json=payload_to_send,
                    headers={REQUEST_ID_HEADER: req_id},
                )
                status = resp.status_code

                if status == 201:
                    booking_data = resp.json()
                    logger.log(
                        event="exam_scheduled",
                        request_id=req_id,
                        status_code=201,
                        attempt=attempt,
                        retried=attempt > 1,
                        room_id=booking_data.get("room_id"),
                        exam_id=payload_to_send["exam_id"],
                        duration_ms=elapsed_ms(start_perf),
                    )
                    return JSONResponse(
                        status_code=201,
                        content={
                            "status": "scheduled",
                            "request_id": req_id,
                            "attempts": attempt,
                            "booking": booking_data,
                        },
                        headers={REQUEST_ID_HEADER: req_id},
                    )

                if status == 409:
                    logger.log(
                        event="exam_conflict_no_room",
                        request_id=req_id,
                        status_code=409,
                        attempt=attempt,
                        reason="no_room_available",
                        duration_ms=elapsed_ms(start_perf),
                    )
                    err = error_payload(
                        request_id=req_id,
                        service=SERVICE_NAME,
                        code="NO_ROOM_AVAILABLE",
                        message="No available room for the requested exam slot",
                        details=[{"room_booking_status": 409}],
                    )
                    return JSONResponse(status_code=409, content=err, headers={REQUEST_ID_HEADER: req_id})

                if status == 422:
                    logger.log(
                        event="upstream_validation_error",
                        request_id=req_id,
                        status_code=422,
                        attempt=attempt,
                        reason="room_booking_rejected_payload",
                        duration_ms=elapsed_ms(start_perf),
                    )
                    err = error_payload(
                        request_id=req_id,
                        service=SERVICE_NAME,
                        code="VALIDATION_ERROR",
                        message="Exam payload rejected by room booking service",
                        details=resp.json().get("error", {}).get("details", []),
                    )
                    return JSONResponse(status_code=422, content=err, headers={REQUEST_ID_HEADER: req_id})

                last_upstream_status = status
                last_error_code = "BAD_GATEWAY"
                last_error_message = f"Room booking service failed with status {status}"
                reason = f"upstream_status_{status}"

                if attempt < total_attempts:
                    logger.log(
                        event="retry_scheduled",
                        request_id=req_id,
                        attempt=attempt,
                        next_attempt=attempt + 1,
                        reason=reason,
                        upstream_status=status,
                    )
                    continue

            except httpx.TimeoutException:
                reason = "request_timeout"
                last_error_code = "GATEWAY_TIMEOUT"
                last_error_message = "Room booking service timed out"
                if attempt < total_attempts:
                    logger.log(
                        event="retry_scheduled",
                        request_id=req_id,
                        attempt=attempt,
                        next_attempt=attempt + 1,
                        reason=reason,
                    )
                    continue
                logger.log(
                    event="exam_booking_timeout",
                    request_id=req_id,
                    status_code=504,
                    attempts=attempt,
                    reason=reason,
                    duration_ms=elapsed_ms(start_perf),
                )
                err = error_payload(
                    request_id=req_id,
                    service=SERVICE_NAME,
                    code=last_error_code,
                    message=last_error_message,
                    details=[{"attempts": attempt, "reason": reason}],
                )
                return JSONResponse(status_code=504, content=err, headers={REQUEST_ID_HEADER: req_id})

            except httpx.RequestError as exc:
                reason = f"connection_error:{type(exc).__name__}"
                last_error_code = "SERVICE_UNAVAILABLE"
                last_error_message = "Cannot reach room booking service"
                if attempt < total_attempts:
                    logger.log(
                        event="retry_scheduled",
                        request_id=req_id,
                        attempt=attempt,
                        next_attempt=attempt + 1,
                        reason=reason,
                    )
                    continue
                logger.log(
                    event="exam_booking_unreachable",
                    request_id=req_id,
                    status_code=503,
                    attempts=attempt,
                    reason=reason,
                    duration_ms=elapsed_ms(start_perf),
                )
                err = error_payload(
                    request_id=req_id,
                    service=SERVICE_NAME,
                    code=last_error_code,
                    message=last_error_message,
                    details=[{"attempts": attempt, "reason": reason}],
                )
                return JSONResponse(status_code=503, content=err, headers={REQUEST_ID_HEADER: req_id})

    logger.log(
        event="exam_booking_bad_gateway",
        request_id=req_id,
        status_code=502,
        attempts=total_attempts,
        upstream_status=last_upstream_status,
        reason="upstream_error_after_retries",
        duration_ms=elapsed_ms(start_perf),
    )
    err = error_payload(
        request_id=req_id,
        service=SERVICE_NAME,
        code=last_error_code,
        message=last_error_message,
        details=[{"attempts": total_attempts, "upstream_status": last_upstream_status}],
    )
    return JSONResponse(status_code=502, content=err, headers={REQUEST_ID_HEADER: req_id})
