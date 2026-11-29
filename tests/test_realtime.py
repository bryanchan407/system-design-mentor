"""Tests for the WebSocket realtime check, against in-process test servers.
usage: .venv/bin/python tests/test_realtime.py   (no API key needed)"""
import json
import sys
import tempfile
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from websockets.sync.server import serve

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sysdesign import checks

results = []
def expect(cond, label):
    results.append(bool(cond)); print(("ok   " if cond else "FAIL ") + label)

rooms = defaultdict(set)
lock = threading.Lock()
MODE = {"broadcast": True, "delay": 0.0}


def broadcast(room, text):
    if MODE["delay"]:
        time.sleep(MODE["delay"])
    if not MODE["broadcast"]:
        return
    with lock:
        peers = list(rooms[room])
    for ws in peers:
        try:
            ws.send(text)
        except Exception:
            pass


def handler(ws):
    room = ws.request.path.rsplit("/", 1)[-1]
    with lock:
        rooms[room].add(ws)
    try:
        for msg in ws:
            broadcast(room, msg)
    finally:
        with lock:
            rooms[room].discard(ws)


class Http(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/rooms":
            data = json.dumps({"pin": f"r{time.time_ns()}"}).encode()
            self.send_response(201)
        else:  # /rooms/<pin>/next
            room = self.path.split("/")[2]
            broadcast(room, json.dumps({"type": "question", "token": body.get("token")}))
            data = b"{}"
            self.send_response(202)
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


ws_server = serve(handler, "127.0.0.1", 18300)
threading.Thread(target=ws_server.serve_forever, daemon=True).start()
http_server = ThreadingHTTPServer(("127.0.0.1", 18301), Http)
threading.Thread(target=http_server.serve_forever, daemon=True).start()
time.sleep(0.3)

proj = Path(tempfile.mkdtemp())
def run(toml: str):
    (proj / "sysdesign.toml").write_text(toml)
    r = checks.run_check("realtime", proj, {})
    print("   " + r.render().replace("\n", "\n   "))
    return r

BASE = '[service]\ninstances = ["http://127.0.0.1:18301"]\n'
CLIENT_MODE = BASE + '[realtime]\nurl = "ws://127.0.0.1:18300/ws/{room}"\nclients = 40\np99_ms = 250\n'

expect(run(CLIENT_MODE).passed, "client-sent broadcast reaches all 39 peers")
MODE["broadcast"] = False
r = run(CLIENT_MODE)
expect(not r.passed and "0/" in r.render(), "server that never broadcasts fails")
MODE.update(broadcast=True, delay=0.4)
r = run(CLIENT_MODE)
expect(not r.passed and "p99" in r.render() and "FAIL  delivery" in r.render(), "slow broadcast fails the p99 target")
MODE["delay"] = 0.0

TRIGGER_MODE = BASE + '''[realtime]
url = "ws://127.0.0.1:18300/ws/{room}"
room_from = "create_room"
trigger = "next_question"
clients = 30
[[endpoints]]
name = "create_room"
method = "POST"
path = "/rooms"
body = '{}'
kind = "write"
expect = [201]
id_field = "pin"
[[endpoints]]
name = "next_question"
method = "POST"
path = "/rooms/{room}/next"
body = '{"token": "{token}"}'
kind = "write"
expect = [202]
'''
expect(run(TRIGGER_MODE).passed, "HTTP-triggered broadcast to a created room reaches all 30 clients")
r = run(BASE + '[realtime]\nurl = "ws://127.0.0.1:18399/ws/{room}"\nclients = 5\n')
expect(not r.passed and "couldn't connect" in r.render(), "unreachable WebSocket server fails clearly")
r = run(BASE)
expect(not r.passed and "[realtime]" in r.render(), "missing [realtime] section explained")
r = run(BASE + '[realtime]\nurl = "http://x"\n')
expect(not r.passed and "ws://" in r.render(), "bad URL rejected")

print(f"\n{sum(results)}/{len(results)} passed")
