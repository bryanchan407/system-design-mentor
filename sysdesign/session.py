"""Session: wires model + store + tools + agent loop together for one project.

Both front ends use this: the terminal CLI (__main__.py) and the desktop app
(desktop/). They differ only in the callbacks they pass in:
  emit(event)          show an event (message, tool call, card, error...)
  approve(command)     ask the learner to allow a shell command  -> bool
  ask(question_dict)   show a structured question, wait for it   -> {"answer", "confidence", "reasoning"} | {"skipped": True}
"""

import os
from pathlib import Path
from typing import Callable

from google.genai import errors as genai_errors

from .agent import TurnCancelled, Tutor
from .catalog import BY_ID, CHECK_DESCRIPTIONS
from .model import DEFAULT_MODEL, GeminiChat, generate_json, make_client
from .prompts import SYSTEM_PROMPT
from .state import Store, decision_filename
from .tools import TOOLS, Toolbox

HARNESS_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = HARNESS_ROOT / ".env"


def load_dotenv(*paths: Path) -> None:
    """Minimal .env loader (KEY=VALUE lines). Variables already set in the shell win."""
    for path in paths:
        if not path.is_file():
            continue
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.removeprefix("export ").strip(), value.strip().strip("'\"")
            if key and value and key not in os.environ:
                os.environ[key] = value


def save_api_key(key: str) -> None:
    """Write GEMINI_API_KEY into the harness .env (owner-only permissions) and use it now."""
    key = key.strip()
    lines = ENV_FILE.read_text().splitlines() if ENV_FILE.exists() else []
    lines = [ln for ln in lines if not ln.strip().removeprefix("export ").strip().startswith("GEMINI_API_KEY=")]
    lines.append(f"GEMINI_API_KEY={key}")
    ENV_FILE.write_text("\n".join(lines) + "\n")
    ENV_FILE.chmod(0o600)
    os.environ["GEMINI_API_KEY"] = key
    os.environ.pop("GOOGLE_API_KEY", None)  # the SDK prefers GOOGLE_API_KEY; don't let a stale one win


def is_key_error(e: Exception) -> bool:
    return isinstance(e, genai_errors.ClientError) and e.code in (400, 401, 403) and "key" in str(e.message).lower()


class Session:
    def __init__(self, project_dir: Path, emit: Callable[[dict], None], approve: Callable[[str], bool],
                 ask: Callable[[dict], dict] | None, model: str = DEFAULT_MODEL, grader_model: str | None = None,
                 chat=None, grade_fn=None):
        """Raises ValueError if no API key is configured (unless chat/grade_fn are injected, e.g. in tests)."""
        self.project = project_dir.resolve()
        self.project.mkdir(parents=True, exist_ok=True)
        self.emit = emit
        self.model = model
        self.store = Store(self.project)
        self.grader_usage = {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0, "calls": 0}
        if chat is None or grade_fn is None:
            client = make_client()
            grader = grader_model or model
            chat = chat or GeminiChat(client, model, SYSTEM_PROMPT, TOOLS)
            grade_fn = grade_fn or (lambda system, prompt, schema:
                                    generate_json(client, grader, system, prompt, schema, self.grader_usage))
        self.chat = chat
        self.toolbox = Toolbox(self.project, self.store, approve, grade_fn, ask)
        self.tutor = Tutor(chat, self.toolbox, emit)

    # ---------- actions ----------

    def opening(self) -> None:
        p = self.store.progress
        self.send("I'm back. Where were we?" if (p.app or p.notes) else "Hi! I have an app idea I want to build.",
                  show=False)

    def send(self, text: str, show: bool = True) -> None:
        if show:
            self.emit({"type": "message", "role": "learner", "text": text})
        self._guard(lambda: self.tutor.send(text))
        self.emit({"type": "status"})

    def cancel(self) -> None:
        self.tutor.cancel_requested.set()

    def submit_decision(self) -> None:
        def go():
            self.emit({"type": "notice", "text": "Reviewing your decision record…"})
            result = self.toolbox.review_decision()
            cur = self.store.progress.current
            self.emit({"type": "card", "kind": "review", "text": result, "passed": bool(cur and cur.decision_passed)})
            self.emit({"type": "status"})
            self.tutor.send(f"I submitted my decision record. Review result:\n{result}")
        self._guard(go)
        self.emit({"type": "status"})

    def run_check(self) -> None:
        def go():
            self.emit({"type": "notice", "text": "Running the check against your service…"})
            result = self.toolbox.run_check()
            self.emit({"type": "card", "kind": "check", "text": result,
                       "passed": "Check PASSED" in result, "pending": "Check PENDING" in result})
            self.emit({"type": "status"})
            self.tutor.send(f"I ran the check myself. Result:\n{result}")
        self._guard(go)
        self.emit({"type": "status"})

    def _guard(self, fn) -> None:
        try:
            fn()
        except TurnCancelled:
            self.emit({"type": "notice", "text": "Stopped. That turn was discarded."})
        except ValueError as e:  # e.g. submit before there is an agenda
            self.emit({"type": "notice", "text": str(e)})
        except genai_errors.APIError as e:
            if is_key_error(e):
                self.emit({"type": "error", "kind": "auth", "message": f"Gemini rejected the API key: {e.message}"})
            else:
                self.emit({"type": "error", "kind": "api", "message": f"Gemini API error {e.code}: {e.message}"})

    # ---------- reading state ----------

    def decision_path(self) -> Path | None:
        i = self.store.progress.current_index
        if self.store.progress.phase != "working" or i is None:
            return None
        return self.project / decision_filename(i, self.store.progress.agenda[i].principle_id)

    def usage(self) -> dict:
        m, g = getattr(self.chat, "usage", {}), self.grader_usage
        return {k: m.get(k, 0) + g.get(k, 0) for k in ("input_tokens", "output_tokens", "cached_tokens", "calls")}

    def status(self) -> dict:
        p = self.store.progress
        agenda = []
        for i, item in enumerate(p.agenda):
            pr = BY_ID[item.principle_id]
            agenda.append({
                "index": i, "id": pr.id, "name": pr.name, "summary": pr.summary, "why": item.why,
                "done": item.done, "current": i == p.current_index, "summary_done": item.summary,
                "decision_passed": item.decision_passed, "check_passed": item.check_passed,
                "check": CHECK_DESCRIPTIONS[pr.check] if pr.check else None,
                "decision_file": decision_filename(i, item.principle_id),
                "grader_feedback": item.grader_feedback,
                "answers": [a for a in p.answers if a.get("principle_id") == pr.id],
            })
        return {"project": str(self.project), "model": self.model, "phase": p.phase, "app": p.app,
                "agenda": agenda, "notes": p.notes, "usage": self.usage()}
