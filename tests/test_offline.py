"""Offline tests for the Gemini/own-app harness. usage: .venv/bin/python tests/test_offline.py  (no API key needed)"""
import shutil, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sysdesign import checks, decisions
from sysdesign.catalog import BY_ID
from sysdesign.state import Store
from sysdesign.tools import Toolbox

results = []
def expect(cond, label):
    results.append((bool(cond), label)); print(("ok   " if cond else "FAIL ") + label)

# ---------- 1. generic checks against the example app ----------
proj = Path(tempfile.mkdtemp())
toml = (ROOT / "examples/snip/sysdesign.toml").read_text().replace("8000", "18100").replace("8001", "18101")
(proj / "sysdesign.toml").write_text(toml)
db = proj / "snip.db"
procs = {}
def start(port):
    procs[port] = subprocess.Popen([sys.executable, str(ROOT / "examples/snip/server.py"), str(port), str(db)]); time.sleep(0.6)
def stop(port):
    procs[port].terminate(); procs[port].wait()
def run(name, scratch=None, show=False):
    r = checks.run_check(name, proj, {} if scratch is None else scratch)
    if show or not r.passed: print(f"   --- {name}: " + r.render().replace("\n", "\n       "))
    return r

expect(run("config").passed, "config check passes on example toml")
expect(not run("smoke").passed, "smoke fails cleanly when server is down")
start(18100); start(18101)
expect(run("smoke").passed, "smoke passes")
sc = {}
expect(run("durability", sc).pending, "durability step 1 pending")
stop(18100); start(18100)
expect(run("durability", sc).passed, "durability passes after restart")
expect(run("load", show=True).passed, "load meets SLOs")
expect(run("unique_ids").passed, "unique ids")
expect(run("rate_limit").passed, "rate limit")
time.sleep(1.5)
expect(run("multi_instance", show=True).passed, "multi-instance consistency + global limit")
expect(run("health").passed, "health")
expect(run("tests").passed, "user tests command")
expect(not run("auth").passed, "auth fails when no endpoints marked auth")
sc = {}
expect(run("failover", sc).pending, "failover step 1 pending")
expect(run("failover", sc).pending, "failover still pending while all up")
stop(18101)
expect(run("failover", sc).passed, "failover passes with one instance down")
stop(18100)
(proj / "sysdesign.toml").write_text("[service]\ninstances=['nope']")
expect("instances" in run("smoke").render(), "bad config gives a clear error")

# ---------- 2. decision gate ----------
p = BY_ID["caching"]
tmpl = decisions.template_for(p, "X")
expect(len(decisions.validate_structure(p, tmpl)) >= 3, "empty template is rejected structurally")
good = """# Decision: Caching
## Context
My feed endpoint gets 50k reads per second at peak versus 500 writes, so the 100:1 ratio from my estimates makes the database the bottleneck.
## Options
### Option A: In-process LRU cache
**Pros:** fastest possible reads, no network hop, trivial to add to each server
**Cons:** each instance warms separately and memory is duplicated across servers
### Option B: Redis shared cache
**Pros:** one shared copy across instances, supports TTLs and eviction policies natively
**Cons:** extra network hop and another piece of infrastructure to operate and monitor
## Decision
Redis shared cache, using cache-aside.
## Why this fits my app
With 6 app servers planned at peak, an in-process cache would hold six copies of the hot posts and each new deploy would start cold. Posts are edited rarely, so a 60 second TTL keeps staleness within what my users tolerate, and the extra 1 ms network hop is well under my 200 ms p99 budget.
## Revisit if
If p99 is dominated by the Redis hop, or hot keys overload one Redis shard, add a small in-process layer.
"""
expect(decisions.validate_structure(p, good) == [], "complete record passes structure")
f = proj / "d.md"; f.write_text(good)
app = {"name": "Feedly", "pitch": "x", "core_features": ["feed"], "scale_assumptions": "1M users"}
calls = []
def grader(verdict, met, specific):
    def fn(system, prompt, schema):
        calls.append(prompt)
        return {"criteria": [{"criterion": r, "met": i < met, "comment": "c"} for i, r in enumerate(p.rubric)],
                "specific_to_app": specific, "verdict": verdict, "feedback": "fb"}
    return fn
expect(decisions.review(p, f, app, "REQS", grader("pass", 4, True)).passed, "grader pass -> accepted")
expect(not decisions.review(p, f, app, None, grader("pass", 2, True)).passed, "too few criteria met -> rejected even if verdict=pass")
expect(not decisions.review(p, f, app, None, grader("pass", 4, False)).passed, "generic (not app-specific) -> rejected")
expect("REQS" in calls[0], "grader sees the requirements record")
f.write_text(tmpl); n = len(calls)
expect(not decisions.review(p, f, app, None, grader("pass", 4, True)).passed and len(calls) == n, "incomplete record never reaches the grader")
req_good = """## Functional requirements
Users can post short text updates, follow other users, and read a reverse-chronological feed of people they follow, plus like posts.
## Non-functional requirements
Feed p99 under 200 ms, 99.9% availability, posts durable once acknowledged.
## Out of scope
Direct messages, video uploads, ads.
## Estimates
1M daily users, each reads the feed 20 times a day = 20M reads/day = 230 reads/s average, about 1,000/s peak. Each user posts 0.2 times a day = 200k posts/day = 2.3 writes/s, so roughly 100:1 reads to writes. 300 bytes per post x 73M posts/year = 22 GB per year.
"""
expect(decisions.validate_structure(BY_ID["requirements_estimation"], req_good) == [], "good requirements record passes structure")

