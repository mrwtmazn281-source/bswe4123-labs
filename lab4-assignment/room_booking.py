import os
import random
import re
import time
from datetime import date
from typing import Any, Optional

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from observability import (
    JsonLogger,
    REQUEST_ID_HEADER,
    elapsed_ms,
    error_payload,
    resolve_request_id,
)

SERVICE_NAME = "room_booking"
COURSE_CODE_PATTERN = re.compile(r"^[A-Z]{2,6}\d{3,4}$")
EXAM_ID_PATTERN = re.compile(r"^EX-\d{1,6}$")

FAILURE_RATE = float(os.getenv("FAILURE_RATE", "0.0"))
BOOKING_DELAY_SECONDS = float(os.getenv("BOOKING_DELAY_SECONDS", "0"))
LOG_FILE = os.getenv("ROOM_BOOKING_LOG_FILE")

logger = JsonLogger(SERVICE_NAME, log_file=LOG_FILE)
app = FastAPI(title="Room Booking Service")

ROOMS: list[dict[str, Any]] = [
    {"room_id": "R-101", "capacity": 50},
    {"room_id": "R-201", "capacity": 120},
    {"room_id": "H-301", "capacity": 300},
    {"room_id": "AUD-401", "capacity": 500},
]
BOOKINGS: list[dict[str, Any]] = []


class BookingRequest(BaseModel):
    course_code: str
    exam_id: str
    day: str
    start_hour: int
    end_hour: int
    students: int


def validate_booking_fields(data: dict[str, Any]) -> list[dict[str, str]]:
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
    parsed_day: Optional[date] = None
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


def _overlaps(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return max(a_start, b_start) < min(a_end, b_end)


@app.middleware("http")
async def request_tracking_middleware(request: Request, call_next):
    request_id = resolve_request_id(request.headers.get(REQUEST_ID_HEADER))
    request.state.request_id = request_id
    start = time.perf_counter()

    response = await call_next(request)
    response.headers[REQUEST_ID_HEADER] = request_id

    logger.log(
        event="http_request_completed",
        request_id=request_id,
        method=request.method,
        path=request.url.path,
        status_code=response.status_code,
        duration_ms=elapsed_ms(start),
    )
    return response


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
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
        message="Invalid request payload",
        details=details,
    )
    return JSONResponse(status_code=422, content=payload, headers={REQUEST_ID_HEADER: request_id})


@app.get("/health")
def health(x_request_id: Optional[str] = Header(default=None)):
    req_id = resolve_request_id(x_request_id)
    return {"status": "ok", "service": SERVICE_NAME, "failure_rate": FAILURE_RATE, "request_id": req_id}


@app.post("/bookings")
async def create_booking(request: Request, x_request_id: Optional[str] = Header(default=None)):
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

    errors = validate_booking_fields(body)
    if errors:
        logger.log(
            event="booking_validation_failed",
            request_id=req_id,
            status_code=422,
            errors=errors,
            duration_ms=elapsed_ms(start_perf),
        )
        payload = error_payload(
            request_id=req_id,
            service=SERVICE_NAME,
            code="VALIDATION_ERROR",
            message="Booking request failed validation",
            details=errors,
        )
        return JSONResponse(status_code=422, content=payload, headers={REQUEST_ID_HEADER: req_id})

    if BOOKING_DELAY_SECONDS > 0:
        time.sleep(BOOKING_DELAY_SECONDS)

    if FAILURE_RATE > 0 and random.random() < FAILURE_RATE:
        logger.log(
            event="booking_simulated_failure",
            request_id=req_id,
            status_code=503,
            reason="simulated_transient_failure",
            failure_rate=FAILURE_RATE,
            duration_ms=elapsed_ms(start_perf),
        )
        payload = error_payload(
            request_id=req_id,
            service=SERVICE_NAME,
            code="BOOKING_TRANSIENT_FAILURE",
            message="Room booking service encountered a transient error",
            details=[{"reason": "simulated_transient_failure"}],
        )
        return JSONResponse(status_code=503, content=payload, headers={REQUEST_ID_HEADER: req_id})

    course_code = body["course_code"].strip()
    exam_id = body["exam_id"].strip()
    day = body["day"].strip()
    start_hour = body["start_hour"]
    end_hour = body["end_hour"]
    students = body["students"]

    for room in sorted(ROOMS, key=lambda r: r["capacity"]):
        if room["capacity"] < students:
            continue
        conflict = any(
            b["room_id"] == room["room_id"]
            and b["day"] == day
            and _overlaps(b["start_hour"], b["end_hour"], start_hour, end_hour)
            for b in BOOKINGS
        )
        if not conflict:
            booking = {
                "booking_id": f"BK-{len(BOOKINGS) + 1:04d}",
                "room_id": room["room_id"],
                "course_code": course_code,
                "exam_id": exam_id,
                "day": day,
                "start_hour": start_hour,
                "end_hour": end_hour,
                "students": students,
                "request_id": req_id,
            }
            BOOKINGS.append(booking)
            logger.log(
                event="booking_created",
                request_id=req_id,
                status_code=201,
                booking_id=booking["booking_id"],
                room_id=room["room_id"],
                exam_id=exam_id,
                duration_ms=elapsed_ms(start_perf),
            )
            return JSONResponse(status_code=201, content=booking, headers={REQUEST_ID_HEADER: req_id})

    logger.log(
        event="no_room_available",
        request_id=req_id,
        status_code=409,
        day=day,
        start_hour=start_hour,
        end_hour=end_hour,
        students=students,
        duration_ms=elapsed_ms(start_perf),
    )
    payload = error_payload(
        request_id=req_id,
        service=SERVICE_NAME,
        code="NO_ROOM_AVAILABLE",
        message="No available room matches capacity and time slot",
        details=[{"day": day, "start_hour": start_hour, "end_hour": end_hour, "students": students}],
    )
    return JSONResponse(status_code=409, content=payload, headers={REQUEST_ID_HEADER: req_id})
