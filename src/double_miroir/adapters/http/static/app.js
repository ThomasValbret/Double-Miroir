/* Double-Miroir SPA — login-at-start, RSA-OAEP password envelope, chat/settings/providers/library */
(() => {
  const state = {
    token: localStorage.getItem("dm_token") || "",
    pubkey: "",
    profile: null,
    conversationId: localStorage.getItem("dm_conversation_id") || null,
    projectId: localStorage.getItem("dm_project_id") || null,
    artifacts: [],
    activeArtifactId: null,
    railArtifactId: null,
    activeRunId: null,
    activeEs: null,
    lastProvider: localStorage.getItem("dm_provider") || "",
  };

  function persistWorkspace() {
    if (state.conversationId) localStorage.setItem("dm_conversation_id", state.conversationId);
    else localStorage.removeItem("dm_conversation_id");
    if (state.projectId) localStorage.setItem("dm_project_id", state.projectId);
    else localStorage.removeItem("dm_project_id");
    if (state.lastProvider) localStorage.setItem("dm_provider", state.lastProvider);
    if (state.activeRunId) localStorage.setItem("dm_active_run_id", state.activeRunId);
    else localStorage.removeItem("dm_active_run_id");
  }

  function setChatStatus(text) {
    const el = $("#chat-status");
    if (el) el.textContent = text || "";
  }

  function setChatError(text) {
    const el = $("#chat-error");
    if (!el) return;
    if (!text) {
      el.hidden = true;
      el.textContent = "";
      return;
    }
    el.hidden = false;
    el.textContent = text;
  }

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => [...document.querySelectorAll(sel)];

  async function api(path, opts = {}) {
    const headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    if (state.token) headers.Authorization = `Bearer ${state.token}`;
    if (opts.json) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }
    const res = await fetch(path, { ...opts, headers, credentials: "same-origin" });
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text }; }
    if (!res.ok) throw new Error((data && data.error) || res.statusText);
    return data;
  }

  async function loadPubkey() {
    const data = await api("/auth/pubkey");
    state.pubkey = data.public_key_pem;
  }

  function encryptPassword(password) {
    if (!window.JSEncrypt) throw new Error("JSEncrypt missing");
    const enc = new JSEncrypt();
    enc.setPublicKey(state.pubkey);
    const cipher = enc.encrypt(password);
    if (!cipher) throw new Error("encryption failed");
    // JSEncrypt returns standard base64; server expects urlsafe — normalize.
    return cipher.replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "") +
      "==".slice((cipher.length * 3) % 4); // keep padding via urlsafe decode tolerance
  }

  // Prefer raw base64url without breaking OAEP ciphertext.
  function encryptPasswordB64(password) {
    const enc = new JSEncrypt();
    enc.setPublicKey(state.pubkey);
    const cipher = enc.encrypt(password);
    if (!cipher) throw new Error("encryption failed");
    // Convert std base64 → urlsafe base64 for Python urlsafe_b64decode
    return cipher.replace(/\+/g, "-").replace(/\//g, "_");
  }

  function showApp() {
    $("#view-login").hidden = true;
    $("#view-app").hidden = false;
  }
  function showLogin() {
    $("#view-login").hidden = false;
    $("#view-app").hidden = true;
  }

  async function afterAuth(data) {
    state.token = data.token;
    state.profile = data.profile;
    localStorage.setItem("dm_token", state.token);
    showApp();
    await bootstrapWorkspace();
    await refreshProviders();
    await refreshLibrary();
    await refreshArtifacts();
    await refreshCapabilities();
    await loadPrompts();
  }

  async function reattachActiveRun() {
    const runId = localStorage.getItem("dm_active_run_id") || state.activeRunId;
    if (!runId || !state.conversationId) return;
    try {
      const run = await api(`/runs/${runId}`);
      const terminal = ["COMPLETE", "FAILED", "CANCELLED", "BUDGET_EXCEEDED"];
      if (!run || terminal.includes(String(run.state || "").toUpperCase())) {
        state.activeRunId = null;
        persistWorkspace();
        return;
      }
      // UI resume ≠ inference resume: re-open SSE after last known seq if any.
      const existing = [...document.querySelectorAll(".msg.assistant")].find(
        (el) => el.dataset.runId === String(runId)
      );
      const cursor = Number(existing?.dataset.lastSeq || 0) || 0;
      await followRunStream(
        {
          run,
          stream_url: `/runs/${runId}/events`,
        },
        { cursor }
      );
    } catch {
      state.activeRunId = null;
      persistWorkspace();
    }
  }

  async function bootstrapWorkspace({ forceNew = false } = {}) {
    if (!forceNew && state.projectId && state.conversationId) {
      try {
        const msgs = await api(`/conversations/${state.conversationId}/messages`);
        renderThread(msgs.messages || []);
        persistWorkspace();
        setChatStatus(`Fil ${state.conversationId.slice(0, 8)} · modèle sélectionné ci-dessous`);
        await reattachActiveRun();
        return;
      } catch {
        state.conversationId = null;
        state.projectId = null;
      }
    }

    let project = null;
    if (!forceNew && state.projectId) {
      try {
        const listed = await api("/projects");
        project = (listed.projects || []).find((p) => p.id === state.projectId) || null;
      } catch {}
    }
    if (!project) {
      const listed = await api("/projects");
      project = (listed.projects || []).find((p) => p.name === "Personal") || null;
    }
    if (!project) {
      project = await api("/projects", {
        method: "POST",
        json: { name: "Personal", instructions: "" },
      });
    }
    state.projectId = project.id;

    if (!forceNew) {
      const listed = await api("/conversations");
      const existing = (listed.conversations || [])
        .filter((c) => c.project_id === state.projectId)
        .sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")))[0];
      if (existing) {
        state.conversationId = existing.id;
        const msgs = await api(`/conversations/${state.conversationId}/messages`);
        renderThread(msgs.messages || []);
        persistWorkspace();
        setChatStatus(`Fil ${state.conversationId.slice(0, 8)}`);
        await reattachActiveRun();
        return;
      }
    }

    const conv = await api("/conversations", {
      method: "POST",
      json: { project_id: project.id, title: forceNew ? "Nouveau chat" : "Overview" },
    });
    state.conversationId = conv.id;
    persistWorkspace();
    $("#chat-log").innerHTML = "";
    setChatStatus(`Nouveau fil ${state.conversationId.slice(0, 8)}`);
  }

  function renderMarkdown(src) {
    const raw = String(src || "");
    const fences = [];
    let text = raw.replace(/```([^\n`]*)\n?([\s\S]*?)```/g, (_, lang, code) => {
      const i = fences.length;
      fences.push({ lang: String(lang || "").trim(), code: String(code || "").replace(/\n$/, "") });
      return `\u0000FENCE${i}\u0000`;
    });
    text = escapeHtml(text);
    text = text.replace(/^### (.+)$/gm, "<h3>$1</h3>");
    text = text.replace(/^## (.+)$/gm, "<h2>$1</h2>");
    text = text.replace(/^# (.+)$/gm, "<h1>$1</h1>");
    text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    text = text.replace(/(^|[^*\w])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
    text = text.replace(/`([^`\n]+)`/g, "<code>$1</code>");
    text = text.replace(
      /\[(\d+)\]|\(\^(\d+)\)|\[\^(\d+)\]/g,
      (m, a, b, c) => {
        const n = a || b || c;
        return `<a href="#cite-${n}" class="cite-ref" data-cite="${n}">[${n}]</a>`;
      }
    );
    text = text.replace(/(^|\n)- (.+)/g, "$1<li>$2</li>");
    text = text.replace(/(?:<li>.*<\/li>\n?)+/g, (block) => `<ul>${block}</ul>`);
    text = text.replace(/\n{2,}/g, "</p><p>");
    text = `<p>${text}</p>`;
    text = text.replace(/<p><\/p>/g, "");
    text = text.replace(/\u0000FENCE(\d+)\u0000/g, (_, i) => {
      const f = fences[Number(i)] || { lang: "", code: "" };
      const lang = f.lang ? ` data-lang="${escapeHtml(f.lang)}"` : "";
      return `</p><pre${lang}><code>${escapeHtml(f.code)}</code></pre><p>`;
    });
    return text;
  }

  function showCitation(ref) {
    const panel = $("#citation-panel");
    const body = $("#citation-body");
    if (!panel || !body || !ref) return;
    panel.hidden = false;
    body.innerHTML = `
      <div><strong>${escapeHtml(ref.title || "Source")}</strong></div>
      <div class="hint">${escapeHtml(ref.uri || "")} · ${escapeHtml(ref.locator || "")}</div>
      ${ref.claim ? `<div>Affirmation : ${escapeHtml(ref.claim)}</div>` : ""}
      <div class="excerpt">${escapeHtml(ref.excerpt || "")}</div>
      <div class="hint">non fiable · ${escapeHtml(ref.tool_name || "tool")}</div>
    `;
  }

  function bindCitationClicks(root, citations) {
    root.querySelectorAll("a.cite-ref").forEach((a) => {
      a.addEventListener("click", (ev) => {
        ev.preventDefault();
        const n = Number(a.getAttribute("data-cite") || "0");
        const ref = (citations || []).find((c) => Number(c.index) === n) || (citations || [])[n - 1];
        if (ref) showCitation(ref);
      });
    });
  }

  function renderThread(messages) {
    const log = $("#chat-log");
    log.innerHTML = "";
    for (const m of messages) {
      log.appendChild(buildMessageEl(m));
    }
    log.scrollTop = log.scrollHeight;
  }

  function buildMessageEl(m) {
    const el = document.createElement("div");
    el.className = `msg ${m.role}`;
    el.dataset.messageId = m.id || "";
    if (m.run_id) el.dataset.runId = m.run_id;
    if (m.role === "assistant") {
      renderAssistantContent(el, m.content, m.artifact_refs || [], m.citation_refs || [], m);
    } else {
      renderUserContent(el, m);
    }
    return el;
  }

  function renderUserContent(el, m) {
    el.innerHTML = "";
    const body = document.createElement("div");
    body.className = "msg-body";
    body.textContent = m.content || "";
    el.appendChild(body);
    if (m.lineage_kind) {
      const meta = document.createElement("div");
      meta.className = "msg-meta";
      meta.textContent = m.lineage_kind === "edit" ? "édition (filiation)" : m.lineage_kind;
      el.appendChild(meta);
    }
    const actions = document.createElement("div");
    actions.className = "msg-actions";
    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "ghost";
    editBtn.textContent = "Éditer";
    editBtn.addEventListener("click", () => beginEditMessage(m, el));
    actions.appendChild(editBtn);
    el.appendChild(actions);
  }

  function beginEditMessage(m, el) {
    const body = el.querySelector(".msg-body");
    if (!body) return;
    const ta = document.createElement("textarea");
    ta.rows = 3;
    ta.value = m.content || "";
    ta.style.width = "100%";
    body.replaceWith(ta);
    const actions = el.querySelector(".msg-actions");
    if (actions) actions.remove();
    const row = document.createElement("div");
    row.className = "msg-actions";
    const save = document.createElement("button");
    save.type = "button";
    save.textContent = "Renvoyer";
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "ghost";
    cancel.textContent = "Annuler";
    cancel.addEventListener("click", async () => {
      const msgs = await api(`/conversations/${state.conversationId}/messages`);
      renderThread(msgs.messages || []);
    });
    save.addEventListener("click", async () => {
      const content = ta.value.trim();
      if (!content) return;
      setChatError("");
      try {
        const posted = await api(
          `/conversations/${state.conversationId}/messages/${m.id}/edit`,
          {
            method: "POST",
            json: {
              content,
              provider: $("#chat-provider").value || state.lastProvider || "mock-alpha",
            },
          }
        );
        await followRunStream(posted, { skipOptimisticUser: false, edited: true });
      } catch (ex) {
        setChatError(String(ex.message || ex));
      }
    });
    row.appendChild(save);
    row.appendChild(cancel);
    el.appendChild(row);
  }

  async function refreshProviders() {
    const data = await api("/providers");
    const sel = $("#chat-provider");
    sel.innerHTML = "";
    const box = $("#providers-list");
    box.innerHTML = "";
    const reqBox = $("#required-providers");
    if (reqBox) reqBox.innerHTML = "";
    const policy = $("#providers-policy");
    if (policy && data.pack_policy) policy.textContent = data.pack_policy;

    for (const p of data.providers || []) {
      const opt = document.createElement("option");
      opt.value = p.provider;
      opt.textContent = `${p.provider} / ${p.model}`;
      sel.appendChild(opt);
      const card = document.createElement("div");
      card.className = "card";
      card.innerHTML = `<h3>${escapeHtml(p.provider)}</h3>
        <p>${escapeHtml(p.model)}<br/>
        dialecte=${escapeHtml(p.tool_dialect || "?")} ·
        tools=${p.capabilities.tools} · stream=${p.capabilities.streaming}<br/>
        <span class="hint">pack auto</span></p>`;
      box.appendChild(card);
    }

    for (const r of data.required_live || []) {
      const card = document.createElement("div");
      card.className = "card" + (r.ready ? "" : " card-warn");
      const envLine = (r.env_vars || [])
        .map((v) => {
          const miss = (r.missing_env || []).includes(v);
          return `<code class="${miss ? "missing" : "ok"}">${escapeHtml(v)}</code>`;
        })
        .join(" ");
      card.innerHTML = `<h3>${escapeHtml(r.provider)}</h3>
        <p>${r.ready ? "prêt" : "incomplet"} · ${escapeHtml(r.model || "—")}<br/>
        ${envLine}<br/>
        <span class="hint">${escapeHtml(r.message || "")}</span></p>
        <button type="button" data-test-provider="${escapeHtml(r.provider)}">Tester le pack</button>`;
      reqBox.appendChild(card);
    }

    reqBox.querySelectorAll("[data-test-provider]").forEach((btn) => {
      btn.addEventListener("click", () => testProviderPack(btn.getAttribute("data-test-provider")));
    });
    if (state.lastProvider) {
      const opt = [...sel.options].find((o) => o.value === state.lastProvider);
      if (opt) sel.value = state.lastProvider;
    }
    state.lastProvider = sel.value || state.lastProvider;
    persistWorkspace();
  }

  async function testProviderPack(name) {
    const out = $("#provider-test-result");
    out.hidden = false;
    try {
      const data = await api("/providers/test", {
        method: "POST",
        json: { provider: name },
      });
      out.textContent = data.message || JSON.stringify(data);
      out.className = data.ok ? "hint" : "error";
    } catch (ex) {
      out.textContent = String(ex.message || ex);
      out.className = "error";
    }
  }

  async function refreshLibrary() {
    const data = await api("/attachments");
    const ul = $("#library-list");
    ul.innerHTML = "";
    for (const a of data.attachments || []) {
      const li = document.createElement("li");
      li.innerHTML = `<strong>${escapeHtml(a.filename)}</strong> · ${escapeHtml(a.format)} · ${a.byte_size} B · ${escapeHtml(a.parse_status)}
        <div><a href="/attachments/${a.id}/download">télécharger</a></div>`;
      ul.appendChild(li);
    }
    const arts = await api("/artifacts" + (state.projectId ? `?project_id=${state.projectId}` : ""));
    const al = $("#library-artifacts");
    if (al) {
      al.innerHTML = "";
      for (const a of arts.artifacts || []) {
        const li = document.createElement("li");
        li.innerHTML = `<strong>${escapeHtml(a.title)}</strong> · ${escapeHtml(a.kind)} · ${escapeHtml(a.language || "—")} · v${a.latest_version}
          <div><button type="button" class="ghost" data-open-artifact="${a.id}">Ouvrir canvas</button></div>`;
        al.appendChild(li);
      }
      al.querySelectorAll("[data-open-artifact]").forEach((btn) => {
        btn.addEventListener("click", () => openArtifactTab(btn.getAttribute("data-open-artifact")));
      });
    }
  }

  async function refreshArtifacts() {
    const q = new URLSearchParams();
    if (state.projectId) q.set("project_id", state.projectId);
    if (state.conversationId) q.set("conversation_id", state.conversationId);
    const data = await api("/artifacts?" + q.toString());
    state.artifacts = data.artifacts || [];
    const ul = $("#artifact-list");
    if (!ul) return;
    ul.innerHTML = "";
    for (const a of state.artifacts) {
      const li = document.createElement("li");
      if (a.id === state.activeArtifactId) li.classList.add("active");
      li.innerHTML = `<button type="button" class="ghost" data-art="${a.id}">
        <strong>${escapeHtml(a.title)}</strong><br/>
        <span class="hint">${escapeHtml(a.language || a.kind)} · v${a.latest_version}</span>
      </button>`;
      ul.appendChild(li);
    }
    ul.querySelectorAll("[data-art]").forEach((btn) => {
      btn.addEventListener("click", () => loadArtifact(btn.getAttribute("data-art")));
    });
  }

  async function loadArtifact(id, version) {
    state.activeArtifactId = id;
    const meta = await api(`/artifacts/${id}`);
    const verSelect = $("#artifact-version");
    verSelect.innerHTML = "";
    for (const v of meta.versions || []) {
      const opt = document.createElement("option");
      opt.value = v.version;
      opt.textContent = `v${v.version} — ${v.summary || ""}`;
      verSelect.appendChild(opt);
    }
    const target = version || meta.artifact.latest_version;
    verSelect.value = String(target);
    $("#artifact-title").value = meta.artifact.title || "";
    $("#artifact-language").value = meta.artifact.language || "";
    const content = await api(`/artifacts/${id}/content?version=${target}`);
    $("#artifact-editor").value = content.content || "";
    $("#artifact-diff").hidden = true;
    $("#artifact-preview").hidden = true;
    $("#canvas-status").textContent = `Chargé ${meta.artifact.title} v${target}`;
    await refreshArtifacts();
  }

  function openArtifactTab(id) {
    $$("nav [data-tab]").forEach((b) => b.classList.remove("active"));
    const tab = document.querySelector('nav [data-tab="canvas"]');
    if (tab) tab.classList.add("active");
    $$("[data-panel]").forEach((p) => {
      p.hidden = p.getAttribute("data-panel") !== "canvas";
    });
    loadArtifact(id);
  }

  function showRail(artifactId, title, snippet) {
    state.railArtifactId = artifactId;
    const rail = $("#chat-canvas-rail");
    const layout = document.querySelector(".chat-layout");
    rail.hidden = false;
    layout.classList.add("with-rail");
    $("#rail-title").textContent = title || "Code";
    $("#rail-snippet").textContent = snippet || "";
  }

  function hideRail() {
    state.railArtifactId = null;
    $("#chat-canvas-rail").hidden = true;
    document.querySelector(".chat-layout").classList.remove("with-rail");
  }

  function renderAssistantContent(el, text, refs, citations, message) {
    el.innerHTML = "";
    const body = document.createElement("div");
    body.className = "msg-body";
    body.innerHTML = renderMarkdown(text || "");
    el.appendChild(body);
    bindCitationClicks(body, citations || []);
    for (const r of refs || []) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "artifact-chip";
      chip.textContent = `${r.title || "code"} · v${r.version}`;
      chip.addEventListener("click", async () => {
        const content = await api(`/artifacts/${r.artifact_id}/content?version=${r.version}`);
        showRail(r.artifact_id, r.title, (content.content || "").slice(0, 1200));
      });
      el.appendChild(chip);
    }
    if ((citations || []).length) {
      const citeRow = document.createElement("div");
      citeRow.className = "msg-actions";
      (citations || []).forEach((c) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "ghost";
        b.textContent = `[${c.index}] ${c.title || "source"}`;
        b.addEventListener("click", () => showCitation(c));
        citeRow.appendChild(b);
      });
      el.appendChild(citeRow);
    }
    if (message && message.id) {
      const actions = document.createElement("div");
      actions.className = "msg-actions";
      const regen = document.createElement("button");
      regen.type = "button";
      regen.className = "ghost";
      regen.textContent = "Régénérer";
      regen.addEventListener("click", async () => {
        setChatError("");
        try {
          const posted = await api(
            `/conversations/${state.conversationId}/messages/${message.id}/regenerate`,
            {
              method: "POST",
              json: {
                provider: $("#chat-provider").value || state.lastProvider || undefined,
              },
            }
          );
          await followRunStream(posted, { skipOptimisticUser: true, regenerated: true });
        } catch (ex) {
          setChatError(String(ex.message || ex));
        }
      });
      actions.appendChild(regen);
      if (message.lineage_kind) {
        const meta = document.createElement("span");
        meta.className = "msg-meta";
        meta.textContent = message.lineage_kind === "regenerate" ? "régénéré" : message.lineage_kind;
        actions.appendChild(meta);
      }
      el.appendChild(actions);
    }
  }

  async function refreshCapabilities() {
    const box = $("#capabilities-list");
    const summary = $("#capabilities-summary");
    if (!box) return;
    try {
      const data = await api("/capabilities");
      box.innerHTML = "";
      const counts = data.counts || {};
      if (summary) {
        summary.textContent = Object.entries(counts)
          .map(([k, v]) => `${k}: ${v}`)
          .join(" · ");
      }
      for (const c of data.capabilities || []) {
        const card = document.createElement("div");
        card.className = "card";
        card.innerHTML = `<h3>${escapeHtml(c.label)}</h3>
          <span class="cap-pill ${escapeHtml(c.status)}">${escapeHtml(c.status)}</span>
          <p>${escapeHtml(c.detail || "")}</p>
          ${c.demo_stub ? '<p class="hint">stub démo</p>' : ""}`;
        box.appendChild(card);
      }
    } catch (ex) {
      box.innerHTML = `<p class="error">${escapeHtml(String(ex.message || ex))}</p>`;
    }
  }

  async function followRunStream(posted, opts = {}) {
    const log = $("#chat-log");
    const provider = posted.run?.provider || $("#chat-provider").value || "mock-alpha";
    const runId = posted.run?.id;
    state.activeRunId = runId;
    persistWorkspace();
    $("#btn-cancel-run").hidden = false;
    setChatStatus(
      `${opts.edited ? "Édition" : opts.regenerated ? "Régénération" : "Run"} ${String(runId || "").slice(0, 8)} · ${posted.run?.model || provider}`
    );

    if (opts.edited || opts.regenerated) {
      try {
        const msgs = await api(`/conversations/${state.conversationId}/messages`);
        renderThread(msgs.messages || []);
      } catch {}
    }

    // One bubble per run — never rewrite a prior assistant bubble mid-stream.
    const runKey = String(runId || "");
    let assistant =
      (runKey &&
        [...log.querySelectorAll(".msg.assistant")].find(
          (el) => el.dataset.runId === runKey
        )) ||
      null;
    if (!assistant || opts.regenerated) {
      assistant = document.createElement("div");
      assistant.className = "msg assistant";
      assistant.dataset.runId = runKey;
      assistant.dataset.partial = "1";
      const seed = document.createElement("div");
      seed.className = "msg-body";
      assistant.appendChild(seed);
      log.appendChild(assistant);
    } else {
      assistant.dataset.runId = runKey;
      assistant.dataset.partial = "1";
    }
    // Freeze conversation id for this stream (reconnect / late events).
    const conversationId = state.conversationId;
    assistant.dataset.conversationId = conversationId || "";

    let streamed = "";
    let lastEventId = Number(opts.cursor || 0) || 0;
    let completed = false;
    if (state.activeEs) {
      try { state.activeEs.close(); } catch {}
    }
    const cursor = lastEventId > 0 ? lastEventId : 0;
    const es = new EventSource(
      posted.stream_url + `?cursor=${cursor}`,
      { withCredentials: true }
    );
    state.activeEs = es;
    es.onmessage = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (data.run_id && runKey && data.run_id !== runKey) return;
        if (state.conversationId && conversationId && state.conversationId !== conversationId) {
          return;
        }
        if (typeof data.seq === "number") lastEventId = Math.max(lastEventId, data.seq);
        if (data.event_type === "message.token") {
          streamed += data.payload?.text || "";
          const body = assistant.querySelector(".msg-body") || (() => {
            const d = document.createElement("div");
            d.className = "msg-body";
            assistant.prepend(d);
            return d;
          })();
          body.innerHTML = renderMarkdown(streamed);
          log.scrollTop = log.scrollHeight;
        }
        if (data.event_type === "message.partial") {
          assistant.dataset.partial = "1";
          setChatStatus("Résultat partiel (génération interrompue)");
        }
        const terminal = [
          "run.completed",
          "run.failed",
          "run.cancelled",
          "run.budget_exceeded",
        ];
        if (terminal.includes(data.event_type)) {
          completed = true;
          assistant.dataset.partial = data.event_type === "run.completed" ? "0" : "1";
          es.close();
          state.activeEs = null;
          state.activeRunId = null;
          persistWorkspace();
          $("#btn-cancel-run").hidden = true;
          setChatStatus(
            data.event_type === "run.completed"
              ? `Terminé · ${posted.run?.model || provider}`
              : `Fin : ${data.event_type}`
          );
          (async () => {
            try {
              const msgs = await api(`/conversations/${conversationId}/messages`);
              renderThread(msgs.messages || []);
              const last = (msgs.messages || [])
                .slice()
                .reverse()
                .find((m) => m.role === "assistant" && (!runKey || m.run_id === runKey));
              if (last && (last.artifact_refs || []).length) {
                const r = last.artifact_refs[0];
                const c = await api(`/artifacts/${r.artifact_id}/content?version=${r.version}`);
                showRail(r.artifact_id, r.title, (c.content || "").slice(0, 1200));
                await refreshArtifacts();
                await refreshLibrary();
              }
            } catch {
              if (streamed) {
                const body = assistant.querySelector(".msg-body");
                if (body) body.innerHTML = renderMarkdown(streamed);
              }
            }
          })();
        }
      } catch {}
    };
    es.onerror = () => {
      // SSE cut ≠ complete: keep partial bubble; do not treat as run.completed.
      if (completed) return;
      assistant.dataset.partial = "1";
      assistant.dataset.lastSeq = String(lastEventId || 0);
      if (!streamed) {
        setChatError("Flux interrompu — la saisie a été conservée si l’envoi a échoué.");
      } else {
        setChatStatus(
          `Flux coupé après seq ${lastEventId} — résultat partiel (pas validé comme complet)`
        );
      }
      try { es.close(); } catch {}
      if (state.activeEs === es) state.activeEs = null;
      // Keep activeRunId for cancel; UI resume re-attaches with ?cursor=lastSeq.
      $("#btn-cancel-run").hidden = !state.activeRunId;
    };
  }

  async function loadPrompts() {
    const data = await api("/settings/prompts");
    $("#prompts-form [name=profile_instructions]").value = data.profile_instructions || "";
  }

  // Tabs
  $$("nav [data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$("nav [data-tab]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      $$("[data-panel]").forEach((p) => {
        p.hidden = p.getAttribute("data-panel") !== btn.dataset.tab;
      });
      if (btn.dataset.tab === "capabilities") refreshCapabilities();
    });
  });

  $("#login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("#login-error");
    err.hidden = true;
    try {
      await loadPubkey();
      const fd = new FormData(e.target);
      const data = await api("/auth/login", {
        method: "POST",
        json: {
          email: fd.get("email"),
          password_cipher: encryptPasswordB64(fd.get("password")),
        },
      });
      await afterAuth(data);
    } catch (ex) {
      err.textContent = String(ex.message || ex);
      err.hidden = false;
    }
  });

  $("#btn-register").addEventListener("click", async () => {
    const err = $("#login-error");
    err.hidden = true;
    try {
      await loadPubkey();
      const fd = new FormData($("#login-form"));
      const data = await api("/auth/register", {
        method: "POST",
        json: {
          email: fd.get("email"),
          display_name: String(fd.get("email")).split("@")[0],
          password_cipher: encryptPasswordB64(fd.get("password")),
        },
      });
      await afterAuth(data);
    } catch (ex) {
      err.textContent = String(ex.message || ex);
      err.hidden = false;
    }
  });

  $("#btn-logout").addEventListener("click", async () => {
    try { await api("/auth/logout", { method: "POST" }); } catch {}
    state.token = "";
    localStorage.removeItem("dm_token");
    // Keep conversation ids so a new login on the same browser can resume.
    showLogin();
  });

  $("#btn-new-chat")?.addEventListener("click", async () => {
    if (state.activeEs) {
      try { state.activeEs.close(); } catch {}
      state.activeEs = null;
    }
    state.activeRunId = null;
    $("#btn-cancel-run").hidden = true;
    await bootstrapWorkspace({ forceNew: true });
  });

  $("#btn-cancel-run")?.addEventListener("click", async () => {
    if (!state.activeRunId) return;
    try {
      await api(`/runs/${state.activeRunId}/cancel`, { method: "POST" });
      setChatStatus("Arrêt demandé…");
    } catch (ex) {
      setChatError(String(ex.message || ex));
    }
  });

  $("#chat-provider")?.addEventListener("change", () => {
    state.lastProvider = $("#chat-provider").value;
    persistWorkspace();
    setChatStatus(`Modèle : ${state.lastProvider}`);
  });

  $("#citation-close")?.addEventListener("click", () => {
    const panel = $("#citation-panel");
    if (panel) panel.hidden = true;
  });

  $("#chat-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#chat-input");
    const content = input.value.trim();
    if (!content || !state.conversationId) return;
    setChatError("");
    const provider = $("#chat-provider").value || "mock-alpha";
    state.lastProvider = provider;
    persistWorkspace();
    const idempotencyKey =
      (window.crypto && crypto.randomUUID && crypto.randomUUID()) ||
      `k-${Date.now()}-${Math.random().toString(16).slice(2)}`;
    const log = $("#chat-log");
    const userEl = document.createElement("div");
    userEl.className = "msg user";
    const userBody = document.createElement("div");
    userBody.className = "msg-body";
    userBody.textContent = content;
    userEl.appendChild(userBody);
    log.appendChild(userEl);
    const assistant = document.createElement("div");
    assistant.className = "msg assistant";
    const aBody = document.createElement("div");
    aBody.className = "msg-body";
    assistant.appendChild(aBody);
    log.appendChild(assistant);
    input.value = "";
    let posted;
    try {
      posted = await api(`/conversations/${state.conversationId}/messages`, {
        method: "POST",
        json: { content, provider, idempotency_key: idempotencyKey },
      });
    } catch (ex) {
      input.value = content;
      assistant.remove();
      userEl.remove();
      setChatError(String(ex.message || ex));
      return;
    }
    // Remove optimistic bubbles; followRunStream owns the live assistant node.
    assistant.remove();
    await followRunStream(posted, {});
  });

  $("#rail-close")?.addEventListener("click", hideRail);
  $("#rail-open-full")?.addEventListener("click", () => {
    if (state.railArtifactId) openArtifactTab(state.railArtifactId);
  });

  $("#btn-refresh-artifacts")?.addEventListener("click", () => refreshArtifacts());
  $("#btn-new-artifact")?.addEventListener("click", async () => {
    const created = await api("/artifacts", {
      method: "POST",
      json: {
        title: "nouveau.py",
        kind: "code",
        language: "python",
        content: "# nouveau fichier\n",
        project_id: state.projectId,
        conversation_id: state.conversationId,
      },
    });
    await refreshArtifacts();
    await loadArtifact(created.artifact.id);
  });
  $("#btn-save-artifact")?.addEventListener("click", async () => {
    if (!state.activeArtifactId) return;
    await api(`/artifacts/${state.activeArtifactId}/versions`, {
      method: "POST",
      json: {
        content: $("#artifact-editor").value,
        title: $("#artifact-title").value,
        language: $("#artifact-language").value,
        summary: "Edited in canvas",
      },
    });
    await loadArtifact(state.activeArtifactId);
    $("#canvas-status").textContent = "Nouvelle version enregistrée";
  });
  $("#artifact-version")?.addEventListener("change", () => {
    if (state.activeArtifactId) {
      loadArtifact(state.activeArtifactId, Number($("#artifact-version").value));
    }
  });
  $("#btn-diff-artifact")?.addEventListener("click", async () => {
    if (!state.activeArtifactId) return;
    const to = Number($("#artifact-version").value);
    const from = Math.max(1, to - 1);
    const data = await api(`/artifacts/${state.activeArtifactId}/diff?from=${from}&to=${to}`);
    const box = $("#artifact-diff");
    box.hidden = false;
    box.textContent = data.unified || "(aucune différence)";
    $("#artifact-preview").hidden = true;
  });
  $("#btn-preview-artifact")?.addEventListener("click", async () => {
    if (!state.activeArtifactId) return;
    const ver = $("#artifact-version").value;
    const data = await api(`/artifacts/${state.activeArtifactId}/preview?version=${ver}`);
    const frame = $("#artifact-preview");
    $("#artifact-diff").hidden = true;
    if (data.preview_kind === "html") {
      frame.hidden = false;
      frame.srcdoc = data.content || "";
    } else {
      frame.hidden = true;
      const box = $("#artifact-diff");
      box.hidden = false;
      box.textContent = data.content || "";
      $("#canvas-status").textContent = "Aperçu texte (HTML seulement pour lang=html)";
    }
  });
  $("#btn-restore-artifact")?.addEventListener("click", async () => {
    if (!state.activeArtifactId) return;
    const version = Number($("#artifact-version").value);
    await api(`/artifacts/${state.activeArtifactId}/restore`, {
      method: "POST",
      json: { version },
    });
    await loadArtifact(state.activeArtifactId);
    $("#canvas-status").textContent = `Restauré depuis v${version}`;
  });

  // Cookie auth helps SSE; also polyfill fetch stream with token if needed.
  // Patch EventSource usage: use fetch SSE when cookie missing.
  const _origChat = $("#chat-form").onsubmit;

  $("#password-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    await loadPubkey();
    const fd = new FormData(e.target);
    await api("/auth/password", {
      method: "POST",
      json: {
        current_cipher: encryptPasswordB64(fd.get("current")),
        new_cipher: encryptPasswordB64(fd.get("next")),
      },
    });
    e.target.reset();
    alert("Mot de passe mis à jour");
  });

  $("#account-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    await loadPubkey();
    const fd = new FormData(e.target);
    await api("/auth/register", {
      method: "POST",
      json: {
        email: fd.get("email"),
        display_name: fd.get("display_name"),
        password_cipher: encryptPasswordB64(fd.get("password")),
      },
    });
    e.target.reset();
    alert("Compte créé (session courante inchangée)");
  });

  $("#prompts-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api("/settings/prompts", {
      method: "POST",
      json: { profile_instructions: fd.get("profile_instructions") },
    });
  });

  $("#upload-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    if (state.projectId) fd.set("project_id", state.projectId);
    const res = await fetch("/attachments", {
      method: "POST",
      headers: state.token ? { Authorization: `Bearer ${state.token}` } : {},
      body: fd,
      credentials: "same-origin",
    });
    if (!res.ok) throw new Error(await res.text());
    e.target.reset();
    await refreshLibrary();
  });

  function escapeHtml(s) {
    return s.replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[c]);
  }

  // Boot
  (async () => {
    try {
      await loadPubkey();
      if (state.token) {
        const me = await api("/auth/me");
        state.profile = me.profile;
        showApp();
        await bootstrapWorkspace();
        await refreshProviders();
        await refreshLibrary();
        await refreshArtifacts();
        await refreshCapabilities();
        await loadPrompts();
      } else {
        showLogin();
      }
    } catch {
      state.token = "";
      localStorage.removeItem("dm_token");
      showLogin();
    }
  })();
})();
