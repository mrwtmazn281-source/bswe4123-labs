import json
import math
import time
import httpx

SCHEDULER_URL = "http://127.0.0.1:8002/exams"
TOTAL_REQUESTS = 50


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = math.ceil((p / 100.0) * len(s)) - 1
    idx = max(0, min(len(s) - 1, idx))
    return round(s[idx], 2)


def main() -> None:
    durations_ms: list[float] = []
    statuses: dict[int, int] = {}

    days = ["2026-12-20", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"]
    hours = [(8, 9), (9, 10), (10, 11), (11, 12), (12, 13), (13, 14), (14, 15), (15, 16), (16, 17), (17, 18)]

    idx = 0
    with httpx.Client(timeout=10.0) as client:
        for d in days:
            for sh, eh in hours:
                if idx >= TOTAL_REQUESTS:
                    break
                payload = {
                    "course_code": "BSWE4123",
                    "exam_id": f"EX-{1000 + idx}",
                    "day": d,
                    "start_hour": sh,
                    "end_hour": eh,
                    "students": 30,
                }
                t0 = time.perf_counter()
                resp = client.post(SCHEDULER_URL, json=payload)
                dt = round((time.perf_counter() - t0) * 1000, 2)
                durations_ms.append(dt)
                statuses[resp.status_code] = statuses.get(resp.status_code, 0) + 1
                idx += 1
            if idx >= TOTAL_REQUESTS:
                break

    sched_logs = []
    with open("scheduler.jsonl", "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                sched_logs.append(json.loads(line))

    room_logs = []
    with open("room_booking.jsonl", "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                room_logs.append(json.loads(line))

    retried_success_ids: list[str] = []
    for entry in sched_logs:
        if entry.get("event") == "exam_scheduled" and entry.get("retried") is True:
            retried_success_ids.append(entry["request_id"])

    post_durations = [
        e["duration_ms"]
        for e in sched_logs
        if e.get("event") == "request_finished"
        and e.get("method") == "POST"
        and e.get("path") == "/exams"
        and isinstance(e.get("duration_ms"), (int, float))
    ]
    if not post_durations:
        post_durations = durations_ms

    print(f"Total requests sent: {TOTAL_REQUESTS}")
    print(f"Status breakdown: {statuses}")
    print(f"Succeeded only after retry count: {len(retried_success_ids)}")
    print(f"POST /exams p50 (ms): {percentile(post_durations, 50)}")
    print(f"POST /exams p95 (ms): {percentile(post_durations, 95)}")

    if retried_success_ids:
        sample_id = retried_success_ids[0]
        print(f"\n--- Full trail for request_id: {sample_id} ---")
        combined = []
        for e in sched_logs:
            if e.get("request_id") == sample_id:
                combined.append(e)
        for e in room_logs:
            if e.get("request_id") == sample_id:
                combined.append(e)
        combined.sort(key=lambda x: x.get("timestamp", ""))
        for item in combined:
            print(json.dumps(item, ensure_ascii=False))


if __name__ == "__main__":
    main()
