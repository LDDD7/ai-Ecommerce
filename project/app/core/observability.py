"""最小可观测性：请求 ID、慢请求日志、错误/慢请求计数。

刻意不引 OpenTelemetry / Prometheus：
- 这个系统是单进程单实例，进程内滑动统计足够回答「现在有没有变慢、错的都在哪」；
- 请求 ID 会回写 `X-Request-ID`，前端报错时能把它抄给后端定位；
- 计数器是进程级（重启归零），不做持久化——持久化会带来写放大，而这里要的是「当下的手感」。
"""

from __future__ import annotations

import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

REQUEST_ID_HEADER = "X-Request-ID"
SLOW_MS = 1000.0
RECENT_MAX = 20
SAMPLE_MAX = 500

log = logging.getLogger("storedoctor.http")


def new_request_id(incoming: str | None = None) -> str:
    """沿用调用方给的 ID（网关/前端透传），否则生成一个短的。"""
    if incoming:
        cleaned = incoming.strip()[:64]
        if cleaned:
            return cleaned
    return uuid.uuid4().hex[:12]


@dataclass
class Recorder:
    """进程内的请求统计（线程安全靠 GIL + 单进程，不做锁）。"""

    requests: int = 0
    errors: int = 0
    slow: int = 0
    started_at: float = field(default_factory=time.time)
    recent: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=RECENT_MAX))
    samples: deque[float] = field(default_factory=lambda: deque(maxlen=SAMPLE_MAX))

    def record(
        self,
        *,
        path: str,
        method: str,
        status: int,
        ms: float,
        request_id: str,
    ) -> None:
        self.requests += 1
        self.samples.append(ms)
        if status >= 500:
            self.errors += 1
        if ms >= SLOW_MS:
            self.slow += 1
            self.recent.append(
                {
                    "request_id": request_id,
                    "path": path,
                    "method": method,
                    "status": status,
                    "ms": round(ms, 1),
                    "at": time.strftime("%H:%M:%S"),
                }
            )
            log.warning(
                "slow request id=%s %s %s %.0fms status=%s", request_id, method, path, ms, status
            )

    def p95(self) -> float | None:
        if not self.samples:
            return None
        ordered = sorted(self.samples)
        idx = min(len(ordered) - 1, max(0, int(round(len(ordered) * 0.95)) - 1))
        return round(ordered[idx], 1)

    def snapshot(self) -> dict[str, Any]:
        return {
            "uptime_s": round(time.time() - self.started_at, 1),
            "requests": self.requests,
            "errors": self.errors,
            "slow": self.slow,
            "error_rate": round(self.errors / self.requests, 4) if self.requests else 0.0,
            "slow_rate": round(self.slow / self.requests, 4) if self.requests else 0.0,
            "p95_ms": self.p95(),
            "slow_threshold_ms": SLOW_MS,
            "recent_slow": list(self.recent),
        }

    def reset(self) -> None:
        self.requests = self.errors = self.slow = 0
        self.started_at = time.time()
        self.recent.clear()
        self.samples.clear()


RECORDER = Recorder()


def snapshot() -> dict[str, Any]:
    return RECORDER.snapshot()
