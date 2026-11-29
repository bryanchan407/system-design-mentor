"""Example app: a tiny URL shortener ("Snip"), stdlib only. Used to test the harness checks
and as a worked example of sysdesign.toml.  usage: python server.py PORT DBFILE
"""
import json, re, sqlite3, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT, DB = int(sys.argv[1]), sys.argv[2]
ALPH = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
local = threading.local()
cache, cache_lock = {}, threading.Lock()
pending_clicks, clicks_lock = {}, threading.Lock()
RATE, BURST = 1.0, 10  # tokens/sec, bucket size


def db():
    if not hasattr(local, "c"):
        local.c = sqlite3.connect(DB, timeout=10, isolation_level=None)
        local.c.execute("PRAGMA journal_mode=WAL")
    return local.c


c = db()
c.execute("CREATE TABLE IF NOT EXISTS links (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, clicks INTEGER DEFAULT 0)")
c.execute("CREATE TABLE IF NOT EXISTS buckets (client TEXT PRIMARY KEY, tokens REAL, ts REAL)")


def enc(n):
    s = ""
    while True:
        n, r = divmod(n, 62); s = ALPH[r] + s
        if n == 0: return s


def dec(s):
    n = 0
    for ch in s:
        i = ALPH.find(ch)
        if i < 0: return None
        n = n * 62 + i
        if n > 2**62: return None
    return n


def allow(client):
    con = db()
    con.execute("BEGIN IMMEDIATE")
    row = con.execute("SELECT tokens, ts FROM buckets WHERE client=?", (client,)).fetchone()
    now = time.time()
    tokens = BURST if row is None else min(BURST, row[0] + (now - row[1]) * RATE)
    ok = tokens >= 1
    if ok: tokens -= 1
    con.execute("INSERT OR REPLACE INTO buckets VALUES (?,?,?)", (client, tokens, now))
    con.execute("COMMIT")
    return ok


def flusher():
    while True:
        time.sleep(0.3)
        with clicks_lock:
            batch = dict(pending_clicks); pending_clicks.clear()
        if batch:
            db().executemany("UPDATE links SET clicks = clicks + ? WHERE id = ?", [(v, k) for k, v in batch.items()])


threading.Thread(target=flusher, daemon=True).start()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass

    def send(self, status, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(status)
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers(); self.wfile.write(data)

    def do_POST(self):
        if self.path != "/shorten": return self.send(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length") or 0)
        try: body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError: return self.send(400, {"error": "bad json"})
        url = body.get("url") if isinstance(body, dict) else None
        if not isinstance(url, str) or not re.match(r"^https?://[^\s/$.?#].[^\s]*$", url):
            return self.send(400, {"error": "invalid url"})
        if not allow(self.headers.get("X-Client-Id") or self.client_address[0]):
            return self.send(429, {"error": "slow down"}, {"Retry-After": "1"})
        cur = db().execute("INSERT INTO links (url) VALUES (?)", (url,))
        code = enc(cur.lastrowid)
        self.send(201, {"code": code, "short_url": f"http://localhost:{PORT}/{code}"})

    def do_GET(self):
        if self.path == "/healthz":
            return self.send(200, {"ok": True})
        if self.path.startswith("/stats/"):
            i = dec(self.path[7:])
            row = db().execute("SELECT clicks FROM links WHERE id=?", (i,)).fetchone() if i is not None else None
            return self.send(200, {"clicks": row[0]}) if row else self.send(404, {"error": "not found"})
        i = dec(self.path[1:])
        url = cache.get(i)
        if url is None and i is not None:
            row = db().execute("SELECT url FROM links WHERE id=?", (i,)).fetchone()
            if row:
                url = row[0]
                with cache_lock: cache[i] = url
        if url is None: return self.send(404, {"error": "not found"})
        with clicks_lock: pending_clicks[i] = pending_clicks.get(i, 0) + 1
        self.send(302, None, {"Location": url})


ThreadingHTTPServer.daemon_threads = True
ThreadingHTTPServer.request_queue_size = 256
ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
