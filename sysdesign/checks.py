"""Generic, objective checks that run against the learner's live service, driven by
the endpoints and SLOs they declare in sysdesign.toml. They work for any app."""

import random
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import config as cfgmod
from .config import Config, ConfigError, Endpoint
from .http_client import Response, request, run_load


@dataclass
class CheckResult:
    passed: bool = True
    lines: list[str] = field(default_factory=list)
    pending: bool = False  # multi-step check waiting on the learner (e.g. "restart your server")
    metrics: dict = field(default_factory=dict)

    def ok(self, msg: str):
        self.lines.append(f"PASS  {msg}")

    def fail(self, msg: str):
        self.lines.append(f"FAIL  {msg}")
        self.passed = False

    def expect(self, cond: bool, msg: str):
        (self.ok if cond else self.fail)(msg)

    def info(self, msg: str):
        self.lines.append(f"      {msg}")

    def render(self) -> str:
        status = "PENDING" if self.pending else ("PASSED" if self.passed else "FAILED")
        out = [f"Check {status}", *self.lines]
        if self.metrics:
            out.append(f"metrics: {self.metrics}")
        return "\n".join(out)


class Harness:
    """Calls the learner's endpoints, filling {id} from ids returned by earlier writes."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.ids: list[str] = []
        self.lock = threading.Lock()

    def call(self, ep: Endpoint, base: str, ident: str | None = None, client: str | None = None,
             with_auth: bool = True) -> Response:
        path, body = ep.render(ident)
        headers = dict(self.cfg.auth_headers()) if with_auth else {}
        headers[self.cfg.client_header] = client or f"check-{uuid.uuid4().hex[:12]}"
        r = request(ep.method, base + path, body, headers)
        if r.status and r.status not in ep.expect and r.error is None:
            r.error = f"unexpected status {r.status}"
        return r

    def write(self, ep: Endpoint, base: str, client: str | None = None) -> tuple[str | None, Response]:
        r = self.call(ep, base, client=client)
        ident = None
        if r.error is None and ep.id_field:
            data = r.json()
            if isinstance(data, dict) and data.get(ep.id_field) is not None:
                ident = str(data[ep.id_field])
                with self.lock:
                    self.ids.append(ident)
        return ident, r

    def read(self, ep: Endpoint, base: str, ident: str | None = None, client: str | None = None) -> Response:
        if ep.needs_id and ident is None:
            ident = random.choice(self.ids) if self.ids else "missing"
        return self.call(ep, base, ident, client)

    def id_writer(self) -> Endpoint | None:
        return next((e for e in self.cfg.writes if e.id_field), None)

    def id_reader(self) -> Endpoint | None:
        return next((e for e in self.cfg.reads if e.needs_id), None)


def _desc(r: Response) -> str:
    return f"{r.status} {r.body[:120]!r}" if r.status else f"no response ({r.error})"


def _reachable(cfg: Config, res: CheckResult, instances: list[str] | None = None) -> bool:
    for base in instances or cfg.instances:
        r = request("GET", base + "/", timeout=3)
        if r.status == 0:
            res.fail(f"can't reach {base} ({r.error}). Is it running? Instances come from sysdesign.toml.")
            return False
    return True


def _need_id_pair(h: Harness, res: CheckResult) -> tuple[Endpoint, Endpoint] | None:
    w, r = h.id_writer(), h.id_reader()
    if not w or not r:
        res.fail("this check needs a write endpoint with id_field and a read endpoint whose path uses {id} "
                 "(e.g. POST /things -> id, GET /things/{id}). Add them to sysdesign.toml.")
        return None
    return w, r


def _poll(fn, timeout: float = 5.0, interval: float = 0.2) -> bool:
    deadline = time.time() + timeout
    while True:
        if fn():
            return True
        if time.time() > deadline:
            return False
        time.sleep(interval)


# ---------------- checks ----------------

def check_config(cfg: Config, h: Harness, project: Path, scratch: dict) -> CheckResult:
    res = CheckResult()
    res.ok(f"sysdesign.toml parsed: {len(cfg.instances)} instance(s), {len(cfg.reads)} read and {len(cfg.writes)} write endpoint(s)")
    res.expect(bool(cfg.endpoints), "at least one endpoint is declared")
    res.info(f"SLOs you committed to: p99 <= {cfg.p99_ms} ms, >= {cfg.min_rps} req/s, errors <= {cfg.max_error_rate:.1%}, "
             f"{cfg.read_ratio:.0%} reads")
    res.info("Make sure these match the targets and estimates in your requirements record. Later checks enforce them.")
    return res


def check_smoke(cfg: Config, h: Harness, project: Path, scratch: dict) -> CheckResult:
    res = CheckResult()
    if not cfg.endpoints:
        res.fail("no endpoints declared in sysdesign.toml")
        return res
    if not _reachable(cfg, res):
        return res
    base = cfg.instances[0]
    for ep in cfg.writes:
        _, r = h.write(ep, base)
        res.expect(r.error is None, f"{ep.method} {ep.path} ({ep.name}) -> {_desc(r)}, expected {ep.expect}")
        if ep.id_field and r.error is None and not h.ids:
            res.fail(f"{ep.name}: response JSON has no {ep.id_field!r} field")
    for ep in cfg.reads:
        r = h.read(ep, base)
        res.expect(r.error is None, f"{ep.method} {ep.path} ({ep.name}) -> {_desc(r)}, expected {ep.expect}")
    return res


def check_durability(cfg: Config, h: Harness, project: Path, scratch: dict) -> CheckResult:
    res = CheckResult()
    pair = _need_id_pair(h, res)
    if not pair or not _reachable(cfg, res):
        return res
    w, rd = pair
    base = cfg.instances[0]
    seeded = scratch.get("durability_ids")
    if not seeded:
        seeded = [i for i in (h.write(w, base)[0] for _ in range(20)) if i]
        if len(seeded) < 20:
            res.fail(f"only {len(seeded)}/20 writes succeeded")
            return res
        unreadable = [i for i in seeded if h.read(rd, base, i).error]
        if unreadable:
            res.fail(f"{len(unreadable)} records can't be read back even before a restart")
            return res
        scratch["durability_ids"] = seeded
        res.passed, res.pending = False, True
        res.info("Wrote 20 records. Now RESTART your service (stop the process(es) and start again), then run the check again.")
        return res
    del scratch["durability_ids"]
    lost = [i for i in seeded if h.read(rd, base, i).error]
    res.expect(not lost, f"{len(seeded) - len(lost)}/{len(seeded)} records survived the restart"
               + (" (the next run writes fresh records)" if lost else ""))
    return res


def check_load(cfg: Config, h: Harness, project: Path, scratch: dict, duration_s: float = 8, concurrency: int = 32) -> CheckResult:
    res = CheckResult()
    if not cfg.endpoints or not _reachable(cfg, res):
        if not cfg.endpoints:
            res.fail("no endpoints declared")
        return res
    base = cfg.instances[0]
    w = h.id_writer()
    if w:
        for _ in range(30):
            h.write(w, base)
    reads, writes = cfg.reads, cfg.writes
    read_ratio = cfg.read_ratio if reads and writes else (1.0 if reads else 0.0)
    hot = list(h.ids)
    weights = [1 / (i + 1) for i in range(len(hot))]  # power-law popularity: a few records get most traffic

    def make(_: int) -> Response:
        if random.random() < read_ratio:
            ep = random.choice(reads)
            ident = random.choices(hot, weights)[0] if ep.needs_id and hot else None
            return h.read(ep, base, ident)
        return h.write(random.choice(writes), base)[1]  # each write uses a fresh client id

    load = run_load(make, lambda r: r.error is None, concurrency=concurrency, duration_s=duration_s)
    s = load.summary()
    res.metrics = s
    res.expect(s["p99_ms"] <= cfg.p99_ms, f"p99 {s['p99_ms']} ms (your SLO: <= {cfg.p99_ms})")
    res.expect(s["throughput_rps"] >= cfg.min_rps, f"throughput {s['throughput_rps']} req/s (your SLO: >= {cfg.min_rps})")
    res.expect(s["error_rate"] <= cfg.max_error_rate, f"error rate {s['error_rate']:.2%} (your SLO: <= {cfg.max_error_rate:.1%})")
    return res


def check_unique_ids(cfg: Config, h: Harness, project: Path, scratch: dict) -> CheckResult:
    res = CheckResult()
    w = h.id_writer()
    if not w:
        res.fail("needs a write endpoint with id_field in sysdesign.toml")
        return res
    if not _reachable(cfg, res):
        return res
    base = cfg.instances[0]
    with ThreadPoolExecutor(50) as pool:
        ids = [i for i, _ in pool.map(lambda _: h.write(w, base), range(1000))]
    got = [i for i in ids if i]
    res.expect(len(got) == 1000, f"{len(got)}/1000 concurrent creates succeeded")
    res.expect(len(set(got)) == len(got), f"{len(set(got))} unique ids ({len(got) - len(set(got))} duplicates)")
    rd = h.id_reader()
    if rd and got:
        with ThreadPoolExecutor(50) as pool:
            bad = sum(1 for r in pool.map(lambda i: h.read(rd, base, i), set(got)) if r.error)
        res.expect(bad == 0, f"{len(set(got)) - bad}/{len(set(got))} ids read back via {rd.name}")
    return res


def _limit_probe(h: Harness, ep: Endpoint, base: str, client: str, cap: int = 100) -> int | None:
    for n in range(cap):
        if h.write(ep, base, client=client)[1].status == 429:
            return n
    return None


def check_rate_limit(cfg: Config, h: Harness, project: Path, scratch: dict) -> CheckResult:
    res = CheckResult()
    ep = next((e for e in cfg.endpoints if e.rate_limited), None)
    if not ep:
        res.fail("mark the endpoint you rate limit with rate_limited = true in sysdesign.toml")
        return res
    if not _reachable(cfg, res):
        return res
    base = cfg.instances[0]
    spammer = f"spammer-{uuid.uuid4().hex[:8]}"
    statuses, retry_after = [], None
    for _ in range(60):
        r = h.write(ep, base, client=spammer)[1] if ep.kind == "write" else h.read(ep, base, client=spammer)
        statuses.append(r.status)
        if r.status == 429 and retry_after is None:
            retry_after = r.headers.get("retry-after")
    limited, allowed = statuses.count(429), sum(1 for s in statuses if s in ep.expect)
    res.metrics = {"burst_allowed": allowed, "burst_429": limited}
    res.expect(limited > 0, f"burst of 60 from one client: {allowed} allowed, {limited} got 429")
    res.expect(allowed > 0, "the client was allowed some requests before being limited")
    if limited:
        res.expect(bool(retry_after), f"429 responses include Retry-After (got {retry_after!r})")
    other = h.write(ep, base)[1] if ep.kind == "write" else h.read(ep, base)
    res.expect(other.error is None, f"a different client is unaffected ({_desc(other)})")
    unlimited_reads = [e for e in cfg.reads if not e.rate_limited]
    if unlimited_reads:
        rd = unlimited_reads[0]
        throttled = sum(1 for _ in range(50) if h.read(rd, base, client=spammer).status == 429)
        res.expect(throttled == 0, f"{rd.name} isn't throttled by the limit ({throttled}/50 got 429)")
    return res


def check_multi_instance(cfg: Config, h: Harness, project: Path, scratch: dict) -> CheckResult:
    res = CheckResult()
    if len(cfg.instances) < 2:
        res.fail("run 2+ instances and list them all in [service].instances in sysdesign.toml")
        return res
    pair = _need_id_pair(h, res)
    if not pair or not _reachable(cfg, res):
        return res
    w, rd = pair
    misses = 0
    for origin in cfg.instances:
        ident, r = h.write(w, origin)
        if not ident:
            res.fail(f"write on {origin} failed: {_desc(r)}")
            return res
        for other in cfg.instances:
            if not _poll(lambda: h.read(rd, other, ident).error is None, timeout=5):
                misses += 1
                res.info(f"record written on {origin} not readable on {other} within 5s")
    res.expect(misses == 0, "a record written on any instance is readable on every instance (within 5s)")

    ep = next((e for e in cfg.writes if e.rate_limited), None)
    if ep:
        limit = _limit_probe(h, ep, cfg.instances[0], f"probe-{uuid.uuid4().hex[:8]}")
        if limit is None:
            res.fail(f"couldn't trigger the rate limit on {ep.name} within 100 requests")
        else:
            client, n = f"global-{uuid.uuid4().hex[:8]}", len(cfg.instances)
            allowed = sum(1 for i in range(limit * n + 4)
                          if h.write(ep, cfg.instances[i % n], client=client)[1].status in ep.expect)
            res.metrics.update(single_instance_limit=limit, allowed_across_instances=allowed)
            res.expect(allowed <= max(limit * 1.5, limit + 2),
                       f"rate limit is global: {allowed} allowed across {n} instances "
                       f"(limit {limit}; per-instance limiters would allow ~{limit * n})")
    return res


def check_failover(cfg: Config, h: Harness, project: Path, scratch: dict) -> CheckResult:
    res = CheckResult()
    if len(cfg.instances) < 2:
        res.fail("run 2+ instances and list them all in [service].instances in sysdesign.toml")
        return res
    pair = _need_id_pair(h, res)
    if not pair:
        return res
    w, rd = pair
    seeded = scratch.get("failover_ids")
    if not seeded:
        if not _reachable(cfg, res):
            return res
        seeded = [i for i in (h.write(w, cfg.instances[k % len(cfg.instances)])[0] for k in range(10)) if i]
        if len(seeded) < 10:
            res.fail(f"only {len(seeded)}/10 writes succeeded with all instances up")
            return res
        scratch["failover_ids"] = seeded
        res.passed, res.pending = False, True
        res.info("Wrote 10 records with all instances up. Now STOP ONE instance (simulate a crash; if you have a "
                 "primary database, that's the interesting one), then run the check again.")
        return res
    up = [b for b in cfg.instances if request("GET", b + "/", timeout=3).status != 0]
    if len(up) == len(cfg.instances):
        res.passed, res.pending = False, True
        res.info("All instances are still up. Stop one, then run the check again.")
        return res
    del scratch["failover_ids"]
    if not up:
        res.fail("every instance is down. Stop only one.")
        return res
    res.info(f"{len(cfg.instances) - len(up)} instance(s) down, {len(up)} up")
    lost = [i for i in seeded if not any(h.read(rd, b, i).error is None for b in up)]
    res.expect(not lost, f"{len(seeded) - len(lost)}/{len(seeded)} existing records still readable")
    ident, r = h.write(w, up[0])
    res.expect(ident is not None, f"new writes still succeed on a surviving instance ({_desc(r)})")
    return res


def check_health(cfg: Config, h: Harness, project: Path, scratch: dict) -> CheckResult:
    res = CheckResult()
    if not cfg.health:
        res.fail("set [service].health in sysdesign.toml (e.g. \"/healthz\")")
        return res
    for base in cfg.instances:
        r = request("GET", base + cfg.health, timeout=3)
        res.expect(r.status == 200, f"{base}{cfg.health} -> {_desc(r)}")
    return res


def check_auth(cfg: Config, h: Harness, project: Path, scratch: dict) -> CheckResult:
    res = CheckResult()
    protected = [e for e in cfg.endpoints if e.auth]
    if not protected:
        res.fail("mark protected endpoints with auth = true in sysdesign.toml")
        return res
    if not cfg.auth_headers():
        res.fail("add an [auth] section (header and value) so the check can authenticate")
        return res
    if not _reachable(cfg, res):
        return res
    base = cfg.instances[0]
    w = h.id_writer()
    if w:
        h.write(w, base)
    for ep in protected:
        ident = random.choice(h.ids) if ep.needs_id and h.ids else None
        anon = h.call(ep, base, ident, with_auth=False)
        res.expect(anon.status in (401, 403), f"{ep.name} without credentials -> {_desc(anon)} (expected 401/403)")
        authed = h.call(ep, base, ident)
        res.expect(authed.error is None, f"{ep.name} with credentials -> {_desc(authed)} (expected {ep.expect})")
    return res


def check_tests(cfg: Config, h: Harness, project: Path, scratch: dict) -> CheckResult:
    res = CheckResult()
    if not cfg.test_command:
        res.fail("this principle is verified by your own tests: set [tests].command in sysdesign.toml")
        return res
    try:
        p = subprocess.run(cfg.test_command, shell=True, cwd=project, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        res.fail("tests timed out after 10 minutes")
        return res
    res.expect(p.returncode == 0, f"`{cfg.test_command}` exited {p.returncode}")
    tail = (p.stdout + p.stderr).strip().splitlines()[-25:]
    res.lines += [f"      | {line}" for line in tail]
    return res


def check_realtime(cfg: Config, h: Harness, project: Path, scratch: dict, rounds: int = 3) -> CheckResult:
    """Connect N WebSocket clients to one room, broadcast a unique token, and measure how fast
    every client receives it. Repeated for a few rounds; p99 over all deliveries."""
    from dataclasses import replace
    from websockets.sync.client import connect

    res = CheckResult()
    rt = cfg.realtime
    if rt is None:
        res.fail("add a [realtime] section to sysdesign.toml (see the template comments)")
        return res
    by_name = {e.name: e for e in cfg.endpoints}

    room = f"check-{uuid.uuid4().hex[:8]}"
    if rt.room_from:
        if not _reachable(cfg, res):
            return res
        ident, r = h.write(by_name[rt.room_from], cfg.instances[0])
        if not ident:
            res.fail(f"couldn't create a room with {rt.room_from}: {_desc(r)}")
            return res
        room = ident
    url = rt.url.replace("{room}", room)

    inbox: list[list[tuple[float, str]]] = [[] for _ in range(rt.clients)]
    stop = threading.Event()

    def open_client(i: int):
        try:
            return connect(url, open_timeout=5, additional_headers={cfg.client_header: f"rt-{i}", **cfg.auth_headers()})
        except Exception as e:
            return e

    with ThreadPoolExecutor(32) as pool:
        conns = list(pool.map(open_client, range(rt.clients)))
    failed = [c for c in conns if isinstance(c, Exception)]
    if failed:
        res.fail(f"{len(failed)}/{rt.clients} clients couldn't connect to {url} ({type(failed[0]).__name__}: {failed[0]})")
        for c in conns:
            if not isinstance(c, Exception):
                c.close()
        return res
    res.ok(f"{rt.clients} clients connected to room {room!r}")

    def reader(i: int, ws):
        while not stop.is_set():
            try:
                msg = ws.recv(timeout=0.5)
            except TimeoutError:
                continue
            except Exception:
                return
            inbox[i].append((time.perf_counter(), msg if isinstance(msg, str) else msg.decode(errors="replace")))

    readers = [threading.Thread(target=reader, args=(i, ws), daemon=True) for i, ws in enumerate(conns)]
    for t in readers:
        t.start()
    time.sleep(0.2)  # let servers finish join handling

    latencies, missing = [], 0
    try:
        for _ in range(rounds):
            token = uuid.uuid4().hex
            if rt.trigger:
                ep = by_name[rt.trigger]
                ep = replace(ep, path=ep.path.replace("{token}", token),
                             body=ep.body.replace("{token}", token).replace("{room}", room) if ep.body else ep.body)
                ep = replace(ep, path=ep.path.replace("{room}", room))
                receivers = range(rt.clients)
                t0 = time.perf_counter()
                r = h.call(ep, cfg.instances[0])
                if r.error:
                    res.fail(f"trigger {ep.name} failed: {_desc(r)}")
                    return res
            else:
                receivers = range(1, rt.clients)
                t0 = time.perf_counter()
                conns[0].send(rt.message.replace("{token}", token))
            deadline = t0 + 5
            pending = set(receivers)
            while pending and time.perf_counter() < deadline:
                for i in list(pending):
                    hit = next((ts for ts, m in inbox[i] if token in m), None)
                    if hit is not None:
                        latencies.append((hit - t0) * 1000)
                        pending.discard(i)
                time.sleep(0.005)
            missing += len(pending)
    finally:
        stop.set()
        for ws in conns:
            ws.close()

    expected = rounds * (rt.clients if rt.trigger else rt.clients - 1)
    lat = sorted(latencies)
    p50 = lat[len(lat) // 2] if lat else 0
    p99 = lat[max(0, int(len(lat) * 0.99) - 1)] if lat else 0
    res.metrics = {"deliveries": len(lat), "expected": expected, "p50_ms": round(p50, 1), "p99_ms": round(p99, 1)}
    res.expect(missing == 0, f"{len(lat)}/{expected} broadcasts delivered within 5s across {rounds} rounds")
    if lat:
        res.expect(p99 <= rt.p99_ms, f"delivery p99 {p99:.1f} ms (your target: <= {rt.p99_ms})")
    return res


def run_check(name: str, project: Path, scratch: dict) -> CheckResult:
    fn = globals().get(f"check_{name}")
    if fn is None:
        return CheckResult(False, [f"FAIL  unknown check {name!r}"])
    try:
        cfg = cfgmod.load(project)
    except ConfigError as e:
        return CheckResult(False, [f"FAIL  {e}"])
    return fn(cfg, Harness(cfg), project, scratch)
