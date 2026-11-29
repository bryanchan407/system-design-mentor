"""The bridge between the desktop UI (JavaScript) and the harness (Python).

pywebview exposes every public method of `DesktopApi` to the page as
`window.pywebview.api.<method>()`, each call running on its own thread. The
harness pushes events to the page with `window.harness.onEvent(...)`.

Questions and approvals block the agent loop's thread until the learner answers
in the UI (a threading.Event per request), like the CLI's input() but in a window.
"""

import json
import os
import platform
import subprocess
import sys
import threading
import uuid
import webbrowser
from pathlib import Path

from ..model import DEFAULT_MODEL, make_client
from ..session import HARNESS_ROOT, Session, load_dotenv, save_api_key

SETTINGS_FILE = HARNESS_ROOT / ".desktop-settings.json"


def _clean_key(raw: str) -> str:
    """Accept common paste mistakes: whitespace, quotes, or a whole `GEMINI_API_KEY=...` line."""
    key = (raw or "").strip()
    for prefix in ("export ", "GEMINI_API_KEY=", "GOOGLE_API_KEY="):
        if key.startswith(prefix):
            key = key[len(prefix):].strip()
    return key.strip("'\"` \t\r\n")
DEFAULT_PROJECT = HARNESS_ROOT / "my-app"


