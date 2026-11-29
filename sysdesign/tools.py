"""Tools the mentor can call, and the gates they enforce.

The rules are enforced HERE, in code, not just asked for in the prompt:
  - The agenda can only contain principles from the catalog; required ones are always included.
  - run_check refuses until the decision record for that principle has passed review.
    (You evaluate the trade-offs before you build.)
  - complete_principle refuses until the decision passed AND the check passed.
  - There is no write/edit tool: the learner writes the decision records and the code.
"""

import json
import subprocess
from pathlib import Path
from typing import Callable

from . import checks, config as cfgmod, decisions
from .catalog import BY_ID, REQUIRED_IDS
from .http_client import request
from .prompts import briefing
from .state import AgendaItem, Store, decision_filename

MAX_OUTPUT = 15_000  # chars; long tool output is truncated so it can't flood the context window
IGNORED_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".sysdesign", "target", "dist", "build"}

TOOLS = [
    {
        "name": "set_app_profile",
        "description": "Record the learner's app once you understand it (call again to update). Required before set_agenda.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "pitch": {"type": "string", "description": "One or two sentences: what it does and for whom"},
                "core_features": {"type": "array", "items": {"type": "string"}},
                "scale_assumptions": {"type": "string", "description": "The learner's own guesses: users, usage, growth"},
            },
            "required": ["name", "pitch", "core_features", "scale_assumptions"],
        },
    },
    {
        "name": "set_agenda",
        "description": (
            "Set the ordered list of principles the learner will work through for THEIR app, chosen from the catalog in "
            "your instructions. Pick the 5-10 most relevant, order them the way the app's design would naturally evolve, "
            "and say why each one matters for this app. requirements_estimation must be first, and every required "
            "principle must be included. Only allowed before any principle is completed. Confirm the agenda with the "
            "learner before calling this."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "principle_id": {"type": "string"},
                            "why": {"type": "string", "description": "Why this matters for this specific app"},
                        },
                        "required": ["principle_id", "why"],
                    },
                }
            },
            "required": ["items"],
        },
    },
    {
        "name": "review_decision",
        "description": (
            "Submit the learner's decision record for the current principle to the gate: a structural check, then an "
            "independent grader that scores it against the principle's rubric. Call it when the learner says their record "
            "is ready. Building can't be verified until this passes."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "run_check",
        "description": (
            "Run the current principle's automated check against the learner's running service (configured in their "
            "sysdesign.toml). Refused until the decision record has passed. Some checks have two steps and return "
            "PENDING with instructions for the learner (e.g. restart or stop an instance, then check again)."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "complete_principle",
        "description": (
            "Mark the current principle complete and move to the next one. Refused unless the decision record passed "
            "and the check passed. Call it after the debrief, once the learner can explain why their design works and "
            "what would break it."
        ),
        "parameters": {
            "type": "object",
            "properties": {"summary": {"type": "string", "description": "What they decided and built, in one or two sentences"}},
            "required": ["summary"],
        },
    },
    {
        "name": "ask_learner",
        "description": (
            "Ask the learner a structured question and wait for their answer. The learner also gives a confidence "
            "rating (0-100) and their reasoning in their own words. Use it to measure what they already understand "
            "before teaching a principle, to get a prediction before a load test or check ('what will p99 do?'), and "
            "to make them choose between design options. Their reasoning and confidence matter more than whether the "
            "answer is right: a correct answer at low confidence, or a confident wrong one, tells you what to teach. "
            "Ask one question per call."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "Markdown allowed"},
                "kind": {"type": "string", "enum": ["choice", "open"]},
                "options": {"type": "array", "items": {"type": "string"}, "description": "2-6 options, for kind=choice"},
            },
            "required": ["question", "kind"],
        },
    },
    {
        "name": "list_files",
        "description": "List files in the learner's project directory (recursive, 3 levels).",
        "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "Relative directory, default '.'"}}},
    },
    {
        "name": "read_file",
        "description": "Read a file from the learner's project with line numbers. Read their code and decision records before commenting on them.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "http_request",
        "description": "Send one HTTP request to the learner's running service (redirects not followed) to probe behaviour or reproduce a bug.",
        "parameters": {
            "type": "object",
            "properties": {
                "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]},
                "path": {"type": "string"},
                "body": {"type": "object"},
                "headers": {"type": "object", "additionalProperties": {"type": "string"}},
                "instance": {"type": "integer", "description": "Index into [service].instances, default 0"},
            },
            "required": ["method", "path"],
        },
    },
    {
        "name": "load_test",
        "description": (
            "Load-test the learner's service using the endpoints and read ratio in their sysdesign.toml. Returns throughput, "
            "p50/p95/p99 and error rate, compared with their SLOs. Run it before an optimization (baseline) and after."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "concurrency": {"type": "integer", "description": "1-128, default 32"},
                "duration_s": {"type": "number", "description": "1-30, default 8"},
            },
        },
    },
    {
        "name": "save_note",
        "description": "Save a durable note about the learner (stack, misconceptions, what they struggle with). Conversation history doesn't survive sessions; notes do.",
        "parameters": {"type": "object", "properties": {"note": {"type": "string"}}, "required": ["note"]},
    },
    {
        "name": "run_command",
        "description": "Run a shell command in the project directory; the learner approves each one. Don't start long-running servers.",
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
    },
]


