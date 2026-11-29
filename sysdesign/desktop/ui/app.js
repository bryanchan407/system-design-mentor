/* System Design Mentor: desktop UI.
   Talks to Python through window.pywebview.api.* (each call returns a Promise).
   Python pushes events to window.harness.onEvent(ev). */
(() => {
  "use strict";
  const $ = (sel) => document.querySelector(sel);
  const api = () => window.pywebview.api;

  let state = null;          // last get_state() result
  let busy = false;
  let thinkingEl = null;
  let drawerIndex = null;    // agenda index shown in the drawer (null = current)
  let decisionDirty = false;
  const pendingQuestions = new Map(); // request id -> transcript card element

  // ---------------- helpers ----------------
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  /** Small, safe markdown renderer: escapes HTML first, then adds a handful of constructs. */
  function md(src) {
    const blocks = [];
    let s = esc(src).replace(/```[\w-]*\n?([\s\S]*?)```/g, (_, code) => { blocks.push(code); return `\u0000${blocks.length - 1}\u0000`; });
    const inline = (t) => t
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>")
      .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" data-external>$1</a>');
    const out = [];
    let list = null;
    const closeList = () => { if (list) { out.push(`</${list}>`); list = null; } };
    for (const raw of s.split("\n")) {
      const line = raw.trimEnd();
      let m;
      if (/^\u0000\d+\u0000$/.test(line.trim())) { closeList(); out.push(line.trim()); continue; }
      if ((m = line.match(/^(#{1,3})\s+(.*)/))) { closeList(); out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); continue; }
      if ((m = line.match(/^\s*[-*]\s+(.*)/))) { if (list !== "ul") { closeList(); out.push("<ul>"); list = "ul"; } out.push(`<li>${inline(m[1])}</li>`); continue; }
      if ((m = line.match(/^\s*\d+[.)]\s+(.*)/))) { if (list !== "ol") { closeList(); out.push("<ol>"); list = "ol"; } out.push(`<li>${inline(m[1])}</li>`); continue; }
      if (!line.trim()) { closeList(); out.push(""); continue; }
      closeList();
      out.push(`<p>${inline(line)}</p>`);
    }
    closeList();
    return out.join("\n").replace(/<\/p>\n<p>/g, "<br>").replace(/\u0000(\d+)\u0000/g, (_, i) => `<pre><code>${blocks[+i]}</code></pre>`);
  }

  const confColor = (v) => v >= 90 ? "var(--pass)" : v >= 70 ? "#84cc16" : v >= 50 ? "var(--warn)" : v >= 30 ? "#f97316" : "var(--fail)";
  const rail = (v) => v == null ? "" : `<div class="rail" title="confidence ${v}"><i style="width:${v}%;background:${confColor(v)}"></i></div>`;
  const fmtTokens = (n) => n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(n);

  const transcript = () => $("#transcript");
  function append(el) {
    const t = transcript();
    const nearBottom = t.scrollHeight - t.scrollTop - t.clientHeight < 120;
    if (thinkingEl && thinkingEl.parentNode) t.insertBefore(el, thinkingEl); else t.appendChild(el);
    if (nearBottom) t.scrollTop = t.scrollHeight;
    return el;
  }
  function div(cls, html) { const d = document.createElement("div"); d.className = cls; d.innerHTML = html; return d; }

  // ---------------- events from Python ----------------
  window.harness = {
    onEvent(ev) {
      switch (ev.type) {
        case "busy": setBusy(ev.busy); break;
        case "thinking": showThinking(); break;
        case "message":
          append(ev.role === "learner"
            ? div("msg learner", `<div class="body">${md(ev.text)}</div>`)
            : div("msg mentor", `<div class="who">Mentor</div><div class="body">${md(ev.text)}</div>`));
          break;
        case "tool": renderTool(ev); break;
        case "card": renderCard(ev.kind, ev.text, ev.passed, ev.pending); break;
        case "notice": append(div("notice", esc(ev.text))); break;
        case "error":
          append(div("card fail err", `<h4>${ev.kind === "auth" ? "API key problem" : "Error"}</h4><div class="lines">${esc(ev.message)}</div>`));
          if (ev.kind === "auth") openSetup(ev.message);
          break;
        case "status": refresh(); break;
        case "question": showQuestion(ev); break;
        case "approval": showApproval(ev); break;
      }
    },
  };

  function showThinking() {
    if (thinkingEl && thinkingEl.parentNode) return;
    thinkingEl = div("thinking", `<span class="dots"><span></span><span></span><span></span></span> Mentor is thinking`);
    transcript().appendChild(thinkingEl);
    transcript().scrollTop = transcript().scrollHeight;
  }
  function hideThinking() { if (thinkingEl) { thinkingEl.remove(); thinkingEl = null; } }

  function setBusy(b) {
    busy = b;
    if (!b) hideThinking();
    $("#send").classList.toggle("hidden", b);
    $("#stop").classList.toggle("hidden", !b);
    for (const id of ["#act-submit", "#act-check", "#act-hint", "#decision-submit"]) $(id).disabled = b;
  }

  const TOOL_LABELS = {
    set_app_profile: "Saved your app profile", set_agenda: "Set the plan", review_decision: "Reviewed your decision record",
    run_check: "Ran the check", complete_principle: "Completed a principle", list_files: "Looked at your files",
    read_file: "Read a file", http_request: "Sent a request to your service", load_test: "Ran a load test",
    save_note: "Saved a note", run_command: "Ran a command",
  };
  function renderTool(ev) {
    if (ev.name === "ask_learner") return; // shown as a question card
    if ((ev.name === "run_check" || ev.name === "review_decision") && !ev.is_error) {
      const t = ev.output;
      renderCard(ev.name === "run_check" ? "check" : "review", t,
        /Check PASSED|ACCEPTED/.test(t) && !/NOT ACCEPTED/.test(t), /Check PENDING/.test(t));
      return;
    }
    let label = TOOL_LABELS[ev.name] || ev.name;
    const a = ev.args || {};
    if (ev.name === "read_file" && a.path) label += `: ${a.path}`;
    if (ev.name === "http_request") label += `: ${a.method || ""} ${a.path || ""}`;
    if (ev.name === "run_command") label += `: ${a.command || ""}`;
    if (ev.name === "complete_principle" && !ev.is_error) { append(div("notice", "✓ Principle complete")); }
    const d = document.createElement("details");
    d.className = "tool" + (ev.is_error ? " error" : "");
    d.innerHTML = `<summary>${esc(label)}${ev.is_error ? " (refused / failed)" : ""}</summary><pre>${esc(ev.output)}</pre>`;
    append(d);
  }

  function renderCard(kind, text, passed, pending) {
    const lines = String(text).split("\n");
    const title = kind === "check" ? (pending ? "Check: next step needed" : passed ? "Check passed" : "Check failed")
                                   : (passed ? "Decision record accepted" : "Decision record needs work");
    const body = lines.map((l) => {
      const cls = /^\s*(PASS|\[x\])/.test(l) ? "ln-pass" : /^\s*(FAIL|\[ \])/.test(l) ? "ln-fail" : /^\s{4,}/.test(l) ? "ln-dim" : "";
      return `<span class="${cls}">${esc(l)}</span>`;
    }).join("\n");
    append(div(`card ${pending ? "pending" : passed ? "pass" : "fail"}`, `<h4>${esc(title)}</h4><pre class="lines">${body}</pre>`));
  }

  // ---------------- structured questions (the dock) ----------------
  function showQuestion(ev) {
    const card = append(div("qcard", `<div class="who">Question</div><div class="q">${md(ev.question)}</div><div class="ans muted">Waiting for your answer…</div>`));
    pendingQuestions.set(ev.id, card);
    hideThinking();

    const dock = $("#dock");
    let selected = null;
    dock.innerHTML = `
      <div class="who">Your mentor asks</div>
      <div class="q">${md(ev.question)}</div>
      ${ev.kind === "choice"
        ? `<div class="options">${ev.options.map((o, i) => `<button class="option" data-i="${i}">${String.fromCharCode(65 + i)}. ${esc(o)}</button>`).join("")}</div>`
        : `<textarea id="q-answer" rows="3" placeholder="Your answer"></textarea>`}
      <div class="conf"><label for="q-conf">Confidence</label><input id="q-conf" type="range" min="0" max="100" step="10" value="50"><output id="q-conf-out">50</output></div>
      <div><label for="q-reason">Think out loud: why do you think so? What are you unsure about?</label>
        <textarea id="q-reason" rows="2" placeholder="Your reasoning, in your own words"></textarea></div>
      <div class="row end"><button id="q-skip" class="btn ghost sm">Skip</button><button id="q-submit" class="btn primary sm">Submit answer</button></div>`;
    dock.classList.remove("hidden");

    dock.querySelectorAll(".option").forEach((b) => b.addEventListener("click", () => {
      dock.querySelectorAll(".option").forEach((x) => x.classList.remove("selected"));
      b.classList.add("selected"); selected = ev.options[+b.dataset.i];
    }));
    const conf = $("#q-conf");
    conf.addEventListener("input", () => { $("#q-conf-out").textContent = conf.value; });
    (dock.querySelector("#q-answer") || dock.querySelector(".option"))?.focus();

    const finish = (value) => {
      api().answer_request(ev.id, value);
      dock.classList.add("hidden"); dock.innerHTML = "";
      card.classList.add("answered");
      card.querySelector(".ans").outerHTML = value.skipped
        ? `<div class="ans muted">Skipped</div>`
        : `<div class="ans"><strong>${esc(value.answer)}</strong>${rail(value.confidence)}<div class="reason">${esc(value.reasoning)}</div></div>`;
      pendingQuestions.delete(ev.id);
      showThinking();
    };
    $("#q-skip").addEventListener("click", () => finish({ skipped: true }));
    $("#q-submit").addEventListener("click", () => {
      const answer = ev.kind === "choice" ? selected : $("#q-answer").value.trim();
      if (!answer) { (dock.querySelector("#q-answer") || dock.querySelector(".option")).focus(); return; }
      finish({ answer, confidence: +conf.value, reasoning: $("#q-reason").value.trim() });
    });
  }

  function showApproval(ev) {
    $("#approval-cmd").textContent = ev.command;
    $("#approval").classList.remove("hidden");
    const done = (ok) => { $("#approval").classList.add("hidden"); api().answer_request(ev.id, ok); };
    $("#approval-allow").onclick = () => done(true);
    $("#approval-deny").onclick = () => done(false);
    $("#approval-deny").focus();
  }

  // ---------------- state rendering ----------------
  async function refresh() {
    state = await api().get_state();
    renderStatus();
  }

  function renderStatus() {
    const st = state && state.status;
    if (!st) return;
    $("#model-chip").textContent = st.model;
    const u = st.usage;
    $("#usage").textContent = `${fmtTokens(u.input_tokens)} in · ${fmtTokens(u.output_tokens)} out`;
    $("#app-name").textContent = st.app ? st.app.name : "";
    $("#app-card").innerHTML = st.app
      ? `<h3>${esc(st.app.name)}</h3><p>${esc(st.app.pitch)}</p>`
      : `<h3>Your app</h3><p>Tell your mentor what you want to build.</p>`;

    const ol = $("#agenda");
    if (!st.agenda.length) {
      ol.innerHTML = `<li class="empty-plan" style="cursor:default">Your plan appears here once you and your mentor agree on which principles matter for your app.</li>`;
    } else {
      ol.innerHTML = st.agenda.map((a) => `
        <li class="${a.done ? "done" : ""} ${a.current ? "current" : ""}" data-index="${a.index}" tabindex="0">
          <div class="name">${esc(a.name)}</div>
          ${a.current ? `<div class="why">${esc(a.why)}</div>
            <div class="gates"><span class="gate ${a.decision_passed ? "ok" : ""}">${a.decision_passed ? "✓" : "○"} Decision</span>
            <span class="gate ${a.check_passed ? "ok" : ""}">${a.check_passed ? "✓" : "○"} ${a.check ? "Check" : "No check"}</span></div>` : ""}
        </li>`).join("");
      ol.querySelectorAll("li[data-index]").forEach((li) => {
        const open = () => openDrawer(+li.dataset.index, "principle");
        li.addEventListener("click", open);
        li.addEventListener("keydown", (e) => { if (e.key === "Enter") open(); });
      });
    }
    const working = st.phase === "working";
    $("#act-decision").disabled = !working;
    $("#act-submit").disabled = busy || !working;
    $("#act-check").disabled = busy || !working;
    if (!$("#drawer").classList.contains("hidden")) renderPrincipleTab();
  }

  // ---------------- drawer ----------------
  function currentIndex() { const a = state?.status?.agenda.find((x) => x.current); return a ? a.index : null; }

  async function openDrawer(index, tab) {
    drawerIndex = index === currentIndex() ? null : index;
    $("#drawer").classList.remove("hidden");
    await loadDecision();
    renderPrincipleTab();
    selectTab(tab);
  }
  function selectTab(tab) {
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === tab));
    $("#tab-decision").classList.toggle("hidden", tab !== "decision");
    $("#tab-principle").classList.toggle("hidden", tab !== "principle");
  }
  async function loadDecision() {
    if (decisionDirty && !confirm("Discard unsaved changes to your decision record?")) return;
    const r = await api().read_decision(drawerIndex);
    const ed = $("#decision-editor");
    if (!r.ok) { $("#decision-path").textContent = ""; ed.value = r.error; ed.readOnly = true; return; }
    $("#decision-path").textContent = r.path;
    ed.value = r.text; ed.readOnly = !r.editable;
    decisionDirty = false; $("#decision-saved").textContent = r.editable ? "" : "read-only (completed)";
    $("#decision-save").disabled = !r.editable; $("#decision-submit").disabled = !r.editable || busy;
  }
  function renderPrincipleTab() {
    const agenda = state?.status?.agenda || [];
    const idx = drawerIndex ?? currentIndex();
    const a = agenda.find((x) => x.index === idx);
    if (!a) { $("#tab-principle").innerHTML = `<p class="muted">No principle selected.</p>`; return; }
    const answers = (a.answers || []).filter((x) => !x.skipped);
    $("#tab-principle").innerHTML = `<div class="pdetail">
      <h3>${esc(a.name)}</h3>
      <p class="muted">${esc(a.summary)}</p>
      <h5>Why it matters for your app</h5><p>${esc(a.why)}</p>
      <h5>How it's verified</h5><p>${esc(a.check || "Your accepted decision record is the gate.")}</p>
      ${a.summary_done ? `<h5>Outcome</h5><p>${esc(a.summary_done)}</p>` : ""}
      ${a.grader_feedback ? `<h5>Latest review</h5><div class="fb">${esc(a.grader_feedback)}</div>` : ""}
      ${answers.length ? `<h5>Your answers</h5>${answers.map((x) => `<div class="qcard answered" style="margin-bottom:8px">
          <div class="q">${md(x.question)}</div><div class="ans"><strong>${esc(x.answer)}</strong>${rail(x.confidence)}
          <div class="reason">${esc(x.reasoning || "")}</div></div></div>`).join("")}` : ""}
    </div>`;
  }
  async function saveDecision() {
    const r = await api().save_decision($("#decision-editor").value);
    if (r.ok) { decisionDirty = false; $("#decision-saved").textContent = "Saved"; }
    else $("#decision-saved").textContent = r.error;
    return r.ok;
  }

  // ---------------- setup ----------------
  function openSetup(errorMsg) {
    const s = state?.settings || {};
    $("#f-model").value = s.model || "gemini-4-carbon";
    $("#f-project").value = s.project || "";
    $("#f-grader").value = s.grader_model || "";
    $("#f-key").value = "";
    $("#f-key").placeholder = state?.has_key ? "A key is saved. Paste a new one to replace it" : "Paste your key";
    $("#setup-error").classList.toggle("hidden", !errorMsg);
    $("#setup-error").textContent = errorMsg || "";
    $("#setup-cancel").classList.toggle("hidden", !state?.configured);
    $("#setup-save").textContent = state?.configured ? "Save" : "Start";
    $("#setup").classList.remove("hidden");
    $("#f-key").focus();
  }

  async function submitSetup(e) {
    e.preventDefault();
    const btn = $("#setup-save");
    btn.disabled = true; const label = btn.textContent; btn.textContent = "Checking…";
    const wasConfigured = !!state?.configured;
    const r = await api().save_settings($("#f-key").value, $("#f-model").value, $("#f-project").value, $("#f-grader").value);
    btn.disabled = false; btn.textContent = label;
    if (!r.ok) { $("#setup-error").textContent = r.error; $("#setup-error").classList.remove("hidden"); return; }
    state = r.state;
    $("#setup").classList.add("hidden");
    showApp(!wasConfigured);
  }

  function showApp(isNewSession) {
    $("#app").classList.remove("hidden");
    renderStatus();
    if (isNewSession) { transcript().innerHTML = ""; api().start(); }
    $("#input").focus();
  }

  // ---------------- wiring ----------------
  function send() {
    const box = $("#input");
    const text = box.value.trim();
    if (!text || busy) return;
    box.value = ""; autosize();
    api().send(text);
  }
  function autosize() { const t = $("#input"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 200) + "px"; }

  function wire() {
    $("#setup-form").addEventListener("submit", submitSetup);
    $("#setup-cancel").addEventListener("click", () => $("#setup").classList.add("hidden"));
    $("#f-browse").addEventListener("click", async () => { const p = await api().choose_project_folder(); if (p) $("#f-project").value = p; });
    $("#btn-settings").addEventListener("click", () => openSetup());

    $("#input").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } });
    $("#input").addEventListener("input", autosize);
    $("#send").addEventListener("click", send);
    $("#stop").addEventListener("click", () => { api().cancel(); $("#dock").classList.add("hidden"); });

    $("#act-decision").addEventListener("click", () => openDrawer(currentIndex(), "decision"));
    $("#act-submit").addEventListener("click", () => api().submit_decision());
    $("#act-check").addEventListener("click", () => api().run_check());
    $("#act-hint").addEventListener("click", () => { if (!busy) api().hint(); });

    $("#drawer-close").addEventListener("click", () => $("#drawer").classList.add("hidden"));
    document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => selectTab(t.dataset.tab)));
    $("#decision-editor").addEventListener("input", () => { decisionDirty = true; $("#decision-saved").textContent = "Unsaved changes"; });
    $("#decision-save").addEventListener("click", saveDecision);
    $("#decision-submit").addEventListener("click", async () => { if (await saveDecision()) api().submit_decision(); });
    document.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "s" && !$("#drawer").classList.contains("hidden")) { e.preventDefault(); saveDecision(); }
    });

    document.querySelectorAll("[data-open]").forEach((b) => b.addEventListener("click", async () => {
      const r = await api().open_path(b.dataset.open);
      if (!r.ok && r.error) append(div("notice", esc(r.error)));
    }));
    // Links open in the system browser, never inside the app window.
    document.addEventListener("click", (e) => {
      const a = e.target.closest("a[href]");
      if (a) { e.preventDefault(); api().open_url(a.href); }
    });
  }

  async function boot() {
    wire();
    state = await api().get_state();
    if (state.busy) setBusy(true);
    if (state.configured) showApp(true); else openSetup();
  }

  if (window.pywebview && window.pywebview.api) boot();
  else window.addEventListener("pywebviewready", boot, { once: true });
})();
