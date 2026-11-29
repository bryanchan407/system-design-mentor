"""Tiny stdlib HTTP client + load generator (no third-party dependencies).

Redirects are NOT followed: the checks need to see the 301/302 itself.
"""

import json
import statistics
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


@dataclass
class Response:
    status: int  # 0 = connection error / timeout
    headers: dict[str, str]
    body: str
    elapsed_ms: float
    error: str | None = None

    def json(self):
        try:
            return json.loads(self.body)
        except (ValueError, TypeError):
            return None


def request(method: str, url: str, body: dict | None = None, headers: dict | None = None, timeout: float = 5.0) -> Response:
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"Content-Type": "application/json"} if body is not None else {}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    start = time.perf_counter()
    try:
        with _opener.open(req, timeout=timeout) as r:
            payload = r.read().decode(errors="replace")
            return Response(r.status, {k.lower(): v for k, v in r.headers.items()}, payload, _ms(start))
    except urllib.error.HTTPError as e:  # 3xx (not followed), 4xx, 5xx
        payload = e.read().decode(errors="replace") if e.fp else ""
        return Response(e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, payload, _ms(start))
    except Exception as e:  # connection refused, timeout, ...
        return Response(0, {}, "", _ms(start), error=f"{type(e).__name__}: {e}")


def _ms(start: float) -> float:
    return (time.perf_counter() - start) * 1000


@dataclass
class LoadResult:
    requests: int = 0
    errors: int = 0
    status_counts: dict[int, int] = field(default_factory=dict)
    latencies_ms: list[float] = field(default_factory=list)
    duration_s: float = 0.0

    @property
    def rps(self) -> float:
        return self.requests / self.duration_s if self.duration_s else 0.0

    def pct(self, p: float) -> float:
        if not self.latencies_ms:
            return 0.0
        if len(self.latencies_ms) < 2:
            return self.latencies_ms[0]
        return statistics.quantiles(self.latencies_ms, n=100, method="inclusive")[int(p) - 1]

    @property
    def error_rate(self) -> float:
        return self.errors / self.requests if self.requests else 1.0

    def summary(self) -> dict:
        return {
            "requests": self.requests,
            "duration_s": round(self.duration_s, 2),
            "throughput_rps": round(self.rps, 1),
            "p50_ms": round(self.pct(50), 1),
            "p95_ms": round(self.pct(95), 1),
            "p99_ms": round(self.pct(99), 1),
            "error_rate": round(self.error_rate, 4),
            "status_counts": dict(sorted(self.status_counts.items())),
        }


def run_load(make_request: Callable[[int], Response], is_ok: Callable[[Response], bool],
             concurrency: int = 32, duration_s: float = 8.0) -> LoadResult:
    """Closed-loop load: `concurrency` workers each fire requests back-to-back for `duration_s`."""
    result = LoadResult()
    lock = threading.Lock()
    deadline = time.perf_counter() + duration_s

    def worker(worker_id: int):
        n = 0
        while time.perf_counter() < deadline:
            r = make_request(worker_id * 1_000_000 + n)
            n += 1
            with lock:
                result.requests += 1
                result.status_counts[r.status] = result.status_counts.get(r.status, 0) + 1
                result.latencies_ms.append(r.elapsed_ms)
                if not is_ok(r):
                    result.errors += 1

    start = time.perf_counter()
    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(concurrency)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    result.duration_s = time.perf_counter() - start
    return result