class Toolbox:
    def __init__(self, project_dir: Path, store: Store, approve: Callable[[str], bool],
                 grade_fn: Callable[[str, str, dict], dict], ask: Callable[[dict], dict] | None = None):
        self.root = project_dir.resolve()
        self.store = store
        self.approve = approve
        self.grade_fn = grade_fn
        self.ask = ask  # shows a question card in the UI and blocks until the learner answers

    def run(self, name: str, args: dict) -> tuple[str, bool]:
        """Returns (output, is_error)."""
        fn = getattr(self, f"_{name}", None)
        if fn is None or not isinstance(args, dict):
            return f"Unknown tool or bad input: {name}", True
        try:
            out, is_error = fn(**args)
        except TypeError as e:
            return f"Invalid arguments for {name}: {e}", True
        except Exception as e:
            return f"{type(e).__name__}: {e}", True
        if len(out) > MAX_OUTPUT:
            out = out[:MAX_OUTPUT] + f"\n... [truncated {len(out) - MAX_OUTPUT} chars]"
        return out, is_error

    # ---------- helpers ----------

    def _safe_path(self, path: str) -> Path:
        p = (self.root / path).resolve()  # model-supplied paths are untrusted
        if not p.is_relative_to(self.root):
            raise ValueError("path escapes the project directory")
        return p

    def _current(self) -> tuple[int, AgendaItem]:
        prog = self.store.progress
        i = prog.current_index
        if prog.phase != "working" or i is None:
            raise ValueError(f"no principle in progress (phase: {prog.phase})")
        return i, prog.agenda[i]

    def decision_path(self, index: int) -> Path:
        return self.root / decision_filename(index, self.store.progress.agenda[index].principle_id)

    def _scaffold_current(self) -> None:
        """Create the decision template (and sysdesign.toml) for the current principle if missing."""
        prog = self.store.progress
        i = prog.current_index
        if i is None:
            return
        path = self.decision_path(i)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(decisions.template_for(BY_ID[prog.agenda[i].principle_id], prog.app["name"]))
        toml = self.root / "sysdesign.toml"
        if not toml.exists():
            toml.write_text(cfgmod.CONFIG_TEMPLATE)

    # ---------- workflow tools ----------

    def _set_app_profile(self, name: str, pitch: str, core_features: list, scale_assumptions: str):
        self.store.progress.app = {"name": name, "pitch": pitch, "core_features": [str(f) for f in core_features],
                                   "scale_assumptions": scale_assumptions}
        self.store.save()
        return "App profile saved.", False

    def _set_agenda(self, items: list):
        prog = self.store.progress
        if not prog.app:
            return "Call set_app_profile first.", True
        if any(a.done for a in prog.agenda):
            return "The agenda is locked once a principle is completed.", True
        ids = [str(it.get("principle_id")) for it in items if isinstance(it, dict)]
        problems = []
        unknown = [i for i in ids if i not in BY_ID]
        if unknown:
            problems.append(f"unknown principle ids {unknown}; use ids from the catalog")
        if len(set(ids)) != len(ids):
            problems.append("duplicate principles")
        missing = [r for r in REQUIRED_IDS if r not in ids]
        if missing:
            problems.append(f"missing required principles {missing}")
        if ids and ids[0] != "requirements_estimation":
            problems.append("requirements_estimation must come first")
        if not 4 <= len(ids) <= 10:
            problems.append(f"choose 4-10 principles (got {len(ids)})")
        if problems:
            return "Agenda rejected: " + "; ".join(problems), True
        prog.agenda = [AgendaItem(principle_id=str(it["principle_id"]), why=str(it.get("why", ""))) for it in items]
        self.store.save()
        self._scaffold_current()
        return ("Agenda saved. Created the first decision record template and a sysdesign.toml template.\n\n"
                + briefing(prog, decision_path=self._rel_decision()), False)

    def _rel_decision(self) -> str | None:
        i = self.store.progress.current_index
        return decision_filename(i, self.store.progress.agenda[i].principle_id) if i is not None else None

    def review_decision(self) -> str:
        """Also used directly by the /submit command."""
        i, item = self._current()
        prog = self.store.progress
        p = BY_ID[item.principle_id]
        req_text = None
        if p.id != "requirements_estimation":
            req_idx = next((k for k, a in enumerate(prog.agenda) if a.principle_id == "requirements_estimation"), None)
            if req_idx is not None and self.decision_path(req_idx).exists():
                req_text = self.decision_path(req_idx).read_text()
        result = decisions.review(p, self.decision_path(i), prog.app, req_text, self.grade_fn)
        item.decision_passed = result.passed
        item.grader_feedback = result.render()[:3000]
        self.store.save()
        return result.render()

    def _review_decision(self):
        return self.review_decision(), False

    def run_check(self) -> str:
        """Also used directly by the /check command."""
        _, item = self._current()
        p = BY_ID[item.principle_id]
        if not item.decision_passed:
            return (f"Check refused: the decision record for '{p.name}' hasn't passed review yet. "
                    "Evaluate the trade-offs before building.")
        if p.check is None:
            item.check_passed = True
            self.store.save()
            return "This principle has no automated check; the accepted decision record is the gate."
        result = checks.run_check(p.check, self.root, self.store.progress.scratch)
        item.check_passed = result.passed
        self.store.save()
        return f"[{p.id} · check: {p.check}] " + result.render()

    def _run_check(self):
        return self.run_check(), False

    def _complete_principle(self, summary: str):
        i, item = self._current()
        p = BY_ID[item.principle_id]
        if not item.decision_passed:
            return "Refused: the decision record hasn't passed review.", True
        if p.check and not item.check_passed:
            return "Refused: the automated check hasn't passed.", True
        item.done, item.summary = True, summary
        self.store.save()
        prog = self.store.progress
        if prog.current is None:
            return "Principle complete. That was the last one on the agenda!\n\n" + briefing(prog, decision_path=None), False
        self._scaffold_current()
        return (f"'{p.name}' complete. Created the next decision record template.\n\n"
                + briefing(prog, decision_path=self._rel_decision()), False)

    def _ask_learner(self, question: str, kind: str = "open", options: list | None = None):
        if self.ask is None:
            return "Structured questions aren't available in this interface; ask in plain text.", True
        if kind not in ("choice", "open"):
            return "kind must be 'choice' or 'open'", True
        options = [str(o) for o in (options or [])]
        if kind == "choice" and not 2 <= len(options) <= 6:
            return "a choice question needs 2-6 options", True
        answer = self.ask({"question": question, "kind": kind, "options": options if kind == "choice" else []})
        prog = self.store.progress
        cur = prog.current
        prog.answers = (prog.answers + [{"principle_id": cur.principle_id if cur else None, "question": question,
                                         "kind": kind, "options": options, **answer}])[-200:]
        self.store.save()
        return json.dumps(answer), False

    # ---------- inspection tools ----------

    def _list_files(self, path: str = "."):
        base = self._safe_path(path)
        if not base.is_dir():
            return f"{path} is not a directory", True
        lines = []

        def walk(d: Path, depth: int):
            for child in sorted(d.iterdir()):
                if child.name in IGNORED_DIRS or child.name.startswith("."):
                    continue
                rel = child.relative_to(self.root)
                lines.append(f"{rel}/" if child.is_dir() else f"{rel}  ({child.stat().st_size} bytes)")
                if child.is_dir() and depth < 3:
                    walk(child, depth + 1)

        walk(base, 1)
        return "\n".join(lines) or "(empty)", False

    def _read_file(self, path: str, start_line: int | None = None, end_line: int | None = None):
        p = self._safe_path(path)
        if not p.is_file():
            return f"{path} not found", True
        lines = p.read_text(errors="replace").splitlines()
        s, e = max(1, start_line or 1), min(len(lines), end_line or len(lines))
        return "\n".join(f"{i:>5}  {lines[i - 1]}" for i in range(s, e + 1)) or "(empty file)", False

    def _http_request(self, method: str, path: str, body: dict | None = None, headers: dict | None = None, instance: int = 0):
        cfg = cfgmod.load(self.root)
        if not 0 <= instance < len(cfg.instances):
            return f"instance {instance} isn't configured ({len(cfg.instances)} configured)", True
        base = cfg.instances[instance]
        r = request(method, base + "/" + path.lstrip("/"), body, headers)
        if r.status == 0:
            return f"Request failed: {r.error}. Is the service running at {base}?", True
        shown = {k: v for k, v in r.headers.items() if k in ("location", "content-type", "retry-after", "cache-control")}
        return json.dumps({"status": r.status, "headers": shown, "body": r.body[:3000],
                           "elapsed_ms": round(r.elapsed_ms, 1)}, indent=2), False

    def _load_test(self, concurrency: int = 32, duration_s: float = 8):
        cfg = cfgmod.load(self.root)
        res = checks.check_load(cfg, checks.Harness(cfg), self.root, {},
                                duration_s=max(1.0, min(float(duration_s), 30.0)),
                                concurrency=max(1, min(int(concurrency), 128)))
        return res.render(), False

    def _save_note(self, note: str):
        self.store.progress.notes = (self.store.progress.notes + [note.strip()])[-30:]  # bounded memory
        self.store.save()
        return "Saved.", False

    def _run_command(self, command: str):
        if not self.approve(command):
            return "The learner declined to run this command.", True
        p = subprocess.run(command, shell=True, cwd=self.root, capture_output=True, text=True, timeout=120)
        return f"exit code {p.returncode}\n{p.stdout}{p.stderr}".strip(), p.returncode != 0
