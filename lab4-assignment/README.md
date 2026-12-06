# Lab Assignment 4 - Observability, Validation & Resilience

Implements X-Request-ID tracing, JSON structured logging, payload validation (422), unified error payloads, and retry handling across room_booking.py (port 8001) and scheduler.py (port 8002).

## Running the Services
- Room Booking (8001): uvicorn room_booking:app --host 127.0.0.1 --port 8001
- Exam Scheduler (8002): uvicorn scheduler:app --host 127.0.0.1 --port 8002

## Status Codes & Exam Office Actions
- 201: Confirm slot/room and publish schedule.
- 422: Review all validation details, fix invalid fields, and resubmit.
- 409: Choose another time/date or adjust student count.
- 502: Wait briefly and retry; notify support if persistent.
- 503: Check that room_booking is running and reachable, then retry.
- 504: Pause and retry; notify support if timeouts continue.

## Performance Test Results (50 Requests, FAILURE_RATE=0.3)
- Total requests sent: 50
- Succeeded only after retry (retried: true): 14
- POST /exams p50 latency: 994.11 ms
- POST /exams p95 latency: 1203.21 ms
- Sample retried request_id: f368c291-eb44-4d94-b35c-26afc3cce8a8
