"""TickWise marketing-site signup endpoint.

Tiny FastAPI app on :8001. Caddy reverse-proxies /api/* on tickwise.tech here.
Stores emails as JSONL at SUBSCRIBERS_PATH (default /var/lib/tickwise-tech/subscribers.jsonl).

Run as systemd unit `tickwise-tech-api.service` (see deploy notes).
"""

from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Deque, Dict

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, EmailStr, field_validator

SUBSCRIBERS_PATH = Path(os.environ.get("TICKWISE_SUBSCRIBERS_PATH", "/var/lib/tickwise-tech/subscribers.jsonl"))
RATE_WINDOW_SEC = 60
RATE_MAX_PER_IP = 5
MAX_EMAIL_LEN = 200

SUBSCRIBERS_PATH.parent.mkdir(parents=True, exist_ok=True)
SUBSCRIBERS_PATH.touch(exist_ok=True)

app = FastAPI(title="tickwise.tech subscribe", version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None)

_rate_buckets: Dict[str, Deque[float]] = defaultdict(deque)

EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")


class SubscribeIn(BaseModel):
    email: str

    @field_validator("email")
    @classmethod
    def _normalize(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if not v or len(v) > MAX_EMAIL_LEN:
            raise ValueError("invalid email length")
        if not EMAIL_RE.match(v):
            raise ValueError("invalid email format")
        return v


def _client_ip(request: Request) -> str:
    # Caddy sets X-Forwarded-For. Trust first hop only.
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _rate_check(ip: str) -> bool:
    now = time.time()
    bucket = _rate_buckets[ip]
    while bucket and bucket[0] < now - RATE_WINDOW_SEC:
        bucket.popleft()
    if len(bucket) >= RATE_MAX_PER_IP:
        return False
    bucket.append(now)
    return True


def _already_subscribed(email: str) -> bool:
    if not SUBSCRIBERS_PATH.exists():
        return False
    with SUBSCRIBERS_PATH.open("r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if (rec.get("email") or "").lower() == email:
                    return True
            except json.JSONDecodeError:
                continue
    return False


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


@app.post("/api/subscribe", status_code=201)
async def subscribe(payload: SubscribeIn, request: Request) -> dict:
    ip = _client_ip(request)

    if not _rate_check(ip):
        raise HTTPException(status_code=429, detail="rate_limited")

    email = payload.email
    if _already_subscribed(email):
        raise HTTPException(status_code=409, detail="already_subscribed")

    record = {
        "email": email,
        "ip": ip,
        "ua": request.headers.get("user-agent", "")[:300],
        "ref": request.headers.get("referer", "")[:300],
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    with SUBSCRIBERS_PATH.open("a") as f:
        f.write(json.dumps(record) + "\n")

    return {"ok": True}
