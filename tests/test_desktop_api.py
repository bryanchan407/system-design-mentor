"""Headless tests for the desktop bridge (no window, no API key).
usage: .venv/bin/python tests/test_desktop_api.py"""
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sysdesign.desktop.api import DesktopApi
from sysdesign.model import ToolCall, Turn
from sysdesign.session import Session

results = []
def expect(cond, label):
    results.append(bool(cond)); print(("ok   " if cond else "FAIL ") + label)


class FakeWindow:
    def __init__(self): self.events = []
    def evaluate_js(self, script):
        self.events.append(json.loads(script[script.index("onEvent(") + 8: -1]))


class FakeChat:
    """Scripted model: first asks a structured question, then replies with text."""
    def __init__(self, turns): self.turns, self.history, self.usage = list(turns), [], {"input_tokens": 10, "output_tokens": 5, "cached_tokens": 0, "calls": 1}
    def add_user_text(self, t): self.history.append(("user", t))
    def add_tool_results(self, r): self.history.append(("tools", [(c.name, out, err) for c, out, err in r]))
    def snapshot(self): return len(self.history)
    def restore(self, n): del self.history[n:]
    def step(self):
        time.sleep(0.05)
        return self.turns.pop(0)


def make(turns):
    api = DesktopApi()
    api._window = FakeWindow()
    proj = Path(tempfile.mkdtemp())
    api._session = Session(proj, api._emit, api._approve, api._ask, chat=FakeChat(turns),
                           grade_fn=lambda s, p, sc: {"criteria": [], "specific_to_app": True, "verdict": "pass", "feedback": ""})
    return api


def answer_when_asked(api, value, kind="question"):
    def run():
        for _ in range(200):
            q = next((e for e in api._window.events if e["type"] == kind), None)
            if q:
                api.answer_request(q["id"], value); return
            time.sleep(0.01)
    threading.Thread(target=run, daemon=True).start()


# 1. structured question round trip
api = make([
    Turn(text="", tool_calls=[ToolCall("c1", "ask_learner", {"question": "SQL or NoSQL?", "kind": "choice", "options": ["SQL", "NoSQL"]})]),
    Turn(text="Interesting. Why that confidence?"),
])
answer_when_asked(api, {"answer": "SQL", "confidence": 70, "reasoning": "joins"})
r = api.send("hello")
types = [e["type"] for e in api._window.events]
expect(r == {"ok": True}, "send returns ok")
expect(types[0] == "busy" and types[-1] == "busy", "busy on/off bracket the turn")
expect("question" in types and "tool" in types, "question event shown, tool event emitted")
q = next(e for e in api._window.events if e["type"] == "question")
expect(q["options"] == ["SQL", "NoSQL"] and q["kind"] == "choice", "question carries options")
tool_out = api._session.chat.history[1][1][0][1]
expect(json.loads(tool_out) == {"answer": "SQL", "confidence": 70, "reasoning": "joins"}, "answer returned to the model")
expect(api._session.store.progress.answers[-1]["confidence"] == 70, "answer persisted in progress")
expect(any(e["type"] == "message" and e["role"] == "learner" for e in api._window.events), "learner message echoed")
expect(any(e["type"] == "message" and "confidence" in e["text"] for e in api._window.events), "mentor reply shown")

# 2. busy lock rejects a concurrent turn
api = make([Turn(text="", tool_calls=[ToolCall("c1", "ask_learner", {"question": "Q?", "kind": "open"})]), Turn(text="done")])
t = threading.Thread(target=lambda: api.send("first")); t.start()
time.sleep(0.2)
expect(api.send("second") == {"ok": False, "error": "busy"}, "second send rejected while busy")
# 3. cancel releases a waiting question and rolls the turn back
api.cancel(); t.join(2)
expect(not t.is_alive(), "cancel releases the blocked question")
expect(api._session.chat.history == [], "cancelled turn rolled back")
expect(any(e["type"] == "notice" and "Stopped" in e["text"] for e in api._window.events), "stop notice shown")

# 4. approval round trip (denied)
api = make([Turn(text="", tool_calls=[ToolCall("c1", "run_command", {"command": "rm -rf /"})]), Turn(text="ok")])
answer_when_asked(api, False, kind="approval")
api.send("run it")
expect("declined" in api._session.chat.history[1][1][0][1], "denied approval reaches the model")

# 5. state + decision record editing
api = make([])
st = api.get_state()
expect(st["configured"] and st["status"]["phase"] == "intake", "get_state reports intake phase")
expect(not api.read_decision()["ok"], "no decision record before an agenda")
tb = api._session.toolbox
tb.run("set_app_profile", {"name": "Feedly", "pitch": "feeds", "core_features": ["feed"], "scale_assumptions": "1M"})
tb.run("set_agenda", {"items": [{"principle_id": i, "why": "w"} for i in ["requirements_estimation", "api_design", "data_storage", "caching"]]})
d = api.read_decision()
expect(d["ok"] and d["editable"] and d["path"].startswith("decisions/00-"), "current decision readable + editable")
expect(api.save_decision("# edited")["ok"] and (api._session.project / d["path"]).read_text() == "# edited", "save_decision writes the current record")
expect(api.read_decision(3)["editable"] is False, "future/past records are read-only")
st = api.get_state()["status"]
expect(len(st["agenda"]) == 4 and st["agenda"][0]["current"], "status lists the agenda")
expect(st["usage"]["input_tokens"] == 10, "usage reported")
expect(api.open_url("javascript:alert(1)") == {"ok": False}, "non-http URLs refused")

print(f"\n{sum(results)}/{len(results)} passed")