class DesktopApi:
    def __init__(self):
        # Underscored attributes are NOT exposed to JavaScript.
        self._window = None
        self._session: Session | None = None
        self._turn_lock = threading.Lock()
        self._pending: dict[str, dict] = {}  # request id -> {"event": Event, "value": ...}
        self._settings = self._load_settings()
        load_dotenv(HARNESS_ROOT / ".env")

    # ---------- plumbing ----------

    def _load_settings(self) -> dict:
        try:
            return json.loads(SETTINGS_FILE.read_text())
        except (OSError, ValueError):
            return {}

    def _save_settings(self) -> None:
        SETTINGS_FILE.write_text(json.dumps(self._settings, indent=2))

    def _emit(self, event: dict) -> None:
        if self._window is not None:
            self._window.evaluate_js(f"window.harness && window.harness.onEvent({json.dumps(event, default=str)})")

    def _wait_for_ui(self, event: dict, default):
        """Show a request in the UI and block until answer_request() resolves it (or the turn is cancelled)."""
        rid = uuid.uuid4().hex
        slot = {"event": threading.Event(), "value": default}
        self._pending[rid] = slot
        self._emit({**event, "id": rid})
        slot["event"].wait()
        self._pending.pop(rid, None)
        return slot["value"]

    def _ask(self, question: dict) -> dict:
        return self._wait_for_ui({"type": "question", **question}, {"skipped": True})

    def _approve(self, command: str) -> bool:
        return bool(self._wait_for_ui({"type": "approval", "command": command}, False))

    def _make_session(self) -> None:
        project = Path(self._settings.get("project") or DEFAULT_PROJECT)
        model = self._settings.get("model") or DEFAULT_MODEL
        self._session = Session(project, self._emit, self._approve, self._ask, model=model,
                                grader_model=self._settings.get("grader_model") or None)

    def _run_turn(self, fn) -> dict:
        if self._session is None:
            return {"ok": False, "error": "not configured"}
        if not self._turn_lock.acquire(blocking=False):
            return {"ok": False, "error": "busy"}
        try:
            self._emit({"type": "busy", "busy": True})
            fn(self._session)
            return {"ok": True}
        finally:
            self._turn_lock.release()
            self._emit({"type": "busy", "busy": False})

    # ---------- setup & settings ----------

    def get_state(self) -> dict:
        has_key = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
        if self._session is None and has_key and self._settings.get("project"):
            try:
                self._make_session()
            except ValueError:
                pass
        return {
            "configured": self._session is not None,
            "has_key": has_key,
            "settings": {"project": self._settings.get("project") or str(DEFAULT_PROJECT),
                         "model": self._settings.get("model") or DEFAULT_MODEL,
                         "grader_model": self._settings.get("grader_model") or ""},
            "status": self._session.status() if self._session else None,
            "busy": self._turn_lock.locked(),
        }

    def save_settings(self, api_key: str = "", model: str = "", project: str = "", grader_model: str = "") -> dict:
        """Validate the key + model with one cheap API call, then (re)start the session."""
        if self._turn_lock.locked():
            return {"ok": False, "error": "Wait for the mentor to finish (or press Stop) before changing settings."}
        model = (model or DEFAULT_MODEL).strip()
        api_key = _clean_key(api_key)
        old_key = os.environ.get("GEMINI_API_KEY")
        if api_key:
            os.environ["GEMINI_API_KEY"] = api_key
        try:
            # Keep a reference to the client: a temporary one gets garbage-collected, which closes
            # its HTTP connection mid-request ("Cannot send a request, as the client has been closed").
            client = make_client()
            client.models.get(model=model)
        except ValueError:
            return {"ok": False, "error": "Enter your Gemini API key."}
        except Exception as e:  # invalid key, unknown model, no network...
            if old_key is not None:
                os.environ["GEMINI_API_KEY"] = old_key
            elif api_key:
                os.environ.pop("GEMINI_API_KEY", None)
            print(f"[settings] verification failed: {type(e).__name__}: {e}", file=sys.stderr)
            return {"ok": False, "error": self._explain(e, model, typed_key=bool(api_key), saved_key=old_key)}
        if api_key:
            save_api_key(api_key)
        self._settings.update(project=str(Path(project or DEFAULT_PROJECT).expanduser().resolve()),
                              model=model, grader_model=grader_model.strip())
        self._save_settings()
        self._make_session()
        return {"ok": True, "state": self.get_state()}

    @staticmethod
    def _explain(e: Exception, model: str, typed_key: bool, saved_key: str | None) -> str:
        msg = getattr(e, "message", None) or str(e)
        code = getattr(e, "code", None)
        low = msg.lower()
        if "api key" in low or code in (401, 403):
            hint = ("The key in the box was rejected. Clear the box to keep using your saved key."
                    if typed_key and saved_key else "Copy the key again from aistudio.google.com/apikey.")
            return f"Gemini rejected the API key ({msg}). {hint}"
        if code == 404 or "not found" in low or "not supported" in low:
            return f"Your key works, but the model '{model}' isn't available to it ({msg}). Try gemini-3.8-flash."
        if code == 429:
            return f"Your key works but has hit a rate limit or quota ({msg}). Wait a minute and try again."
        if code is None:
            return f"Couldn't reach Gemini. Check your internet connection. ({type(e).__name__}: {msg})"
        return f"Couldn't verify the key and model: {msg}"

    def choose_project_folder(self) -> str | None:
        import webview
        result = self._window.create_file_dialog(webview.FOLDER_DIALOG)
        return result[0] if result else None

    # ---------- conversation ----------

    def start(self) -> dict:
        return self._run_turn(lambda s: s.opening())

    def send(self, text: str) -> dict:
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": "empty"}
        return self._run_turn(lambda s: s.send(text))

    def hint(self) -> dict:
        return self._run_turn(lambda s: s.send("I'm stuck. Give me the next rung of the hint ladder."))

    def submit_decision(self) -> dict:
        return self._run_turn(lambda s: s.submit_decision())

    def run_check(self) -> dict:
        return self._run_turn(lambda s: s.run_check())

    def cancel(self) -> dict:
        if self._session:
            self._session.cancel()
        for slot in list(self._pending.values()):  # release a waiting question/approval
            slot["event"].set()
        return {"ok": True}

    def answer_request(self, request_id: str, value) -> dict:
        slot = self._pending.get(request_id)
        if slot is None:
            return {"ok": False}
        slot["value"] = value
        slot["event"].set()
        return {"ok": True}

    # ---------- decision records (the learner edits these) ----------

    def _decision_file(self, index: int | None) -> Path | None:
        s = self._session
        if s is None:
            return None
        if index is None:
            return s.decision_path()
        from ..state import decision_filename
        agenda = s.store.progress.agenda
        if not 0 <= index < len(agenda):
            return None
        return s.project / decision_filename(index, agenda[index].principle_id)

    def read_decision(self, index: int | None = None) -> dict:
        path = self._decision_file(index)
        if path is None:
            return {"ok": False, "error": "No decision record yet. Agree on an agenda with your mentor first."}
        return {"ok": True, "path": str(path.relative_to(self._session.project)),
                "text": path.read_text() if path.exists() else "",
                "editable": index is None or index == self._session.store.progress.current_index}

    def save_decision(self, text: str) -> dict:
        path = self._decision_file(None)  # only the CURRENT record is writable
        if path is None:
            return {"ok": False, "error": "No current decision record."}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return {"ok": True}

    # ---------- OS integration ----------

    def open_path(self, what: str) -> dict:
        s = self._session
        if s is None:
            return {"ok": False}
        target = {"project": s.project, "decision": s.decision_path(),
                  "config": s.project / "sysdesign.toml"}.get(what)
        if target is None or not target.exists():
            return {"ok": False, "error": f"{what} not found"}
        opener = {"Darwin": ["open"], "Windows": ["cmd", "/c", "start", ""]}.get(platform.system(), ["xdg-open"])
        subprocess.Popen([*opener, str(target)])
        return {"ok": True}

    def open_url(self, url: str) -> dict:
        if isinstance(url, str) and url.startswith(("https://", "http://")):
            webbrowser.open(url)
            return {"ok": True}
        return {"ok": False}
