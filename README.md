# System Design Mentor

A learning harness that teaches system design by having you **build your own app idea**. An AI mentor (Google Gemini) works out which system design principles matter for your app. Before you build each part, you have to **evaluate the alternatives in writing**. Then automated checks test your running service against the targets you set.

You write all the code and all the design decisions. The harness gates your progress in code, so you can't skip the thinking.

## How it works

```
1. Intake       Describe your app → the mentor interviews you → picks 5-10 principles for YOUR app
2. For each principle on your agenda:
   a. Explore   Mentor asks questions; you propose the options and trade-offs
   b. Decide    You write decisions/NN-<principle>.md: 2+ options with pros/cons, your choice, why, and when to revisit
                → GATE 1: a structure check in code + an independent grader model scores it against a rubric
   c. Build     You implement it (any language) and describe your service in sysdesign.toml
   d. Verify    → GATE 2: an automated check runs against your live service (refused until gate 1 passes)
   e. Debrief   What breaks at 10x/100x? How do real systems do it?
```

The principle catalog ([catalog.py](sysdesign/catalog.py)) is fixed in code, so the model can't invent topics:

| Principle | How it's verified |
|---|---|
| Requirements & estimation *(always first)* | `sysdesign.toml` declares your SLOs and endpoints |
| API design *(always)* | every endpoint responds as declared |
| Data storage & modelling *(always)* | data survives a restart |
| Caching | load test meets **your** SLOs |
| Unique ID generation | 1,000 concurrent creates, all unique |
| Rate limiting | bursts get 429 + Retry-After; others unaffected |
| Consistency model / Horizontal scaling | data written on one instance is readable on all; limits are global |
| Replication & availability | stop an instance; existing data and writes still work |
| Observability | health endpoint on every instance |
| Authentication & authorization | protected endpoints reject anonymous requests |
| Real-time delivery | N WebSocket clients in one room all receive each broadcast within your p99 target (`[realtime]`) |
| Async processing, partitioning, search, file storage/CDN | your own tests (`[tests].command`) |

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m sysdesign.desktop     # desktop app
```

On first launch the app asks for your Gemini API key (https://aistudio.google.com/apikey), the model and your project folder. It checks the key and model with one API call before saving the key to the git-ignored `.env`.

### The desktop app

- **Plan sidebar:** your app and its agenda, with each principle's two gates (decision ✓, check ✓). Click a principle to see why it matters for your app, how it's verified, your past answers and the latest review.
- **Question cards:** the mentor measures your understanding before teaching, using multiple-choice or open questions. You answer with a **confidence** slider and a **"think out loud"** reasoning field. Your reasoning steers what the mentor teaches next, and answers are saved so they carry across sessions.
- **Decision record editor:** write the current decision record in the side drawer, then press **Save & submit** to send it to the gate. Completed records stay viewable read-only.
- **Run check** tests your live service, and results appear as pass/fail cards. **Hint** moves up the hint ladder one step.
- **Stop** cancels the mentor mid-turn, and the turn is rolled back cleanly. Shell commands the mentor wants to run need your **Allow**.
- A token meter shows usage for the session. Your key, settings and progress stay on your machine.

Inspired by [LearnHarness](https://github.com/amosblomqvist/learnharness): measure before teaching, confidence plus reasoning, a visible plan, and knowledge that carries forward. These are ideas only; no code is shared.

### Terminal version

```bash
cp .env.example .env                 # paste your key after GEMINI_API_KEY=
.venv/bin/python -m sysdesign        # creates ./my-app
```

A variable already exported in your shell takes priority over `.env`. Options: `--project DIR`, `--model` (default `gemini-4-carbon`, or set `SYSDESIGN_MODEL`), `--grader-model`. Commands: `/status`, `/submit`, `/check`, `/hint`, `/help`, `/quit`. Progress lives in `<project>/.sysdesign/progress.json` and is shared by both front ends.

## sysdesign.toml

You describe your running service once, and every generic check uses it. The SLOs are the numbers from **your** requirements record, and the harness holds you to them. A template is created for you. For a filled-in example, see [examples/snip/sysdesign.toml](examples/snip/sysdesign.toml), a small URL shortener in [examples/snip/server.py](examples/snip/server.py).

```toml
[service]
instances = ["http://localhost:8000"]
health = "/healthz"

[slo]
p99_ms = 200
min_rps = 100
read_ratio = 0.9

[[endpoints]]
name = "create_post"
method = "POST"
path = "/posts"
body = '{"text": "hello {rand}"}'
kind = "write"
expect = [201]
id_field = "id"          # lets read endpoints use {id}
rate_limited = true

[[endpoints]]
name = "get_post"
method = "GET"
path = "/posts/{id}"
kind = "read"
expect = [200]
```

## Code map (if you want to learn harness design too)

```
sysdesign/
  __main__.py    terminal front end
  desktop/       desktop front end: api.py (Python↔JS bridge), ui/ (index.html, styles.css, app.js)
  session.py     wires model + tools + agent loop for one project; used by BOTH front ends
  agent.py       provider-neutral agent loop: model turn → run tools → feed results back (emits events, never prints)
  model.py       Gemini adapter (google-genai, manual function calling). The ONLY provider-specific file
  tools.py       tools the mentor can call, and the gates they enforce
  catalog.py     the fixed principle catalog: options, rubrics, check for each
  decisions.py   decision-record templates, structure validation, LLM grader with JSON output
  checks.py      generic checks against your live service
  config.py      sysdesign.toml parsing
  prompts.py     frozen system prompt + state briefings
  state.py       persistent progress (the harness's long-term memory)
  http_client.py stdlib HTTP client + load generator
tests/test_offline.py       46 offline tests: checks, gates, Gemini adapter (no API key needed)
tests/test_realtime.py      7 tests of the WebSocket check against real test servers
tests/test_desktop_api.py   21 headless tests of the desktop bridge (questions, approvals, cancel, editing)
tests/ui_preview.html       the real UI driven by a mock API (serve the repo, open in a browser)
```

Design choices:

- **Gates are code, not prompt.** `run_check` refuses until the decision passes, and `complete_principle` refuses until both gates pass. The grader's "pass" isn't trusted on its own either: code also requires the criteria to be met and the reasoning to be specific to your app.
- **An independent judge.** Decision records are graded in a separate model call that never sees the tutoring conversation, so the mentor can't talk the grader into a pass.
- **No write tool.** The mentor can read your files but never edit them.
- **Swappable model.** Everything Gemini-specific is in `model.py`. Another provider means one new class with the same five methods.
- **Thought signatures.** Gemini 3+ attaches signatures to function calls. The adapter appends the model's content to history unchanged so they're sent back.
- **One core, two front ends.** The agent loop emits events (message, tool, card, question, approval). The terminal prints them and the desktop app renders them. Questions and approvals block the loop until the learner answers, either through `input()` or a card in the window.
- **Guardrails.** Long tool output is truncated, file paths are confined to your project, shell commands need your approval, tool rounds are capped, and an interrupted turn is rolled back.

Note: this uses Gemini's `generate_content` API. Google now also offers a newer Interactions API and calls `generate_content` "legacy", but it's still documented and supported. Moving to it would only change `model.py`.

## Tests

```bash
.venv/bin/python tests/test_offline.py
.venv/bin/python tests/test_desktop_api.py
.venv/bin/python tests/test_realtime.py
python3 -m http.server 8765    # then open http://localhost:8765/tests/ui_preview.html to work on the UI
```

The tests run every generic check against the example app (including restart and failover steps), plus the decision gate, the tool gates, the Gemini adapter (with a fake client) and turn rollback.