# ---------- 3. tools: gates ----------
proj2 = Path(tempfile.mkdtemp())
store = Store(proj2)
tb = Toolbox(proj2, store, approve=lambda c: False, grade_fn=lambda s, pr, sc: {"criteria": [{"criterion": f"c{i}", "met": True, "comment": ""} for i in range(6)], "specific_to_app": True, "verdict": "pass", "feedback": "good"})
out, err = tb.run("set_agenda", {"items": [{"principle_id": "caching", "why": "x"}]})
expect(err and "set_app_profile" in out, "agenda needs a profile first")
tb.run("set_app_profile", {"name": "Feedly", "pitch": "a feed app", "core_features": ["post", "feed"], "scale_assumptions": "1M DAU"})
out, err = tb.run("set_agenda", {"items": [{"principle_id": "caching", "why": "x"}, {"principle_id": "made_up", "why": "x"}]})
expect(err and "unknown" in out and "requirements_estimation must come first" in out, "bad agenda rejected with reasons")
good_agenda = [{"principle_id": i, "why": "because"} for i in ["requirements_estimation", "api_design", "data_storage", "caching", "rate_limiting"]]
out, err = tb.run("set_agenda", {"items": good_agenda})
expect(not err and (proj2 / "decisions/00-requirements_estimation.md").exists() and (proj2 / "sysdesign.toml").exists(), "agenda accepted, templates scaffolded")
expect("[HARNESS BRIEFING]" in out and "requirements_estimation" in out, "agenda result includes briefing")
out, _ = tb.run("run_check", {})
expect("refused" in out.lower(), "check refused before the decision passes")
out, err = tb.run("complete_principle", {"summary": "x"})
expect(err, "complete refused before gates")
(proj2 / "decisions/00-requirements_estimation.md").write_text(req_good)
out, _ = tb.run("review_decision", {})
expect("ACCEPTED" in out and store.progress.agenda[0].decision_passed, "decision accepted via tool")
out, _ = tb.run("run_check", {})
expect("FAILED" in out, "config check fails on the untouched template toml (no endpoints)")
shutil.copy(ROOT / "examples/snip/sysdesign.toml", proj2 / "sysdesign.toml")
out, _ = tb.run("run_check", {})
expect("PASSED" in out, "config check passes after filling toml")
out, err = tb.run("complete_principle", {"summary": "did reqs"})
expect(not err and (proj2 / "decisions/01-api_design.md").exists() and "api_design" in out, "advanced to next principle")
out, err = tb.run("set_agenda", {"items": good_agenda})
expect(err and "locked" in out, "agenda locked after progress")
out, err = tb.run("read_file", {"path": "../../etc/passwd"})
expect(err, "path escape blocked")
out, err = tb.run("run_command", {"command": "echo hi"})
expect(err and "declined" in out, "run_command respects approval")
store2 = Store(proj2)
expect(store2.progress.current_index == 1 and store2.progress.app["name"] == "Feedly", "progress persists across sessions")

# ---------- 4. Gemini adapter, offline ----------
from google.genai import types
from sysdesign.model import GeminiChat
from sysdesign.tools import TOOLS
class FakeModels:
    def __init__(self, responses): self.responses, self.seen = list(responses), []
    def generate_content(self, model, contents, config):
        self.seen.append([c.model_copy(deep=True) for c in contents]); return self.responses.pop(0)
class FakeClient:
    def __init__(self, responses): self.models = FakeModels(responses)
sig = b"sig123"
r1 = types.GenerateContentResponse(candidates=[types.Candidate(finish_reason="STOP", content=types.Content(role="model", parts=[
    types.Part(text="thinking...", thought=True), types.Part(text="Let me look."),
    types.Part(function_call=types.FunctionCall(id="call-1", name="list_files", args={}), thought_signature=sig)]))])
r2 = types.GenerateContentResponse(candidates=[types.Candidate(finish_reason="STOP", content=types.Content(role="model", parts=[types.Part(text="Done.")]))])
r3 = types.GenerateContentResponse(candidates=[], prompt_feedback=types.GenerateContentResponsePromptFeedback(block_reason="SAFETY"))
fc = FakeClient([r1, r2, r3])
chat = GeminiChat(fc, "gemini-test", "sys", TOOLS)
expect(len(chat.config.tools[0].function_declarations) == len(TOOLS), "tools converted to function declarations")
chat.add_user_text("hi")
t = chat.step()
expect(t.text == "Let me look." and t.tool_calls[0].id == "call-1", "text (thoughts excluded) and call id parsed")
chat.add_tool_results([(t.tool_calls[0], "a.txt", False)])
t2 = chat.step()
sent = fc.models.seen[1]
expect(sent[1].parts[2].thought_signature == sig, "thought signature sent back unchanged")
fr = sent[2].parts[0].function_response
expect(sent[2].role == "user" and fr.id == "call-1" and fr.response == {"output": "a.txt"}, "function response echoes id with output")
expect(t2.text == "Done." and not t2.tool_calls, "final turn parsed")
expect(chat.step().blocked, "blocked prompt reported")
snap = chat.snapshot(); chat.add_user_text("x"); chat.restore(snap)
expect(chat.snapshot() == snap, "snapshot/restore")

# ---------- 5. agent loop rollback ----------
from sysdesign.agent import Tutor
class Boom:
    def __init__(self): self.h = []
    def snapshot(self): return len(self.h)
    def restore(self, n): del self.h[n:]
    def add_user_text(self, t): self.h.append(t)
    def step(self): raise KeyboardInterrupt
tut = Tutor(Boom(), tb, emit=lambda e: None)
try: tut.send("hello")
except KeyboardInterrupt: pass
expect(tut.chat.h == [] and not tut._briefed, "interrupted turn rolled back")

print(f"\n{sum(ok for ok, _ in results)}/{len(results)} passed")
for p_ in procs.values():
    if p_.poll() is None: p_.terminate()
