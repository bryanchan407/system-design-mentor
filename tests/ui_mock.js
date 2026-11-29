// Mock of window.pywebview.api for exercising the desktop UI in a plain browser.
(() => {
  const ev = (e) => window.harness.onEvent(e);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  let configured = false, pending = null;
  const agenda = [
    { index: 0, id: "requirements_estimation", name: "Requirements & estimation", summary: "Pin down requirements and numbers.", why: "Your feed's read volume drives everything.", done: true, current: false, summary_done: "100:1 reads, p99 200 ms", decision_passed: true, check_passed: true, check: "sysdesign.toml exists", decision_file: "decisions/00-requirements_estimation.md", grader_feedback: "", answers: [] },
    { index: 1, id: "data_storage", name: "Data storage & modelling", summary: "Choose a datastore.", why: "Posts and follows have very different access patterns.", done: false, current: true, summary_done: "", decision_passed: false, check_passed: false, check: "data written before a server restart is still readable after it", decision_file: "decisions/01-data_storage.md", grader_feedback: "", answers: [{ question: "Which is the hot query?", answer: "Fetch a user's feed", confidence: 70, reasoning: "Users read far more than they post." }] },
    { index: 2, id: "caching", name: "Caching", summary: "Hot reads from memory.", why: "Celebrity posts are hot keys.", done: false, current: false, decision_passed: false, check_passed: false, check: "load test meets your SLOs", decision_file: "decisions/02-caching.md", answers: [] },
    { index: 3, id: "rate_limiting", name: "Rate limiting & abuse prevention", summary: "Limit clients.", why: "Spam bots.", done: false, current: false, decision_passed: false, check_passed: false, check: "429 on bursts", decision_file: "decisions/03-rate_limiting.md", answers: [] },
  ];
  const status = () => ({ project: "/Users/x/my-app", model: "gemini-4-carbon", phase: "working",
    app: { name: "Feedly", pitch: "A microblog where people follow friends and read a home feed." },
    agenda, notes: [], usage: { input_tokens: 48210, output_tokens: 3120, cached_tokens: 20000, calls: 9 } });
  let decision = "# Decision: Data storage & modelling\n\n## Context\n<!-- ... -->\n\n## Options\n\n### Option A: Postgres\n**Pros:**\n**Cons:**\n";
  window.pywebview = { api: {
    async get_state() { return { configured, has_key: configured, settings: { project: "/Users/x/my-app", model: "gemini-4-carbon", grader_model: "" }, status: configured ? status() : null, busy: false }; },
    async save_settings(key) { await sleep(300); if (!key && !configured) return { ok: false, error: "Enter your Gemini API key." }; configured = true; return { ok: true, state: await this.get_state() }; },
    async choose_project_folder() { return "/Users/x/feedly"; },
    async start() {
      ev({ type: "busy", busy: true }); ev({ type: "thinking" }); await sleep(400);
      ev({ type: "message", role: "mentor", text: "Welcome back! Last time we nailed down **Feedly's** numbers: about `1,000` feed reads/s at peak and a **100:1** read:write ratio.\n\nNow: *data storage*. Before we compare options, a quick check of where you are." });
      ev({ type: "tool", name: "read_file", args: { path: "decisions/00-requirements_estimation.md" }, output: "    1  # Requirements…", is_error: false });
      ev({ type: "question", id: "q1", question: "Feedly's hottest query is \"show me the latest posts from everyone I follow\". Which data model fits it best **at your scale**?", kind: "choice", options: ["Normalized tables + JOIN at read time", "Precomputed feed per user (fan-out on write)", "Document per user holding their posts", "Not sure yet"] });
      await new Promise((r) => (pending = r));
      ev({ type: "thinking" }); await sleep(400);
      ev({ type: "message", role: "mentor", text: "Good instinct, and your reasoning about celebrities is exactly the tension. What happens to fan-out on write when someone with 5M followers posts?" });
      ev({ type: "status" }); ev({ type: "busy", busy: false });
      return { ok: true };
    },
    async answer_request(id, value) { window.__lastAnswer = value; if (pending) { pending(); pending = null; } return { ok: true }; },
    async send(text) { ev({ type: "busy", busy: true }); ev({ type: "message", role: "learner", text }); ev({ type: "thinking" }); await sleep(300);
      ev({ type: "message", role: "mentor", text: "Write that down in your decision record, then submit it." }); ev({ type: "busy", busy: false }); return { ok: true }; },
    async run_check() { ev({ type: "busy", busy: true }); ev({ type: "notice", text: "Running the check against your service…" }); await sleep(300);
      ev({ type: "card", kind: "check", passed: false, pending: true, text: "[data_storage · check: durability] Check PENDING\n      Wrote 20 records. Now RESTART your service, then run the check again." });
      ev({ type: "busy", busy: false }); return { ok: true }; },
    async submit_decision() { ev({ type: "busy", busy: true }); await sleep(300);
      ev({ type: "card", kind: "review", passed: false, text: "Decision record NEEDS REVISION (grader verdict: revise)\n  [x] Identifies the app's main access patterns: yes, feed reads.\n  [ ] Compares at least two datastore types: only Postgres is argued.\n  specific to this app: True\nFeedback: Strong on access patterns. What would a wide-column store buy you for the feed table?" });
      ev({ type: "busy", busy: false }); return { ok: true }; },
    async hint() { return this.send("I'm stuck. Give me the next rung of the hint ladder."); },
    async cancel() { return { ok: true }; },
    async read_decision(i) { return i == null || i === 1 ? { ok: true, path: "decisions/01-data_storage.md", text: decision, editable: true } : { ok: true, path: `decisions/0${i}-x.md`, text: "# done", editable: false }; },
    async save_decision(t) { decision = t; return { ok: true }; },
    async open_path() { return { ok: true }; },
    async open_url() { return { ok: true }; },
  } };
  window.dispatchEvent(new Event("pywebviewready"));
})();
