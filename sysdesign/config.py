"""sysdesign.toml: the learner describes THEIR running service so the generic checks
can test it. The learner writes it during the requirements step: the SLOs in it come
from their own estimates, and the harness then holds them to those numbers."""

import json
import re
import tomllib
import uuid
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_TEMPLATE = """\
# sysdesign.toml: describe your running service so the harness can test it.
# Fill this in during the requirements step. The SLOs below should come from YOUR estimates.

[service]
instances = ["http://localhost:8000"]   # add more URLs when you run several instances
# health = "/healthz"                   # health endpoint (observability)
client_header = "X-Client-Id"            # header that identifies a client (rate limiting)

[slo]
p99_ms = 200           # p99 latency target
min_rps = 100          # throughput the service must sustain
max_error_rate = 0.01
read_ratio = 0.9       # fraction of load-test traffic that is reads

# [auth]               # security_auth: how the checks authenticate
# header = "Authorization"
# value = "Bearer dev-token"

# One [[endpoints]] block per operation. Placeholders in path/body:
#   {rand} = random string    {id} = an id returned by an earlier write (via id_field)
# kind = "write" or "read".  expect = acceptable status codes.

# [[endpoints]]
# name = "create_post"
# method = "POST"
# path = "/posts"
# body = '{"text": "hello {rand}"}'
# kind = "write"
# expect = [201]
# id_field = "id"            # JSON field in the response holding the new id
# rate_limited = true        # this endpoint should be rate limited (rate_limiting)
# auth = false               # requires credentials (security_auth)

# [[endpoints]]
# name = "get_post"
# method = "GET"
# path = "/posts/{id}"
# kind = "read"
# expect = [200]

# [realtime]                 # realtime_delivery: a WebSocket broadcast check
# url = "ws://localhost:8000/ws/{room}"   # {room} is filled in for each test run
# room_from = "create_room"  # optional: a write endpoint whose id_field is the room id
# clients = 50               # simulated users in one room
# p99_ms = 250               # every client must receive a broadcast within this
# How the broadcast is triggered (pick one):
#   default: the first client sends `message`, and every OTHER client must receive it
# message = '{"type": "chat", "text": "{token}"}'
#   or an HTTP endpoint whose body/path contains {token}; ALL clients must receive it:
# trigger = "next_question"

# [tests]
# command = "pytest -q"      # your own tests, used for principles without a generic check
"""


class ConfigError(Exception):
    pass


@dataclass
class Endpoint:
    name: str
    method: str
    path: str
    kind: str
    expect: list[int]
    body: str | None = None
    id_field: str | None = None
    rate_limited: bool = False
    auth: bool = False

    @property
    def needs_id(self) -> bool:
        return "{id}" in self.path or (self.body is not None and "{id}" in self.body)

    def render(self, ident: str | None = None) -> tuple[str, dict | None]:
        def fill(s: str) -> str:
            s = s.replace("{rand}", uuid.uuid4().hex[:12])
            return s.replace("{id}", ident) if ident is not None else s
        path = fill(self.path)
        body = None
        if self.body is not None:
            body = json.loads(fill(self.body))
        return path, body


@dataclass
class Realtime:
    url: str
    clients: int = 50
    p99_ms: float = 250
    message: str = '{"type": "broadcast", "token": "{token}"}'
    trigger: str | None = None  # endpoint name
    room_from: str | None = None  # endpoint name


@dataclass
class Config:
    instances: list[str]
    client_header: str = "X-Client-Id"
    health: str | None = None
    p99_ms: float = 200
    min_rps: float = 100
    max_error_rate: float = 0.01
    read_ratio: float = 0.9
    auth_header: str | None = None
    auth_value: str | None = None
    endpoints: list[Endpoint] = field(default_factory=list)
    test_command: str | None = None
    realtime: Realtime | None = None

    @property
    def writes(self) -> list[Endpoint]:
        return [e for e in self.endpoints if e.kind == "write"]

    @property
    def reads(self) -> list[Endpoint]:
        return [e for e in self.endpoints if e.kind == "read"]

    def auth_headers(self) -> dict:
        return {self.auth_header: self.auth_value} if self.auth_header and self.auth_value else {}


def load(project_dir: Path) -> Config:
    path = project_dir / "sysdesign.toml"
    if not path.exists():
        raise ConfigError("sysdesign.toml not found in the project directory")
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"sysdesign.toml is not valid TOML: {e}")

    svc, slo, auth = data.get("service", {}), data.get("slo", {}), data.get("auth", {})
    instances = [str(u).rstrip("/") for u in svc.get("instances", [])]
    if not instances or not all(re.match(r"^https?://", u) for u in instances):
        raise ConfigError("[service].instances must list at least one http(s) URL")

    endpoints = []
    for i, e in enumerate(data.get("endpoints", [])):
        missing = [k for k in ("name", "method", "path", "kind") if k not in e]
        if missing:
            raise ConfigError(f"endpoint #{i + 1} is missing {missing}")
        if e["kind"] not in ("read", "write"):
            raise ConfigError(f"endpoint {e['name']!r}: kind must be 'read' or 'write'")
        if "body" in e:
            try:
                json.loads(str(e["body"]).replace("{rand}", "x").replace("{id}", "x"))
            except ValueError:
                raise ConfigError(f"endpoint {e['name']!r}: body must be a JSON string")
        endpoints.append(Endpoint(
            name=e["name"], method=e["method"].upper(), path="/" + e["path"].lstrip("/"), kind=e["kind"],
            expect=[int(s) for s in e.get("expect", [200])], body=e.get("body"), id_field=e.get("id_field"),
            rate_limited=bool(e.get("rate_limited", False)), auth=bool(e.get("auth", False)),
        ))
    if any(e.needs_id for e in endpoints) and not any(e.id_field for e in endpoints if e.kind == "write"):
        raise ConfigError("an endpoint uses {id}, so at least one write endpoint needs id_field")

    realtime = None
    rt = data.get("realtime")
    if rt is not None:
        url = str(rt.get("url", ""))
        if not re.match(r"^wss?://", url):
            raise ConfigError("[realtime].url must be a ws:// or wss:// URL")
        names = {e.name for e in endpoints}
        for key in ("trigger", "room_from"):
            if rt.get(key) and rt[key] not in names:
                raise ConfigError(f"[realtime].{key} names an unknown endpoint {rt[key]!r}")
        if "message" in rt and "{token}" not in str(rt["message"]):
            raise ConfigError("[realtime].message must contain {token}")
        realtime = Realtime(url=url, clients=max(2, min(int(rt.get("clients", 50)), 500)),
                            p99_ms=float(rt.get("p99_ms", 250)),
                            message=str(rt.get("message", Realtime.message)),
                            trigger=rt.get("trigger"), room_from=rt.get("room_from"))

    return Config(
        realtime=realtime,
        instances=instances,
        client_header=svc.get("client_header", "X-Client-Id"),
        health=svc.get("health"),
        p99_ms=float(slo.get("p99_ms", 200)),
        min_rps=float(slo.get("min_rps", 100)),
        max_error_rate=float(slo.get("max_error_rate", 0.01)),
        read_ratio=float(slo.get("read_ratio", 0.9)),
        auth_header=auth.get("header"),
        auth_value=auth.get("value"),
        endpoints=endpoints,
        test_command=data.get("tests", {}).get("command"),
    )
