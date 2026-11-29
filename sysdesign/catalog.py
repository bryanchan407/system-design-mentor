"""The fixed catalog of system design principles.

The model chooses WHICH principles apply to the learner's app and in what order,
but it can only choose from this list, and each principle's rubric and check are
defined here in code, not invented by the model.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Principle:
    id: str
    name: str
    summary: str
    relevant_when: str
    common_options: list[str]  # alternatives a learner should weigh (for the tutor; not a menu to hand over)
    rubric: list[str]  # what a strong decision record addresses (the grader scores against these)
    check: str | None  # generic check in checks.py, or None if only the decision is gated
    required: bool = False  # always on the agenda
    template: str = "decision"  # "decision" or "requirements"
    debrief: list[str] = field(default_factory=list)


PRINCIPLES: list[Principle] = [
    Principle(
        id="requirements_estimation",
        name="Requirements & estimation",
        summary="Pin down what the system must do, its quality targets (SLOs), and back-of-the-envelope load and storage numbers.",
        relevant_when="Always first: every later decision is justified against these numbers.",
        common_options=["functional vs non-functional requirements", "QPS (avg and peak)", "read:write ratio",
                        "storage growth", "latency/availability targets"],
        rubric=[
            "Functional requirements are specific to this app, and something is explicitly out of scope",
            "Non-functional requirements include numeric targets (latency percentile, availability, or throughput)",
            "Estimates derive QPS (average and peak) from stated user/usage assumptions, showing the working",
            "A read:write ratio is estimated and justified",
            "Storage growth is estimated over a stated time horizon",
        ],
        check="config",
        required=True,
        template="requirements",
        debrief=["These numbers are your yardstick: every later trade-off should cite them."],
    ),
    Principle(
        id="api_design",
        name="API design",
        summary="The contract between clients and the service: resources, operations, errors, pagination, idempotency.",
        relevant_when="Always: it shapes everything behind it.",
        common_options=["REST", "GraphQL", "gRPC/RPC", "cursor vs offset pagination", "idempotency keys"],
        rubric=[
            "Considers at least two API styles and picks one with reasons tied to the app's clients",
            "Defines the core endpoints/operations and their error behaviour (status codes)",
            "Addresses pagination or large result sets where relevant",
            "Addresses retries/idempotency for writes",
        ],
        check="smoke",
        required=True,
    ),
    Principle(
        id="data_storage",
        name="Data storage & modelling",
        summary="Choose a datastore and data model that fit the access patterns.",
        relevant_when="Always: the system has state that must survive restarts.",
        common_options=["relational (Postgres/MySQL/SQLite)", "document (MongoDB)", "key-value (Redis/DynamoDB)",
                        "wide-column (Cassandra)", "normalized vs denormalized"],
        rubric=[
            "Identifies the app's main access patterns (the hot queries)",
            "Compares at least two datastore types against those access patterns",
            "Describes the schema/data model and the indexes or keys serving the hot queries",
            "Considers durability (what's lost on a crash) and growth from the estimates",
        ],
        check="durability",
        required=True,
    ),
    Principle(
        id="caching",
        name="Caching",
        summary="Serve hot reads from memory to cut latency and database load.",
        relevant_when="Read-heavy workloads, expensive queries, or hot keys.",
        common_options=["in-process cache", "shared cache (Redis/Memcached)", "CDN/edge", "cache-aside vs read-through vs write-through",
                        "TTL vs explicit invalidation", "LRU/LFU eviction"],
        rubric=[
            "Grounds the need for caching in measurements or the read:write estimate",
            "Chooses what to cache and where (in-process, shared, CDN) with trade-offs",
            "Explains the invalidation/staleness strategy and what staleness this app can tolerate",
            "Considers cache sizing/eviction and the cold-start or stampede case",
        ],
        check="load",
    ),
    Principle(
        id="id_generation",
        name="Unique ID generation",
        summary="Generate unique identifiers safely under concurrency and across machines.",
        relevant_when="The app creates entities whose IDs are exposed or must be unique across servers.",
        common_options=["DB auto-increment", "UUIDv4/UUIDv7", "Snowflake-style IDs", "random + collision check",
                        "hash of content", "ticket server / counter ranges"],
        rubric=[
            "Identifies the concurrency race and how the chosen approach avoids it",
            "Compares approaches on coordination needs, ordering, size, and guessability",
            "Explains how it works with multiple servers",
        ],
        check="unique_ids",
    ),
    Principle(
        id="rate_limiting",
        name="Rate limiting & abuse prevention",
        summary="Protect the system and fair use by limiting how fast clients can act.",
        relevant_when="Public endpoints, expensive operations, or anything spammable.",
        common_options=["fixed window", "sliding window log/counter", "token bucket", "leaky bucket",
                        "per-user vs per-IP vs per-API-key", "gateway vs in-app enforcement"],
        rubric=[
            "Picks limits with numbers justified by normal vs abusive usage for this app",
            "Compares at least two algorithms, including boundary/burst behaviour",
            "Defines the client-facing contract (429, Retry-After)",
            "Says where limiter state lives and what happens with multiple servers",
        ],
        check="rate_limit",
    ),
    Principle(
        id="async_processing",
        name="Asynchronous processing & queues",
        summary="Move slow or failure-prone work off the request path.",
        relevant_when="Notifications, emails, media processing, analytics, fan-out, third-party calls.",
        common_options=["synchronous in-request", "background worker + queue (Redis/SQS/RabbitMQ)", "log/stream (Kafka)",
                        "batching", "retries with backoff + dead-letter queue"],
        rubric=[
            "Identifies which work can be deferred and the latency it removes from the request path",
            "Compares sync vs async (and queue vs stream) for this workload",
            "Addresses failure: retries, idempotency of consumers, poison messages",
            "States the consistency the user sees (when does the result appear?)",
        ],
        check="tests",
    ),
    Principle(
        id="consistency_model",
        name="Consistency model",
        summary="Decide what different readers are allowed to see, and when, after a write.",
        relevant_when="Multiple replicas/servers/caches, collaborative features, money or inventory.",
        common_options=["strong consistency", "eventual consistency", "read-your-writes", "monotonic reads",
                        "CAP / PACELC trade-offs", "conflict resolution (last-write-wins, CRDTs)"],
        rubric=[
            "Names the data in this app where staleness is harmful vs acceptable",
            "Chooses a model per data type with justification",
            "Explains how the implementation achieves it (e.g. read from primary, sticky sessions, versioning)",
        ],
        check="multi_instance",
    ),
    Principle(
        id="horizontal_scaling",
        name="Horizontal scaling & load balancing",
        summary="Run many stateless instances behind a load balancer.",
        relevant_when="Load beyond one machine, or any availability target needing redundancy.",
        common_options=["vertical vs horizontal scaling", "round robin vs least-connections", "sticky sessions",
                        "moving in-process state (sessions, caches, limiters) to shared stores"],
        rubric=[
            "Inventories in-process state that breaks with multiple instances, and the fix for each",
            "Justifies when to scale out vs up using the estimates",
            "Chooses a load-balancing strategy and health-check approach",
        ],
        check="multi_instance",
    ),
    Principle(
        id="partitioning",
        name="Partitioning & sharding",
        summary="Split data across nodes when one database can't hold or serve it.",
        relevant_when="Storage or write throughput beyond a single node (check your estimates first).",
        common_options=["range vs hash partitioning", "consistent hashing", "choice of shard key",
                        "hot partitions", "resharding strategy", "read replicas instead of sharding"],
        rubric=[
            "Shows from the estimates whether sharding is actually needed yet",
            "Chooses a shard key and explains how it handles hot keys",
            "Addresses cross-shard queries and resharding",
        ],
        check="tests",
    ),
    Principle(
        id="replication_availability",
        name="Replication & availability",
        summary="Keep serving when a machine dies.",
        relevant_when="Availability targets above what one machine gives (e.g. 99.9%+).",
        common_options=["primary-replica", "multi-primary", "quorum (leaderless)", "synchronous vs asynchronous replication",
                        "failover (manual vs automatic)", "multi-AZ / multi-region"],
        rubric=[
            "Ties the design to an availability target and what downtime it allows",
            "Compares replication approaches and their data-loss window (RPO) and recovery time (RTO)",
            "Explains what happens during a failover from the user's point of view",
        ],
        check="failover",
    ),
    Principle(
        id="realtime_delivery",
        name="Real-time delivery",
        summary="Push updates to clients as they happen.",
        relevant_when="Chat, live feeds, notifications, collaboration, live dashboards.",
        common_options=["short polling", "long polling", "Server-Sent Events", "WebSockets", "pub/sub fan-out (Redis, Kafka)"],
        rubric=[
            "Compares at least two delivery mechanisms on latency, connection cost, and infrastructure needs",
            "Explains fan-out to many subscribers and across servers",
            "Handles disconnects/reconnects and missed messages",
        ],
        check="realtime",
    ),
    Principle(
        id="search_indexing",
        name="Search & indexing",
        summary="Find things by content rather than by ID.",
        relevant_when="Search boxes, filtering, autocomplete, geo queries.",
        common_options=["database LIKE/full-text index", "dedicated search engine (Elasticsearch/OpenSearch)",
                        "inverted index", "trie for autocomplete", "geohash / quadtree for location"],
        rubric=[
            "Defines the query types and latency needs",
            "Compares building on the primary DB vs a dedicated index",
            "Explains how the index stays in sync with the source of truth",
        ],
        check="tests",
    ),
    Principle(
        id="blob_storage_cdn",
        name="File/media storage & CDN",
        summary="Store large binary objects and serve them efficiently.",
        relevant_when="Images, video, uploads, downloads.",
        common_options=["store in DB vs object storage (S3/GCS)", "pre-signed upload URLs", "CDN caching", "transcoding pipeline"],
        rubric=[
            "Separates metadata from blob storage with justification",
            "Explains the upload path (direct-to-storage vs through the app) and its trade-offs",
            "Addresses delivery (CDN, caching headers) and cost/size from the estimates",
        ],
        check="tests",
    ),
    Principle(
        id="observability",
        name="Observability",
        summary="Know what the system is doing: health, metrics, logs, traces.",
        relevant_when="Anything running in production.",
        common_options=["health checks (liveness/readiness)", "RED/USE metrics", "structured logging",
                        "distributed tracing", "SLO-based alerting"],
        rubric=[
            "Defines the key signals for this app (e.g. latency, errors, saturation of the bottleneck)",
            "Ties alerts to the SLOs from the requirements",
            "Exposes a health endpoint and explains what it checks",
        ],
        check="health",
    ),
    Principle(
        id="security_auth",
        name="Authentication & authorization",
        summary="Know who the caller is and what they may do.",
        relevant_when="User accounts, private data, admin actions.",
        common_options=["sessions + cookies", "JWT", "OAuth/OIDC", "API keys", "RBAC vs per-resource ownership checks"],
        rubric=[
            "Compares at least two authentication approaches for this app's clients",
            "Explains authorization (who can access which resources) and where it is enforced",
            "Addresses token/session revocation and secret storage",
        ],
        check="auth",
    ),
]

BY_ID = {p.id: p for p in PRINCIPLES}
REQUIRED_IDS = [p.id for p in PRINCIPLES if p.required]

CHECK_DESCRIPTIONS = {
    "config": "sysdesign.toml exists and declares service instances, SLO targets, and at least one endpoint",
    "smoke": "every endpoint declared in sysdesign.toml responds with its expected status",
    "durability": "data written before a server restart is still readable after it (two steps)",
    "load": "a mixed read/write load test meets the SLOs declared in sysdesign.toml",
    "unique_ids": "1,000 concurrent creates all return unique IDs that read back correctly",
    "rate_limit": "a burst from one client gets 429 + Retry-After; other clients and reads are unaffected",
    "multi_instance": "with 2+ instances, data written on one is readable on all, and rate limits are global",
    "failover": "after stopping one instance, the others still serve existing data and accept writes (two steps)",
    "health": "the health endpoint returns 200 on every instance",
    "auth": "endpoints marked auth=true reject requests without credentials and accept them with",
    "realtime": "N WebSocket clients join one room; every broadcast reaches all of them within your p99 target",
    "tests": "your own test command from sysdesign.toml passes",
}


def catalog_listing() -> str:
    return "\n".join(f"- {p.id}{' (required)' if p.required else ''}: {p.name}. {p.summary} Relevant when: {p.relevant_when}"
                     for p in PRINCIPLES)


def render_principle(p: Principle, decision_path: str) -> str:
    lines = [
        f"Principle: {p.name} (id: {p.id})",
        f"What it is: {p.summary}",
        f"Alternatives the learner should weigh (draw these out with questions; don't hand over the list): {', '.join(p.common_options)}",
        "Rubric the grader will score the decision record against:",
        *[f"  - {r}" for r in p.rubric],
        f"Decision record file: {decision_path}",
        f"Automated check: {CHECK_DESCRIPTIONS[p.check] if p.check else 'none (the graded decision record is the gate)'}",
    ]
    if p.debrief:
        lines += ["Debrief notes:", *[f"  - {d}" for d in p.debrief]]
    return "\n".join(lines)
