/* Double-Miroir SPA — login-at-start, RSA-OAEP password envelope, chat/settings/providers/library */
(() => {
  const state = {
    token: localStorage.getItem("dm_token") || "",
    pubkey: "",
    profile: null,
    workspaceReady: false,
    conversationId: localStorage.getItem("dm_conversation_id") || null,
    projectId: localStorage.getItem("dm_project_id") || null,
    projects: [],
    temporary: false,
    managedProjectId: null,
    historyProjectId: null,
    currentTitle: "",
    pendingAttachmentIds: [],
    uploadInFlight: false,
    pendingAttachments: {}, // id → {filename, parse_status, origin}
    artifacts: [],
    activeArtifactId: null,
    activeArtifactVersion: null,
    activeArtifactHash: null,
    railArtifactId: null,
    // Restore before any persist that would wipe the resume key.
    activeRunId: localStorage.getItem("dm_active_run_id") || null,
    activeEs: null,
    lastEventSeq: Number(localStorage.getItem("dm_last_event_seq") || 0) || 0,
    lastProvider: localStorage.getItem("dm_provider") || "",
    lastModel: localStorage.getItem("dm_model") || "",
    lastEffort: localStorage.getItem("dm_effort") || "auto",
  };

  const TERMINAL_RUN_STATES = [
    "COMPLETE",
    "FAILED",
    "CANCELLED",
    "BUDGET_EXCEEDED",
    "OUTPUT_LIMITED",
    "REFUSED",
  ];

  function persistWorkspace() {
    if (state.conversationId && !state.temporary) localStorage.setItem("dm_conversation_id", state.conversationId);
    else localStorage.removeItem("dm_conversation_id");
    if (state.projectId) localStorage.setItem("dm_project_id", state.projectId);
    else localStorage.removeItem("dm_project_id");
    if (state.lastProvider) localStorage.setItem("dm_provider", state.lastProvider);
    if (state.lastModel) localStorage.setItem("dm_model", state.lastModel);
    else localStorage.removeItem("dm_model");
    localStorage.setItem("dm_effort", state.lastEffort);
    if (state.activeRunId && !state.temporary) {
      localStorage.setItem("dm_active_run_id", state.activeRunId);
      localStorage.setItem("dm_last_event_seq", String(state.lastEventSeq || 0));
      localStorage.setItem(
        `dm_run_cursor_${state.activeRunId}`,
        String(state.lastEventSeq || 0)
      );
    } else {
      localStorage.removeItem("dm_active_run_id");
      localStorage.removeItem("dm_last_event_seq");
    }
    window.DMPersonal?.threadChanged();
    window.DMMulti?.threadChanged();
  }

  function draftKey(conversationId) {
    return `dm_composer_draft_${conversationId || "none"}`;
  }

  function saveComposerDraft() {
    const input = $("#chat-input");
    if (!input || !state.conversationId || state.temporary) return;
    const text = String(input.value || "");
    if (text.trim()) localStorage.setItem(draftKey(state.conversationId), text);
    else localStorage.removeItem(draftKey(state.conversationId));
  }

  function restoreComposerDraft() {
    const input = $("#chat-input");
    if (!input) return;
    if (!state.conversationId) {
      input.value = "";
      return;
    }
    input.value = state.temporary ? "" : (localStorage.getItem(draftKey(state.conversationId)) || "");
    if (typeof autosizeChatInput === "function") autosizeChatInput();
  }

  function clearComposerDraft(conversationId) {
    localStorage.removeItem(draftKey(conversationId || state.conversationId));
  }

  function clearPendingAttachments() {
    state.pendingAttachmentIds = [];
    state.pendingAttachments = {};
    renderPendingAttachments();
  }

  function attachmentOriginLabel(rec) {
    const prov = rec?.provenance || {};
    if (prov.origin === "local-folder" || prov.source === "local-folder") return "dossier serveur";
    if (prov.origin === "remote" || prov.source_kind === "remote") return "connecteur";
    if (prov.origin === "connector") return "connecteur";
    return "poste";
  }

  function renderPendingAttachments() {
    const ul = $("#composer-attach-list");
    const st = $("#composer-attach-status");
    if (!ul) return;
    ul.innerHTML = "";
    for (const id of state.pendingAttachmentIds) {
      const meta = state.pendingAttachments[id] || {};
      const li = document.createElement("li");
      const name = meta.filename || id.slice(0, 8);
      const parse = meta.parse_status || "—";
      const origin = meta.origin || "poste";
      li.innerHTML = `<span>${escapeHtml(name)}</span>
        <span class="attach-meta">${escapeHtml(parse)} · ${escapeHtml(origin)}</span>
        <button type="button" class="ghost" data-remove-attach="${escapeHtml(id)}">Retirer</button>`;
      li.querySelector("[data-remove-attach]")?.addEventListener("click", () => {
        state.pendingAttachmentIds = state.pendingAttachmentIds.filter((x) => x !== id);
        delete state.pendingAttachments[id];
        renderPendingAttachments();
      });
      ul.appendChild(li);
    }
    if (st) {
      st.textContent = state.pendingAttachmentIds.length
        ? `${state.pendingAttachmentIds.length} fichier(s) pour le prochain tour`
        : "";
    }
  }

  function updateComposerProjectLabel() {
    const el = $("#composer-project-label");
    if (!el) return;
    const p = (state.projects || []).find((x) => x.id === state.projectId);
    el.textContent = p
      ? `Projet actif : ${p.name}`
      : state.projectId
        ? `Projet actif : ${String(state.projectId).slice(0, 8)}`
        : "Aucun projet actif";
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
  const narrowViewport = matchMedia("(max-width: 760px)");
  const navigation = window.DMWorkspaceNavigation.create(document, () => narrowViewport.matches);
  narrowViewport.addEventListener("change",()=>{if(narrowViewport.matches&&navigation.current())navigation.history(false);});
  navigation.reset();
  window.DMNavigation = navigation;
  function updateChatIdentity(conv) {
    state.temporary = !!conv?.temporary;
    state.currentTitle = conv?.display_title || conv?.title || "Nouveau chat";
    $("#current-chat-title").textContent = state.currentTitle;
    $("#temporary-notice").hidden = !state.temporary;
  }
  function projectStatus(message) { $("#project-page-status").textContent=message||""; }

  async function api(path, opts = {}) {
    const token = state.token;
    const headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    if (token) headers.Authorization = `Bearer ${token}`;
    if (opts.json) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }
    const res = await fetch(path, { ...opts, headers, credentials: "same-origin" });
    const text = await res.text();
    // Never hand data from an old authenticated session to a new one.
    if (token !== state.token) throw new Error("Session modifiée pendant la requête.");
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text }; }
    if (!res.ok) { const error=new Error((data && data.error) || res.statusText);error.status=res.status;throw error; }
    return data;
  }

  async function loadPubkey() {
    const data = await api("/auth/pubkey");
    state.pubkey = data.public_key_pem;
  }

  async function encryptPasswordB64(password) {
    if (!window.crypto?.subtle) throw new Error("Connexion : HTTPS ou localhost requis pour le chiffrement natif.");
    const pem = state.pubkey.replace(/-----[^-]+-----/g, "").replace(/\s/g, "");
    const bytes = Uint8Array.from(atob(pem), x => x.charCodeAt(0));
    const key = await crypto.subtle.importKey("spki", bytes, {name:"RSA-OAEP",hash:"SHA-256"}, false, ["encrypt"]);
    const cipher = await crypto.subtle.encrypt({name:"RSA-OAEP"},key,new TextEncoder().encode(String(password)));
    return btoa(String.fromCharCode(...new Uint8Array(cipher))).replace(/\+/g,"-").replace(/\//g,"_");
  }

  function showApp() {
    $("#view-login").hidden = true;
    $("#view-app").hidden = false;
    navigation.reset();
  }
  function showLogin() {
    state.workspaceReady=false;
    state.providerCatalog=null;
    providerRefreshSeq++;
    startupSeq++;
    startupBusy=false;
    startupFailures.clear();
    paintStartupStatus();
    clearPendingAttachments();
    $("#chat-provider").replaceChildren();
    $("#chat-model").replaceChildren();
    $("#connections-list").replaceChildren();
    for(const id of ["library-list","library-artifacts","artifact-list","project-sources-list","composer-sources"])$("#"+id)?.replaceChildren();
    clearAgenticStatus(); inspectionSeq++; navigation.reset();
    $("#chat-run-inspector").hidden=true; $("#chat-run-inspector-body").textContent="";
    $("#citation-panel").hidden=true; $("#citation-body").textContent="";
    if(state.activeEs){state.activeEs.close();state.activeEs=null;}
    window.DMMissions?.reset();
    window.DMPersonal?.reset();
    window.DMMulti?.reset();
    $("#threads-list").replaceChildren();$("#chat-log").replaceChildren();$("#chat-input").value="";
    activateTab("overview");
    $("#view-login").hidden = false;
    $("#view-app").hidden = true;
  }

  // Bind resume pointers to the authenticated profile. Legacy pointers are
  // accepted only on an already authenticated reload, and the server's
  // conversation list remains the authority before any draft is restored.
  function bindProfile(profile, {reload=false}={}) {
    const owner=localStorage.getItem("dm_workspace_owner");
    const id=String(profile?.id||"");
    if (!id) throw new Error("Profil de session absent.");
    if (owner!==id && (owner || !reload)) {
      for(const key of ["dm_conversation_id","dm_project_id","dm_active_run_id","dm_last_event_seq","dm_provider","dm_model","dm_effort"])
        localStorage.removeItem(key);
      state.conversationId=null;state.projectId=null;state.activeRunId=null;
      state.lastEventSeq=0;state.lastProvider="";state.lastModel="";state.lastEffort="auto";
      state.projects=[];state.artifacts=[];state.activeArtifactId=null;
      state.activeArtifactVersion=null;state.activeArtifactHash=null;
      state.temporary=false;clearPendingAttachments();
      $("#chat-input").value="";
    }
    state.profile=profile;
    localStorage.setItem("dm_workspace_owner",id);
    state.managedProjectId=null;state.historyProjectId=null;
  }

  let startupSeq=0, startupBusy=false;
  const startupFailures=new Map();
  function paintStartupStatus() {
    const box=$("#workspace-health");
    if(!box)return;
    box.hidden=!startupFailures.size;
    $("#workspace-health-text").textContent=startupFailures.size
      ? "Chargement incomplet : "+[...startupFailures.keys()].join(", ")+". Votre session et vos brouillons sont conservés."
      : "";
    $("#workspace-retry").disabled=startupBusy;
  }
  async function loadWorkspace() {
    if(startupBusy || !state.token)return;
    const token=state.token, seq=++startupSeq;
    const current=()=>token===state.token&&seq===startupSeq;
    startupBusy=true;paintStartupStatus();
    try {
      if(!state.workspaceReady) {
        try {
          await bootstrapWorkspace();
          if(!current())return;
          state.workspaceReady=true;
          startupFailures.delete("conversation");
        } catch(ex) {
          if(current()){startupFailures.set("conversation",true);paintStartupStatus();}
          return;
        }
      }
      const tasks=[
        ["catalogue",refreshProviders],
        ["bibliothèque",refreshLibrary],
        ["canvas",refreshArtifacts],
        ["capacités",refreshCapabilities],
        ["prompts",loadPrompts],
        ["dossiers locaux",refreshLocalFolders],
        ["connecteurs",refreshRemoteStatus],
      ];
      // Independent optional panels may fail without invalidating login.
      // Keep ordered startup to avoid racing preference and canvas hydration.
      for(const [name,fn] of tasks){
        if(!current())return;
        try { await fn(); if(current()&&name!=="catalogue")startupFailures.delete(name); }
        catch(ex){if(current())startupFailures.set(name,true);}
        paintStartupStatus();
      }
      if(current()){
        window.DMPersonal?.threadChanged(true);
        try{await window.DMMulti?.threadChanged(true);startupFailures.delete("multi-chat");}
        catch(ex){if(current())startupFailures.set("multi-chat",true);}
      }
    } finally {if(current()){startupBusy=false;paintStartupStatus();}}
  }
  $("#workspace-retry").addEventListener("click",loadWorkspace);

  async function afterAuth(data) {
    state.token = data.token;
    bindProfile(data.profile);
    state.workspaceReady=false;
    startupFailures.clear();
    localStorage.setItem("dm_token", state.token);
    showApp();
    await loadWorkspace();
  }

  async function reattachActiveRun() {
    const runId = state.activeRunId || localStorage.getItem("dm_active_run_id");
    const token=state.token, conversation=state.conversationId;
    if (!runId || !conversation) return;
    try {
      const run = await api(`/runs/${runId}`);
      if(token!==state.token||conversation!==state.conversationId)return;
      // Wrong conversation: do not paint late events onto the current thread.
      if (run?.conversation_id && run.conversation_id !== state.conversationId) {
        state.activeRunId=null; state.lastEventSeq=0; persistWorkspace(); return;
      }
      const st = String(run?.state || "").toUpperCase();
      if (!run || TERMINAL_RUN_STATES.includes(st)) {
        // Already terminal: reload committed answer + motif, no new inference.
        // Error/cancel/limit ≠ COMPLETE on re-read.
        state.activeRunId = null;
        state.lastEventSeq = 0;
        persistWorkspace();
        try {
          const msgs = await api(`/conversations/${conversation}/messages`);
          if(token!==state.token||conversation!==state.conversationId)return;
          renderThread(msgs.messages || []);
          setChatStatus(
            st === "COMPLETE"
              ? `Terminé · ${run.model || run.provider || ""}`
              : `Fin : ${st}${run.model ? " · " + run.model : ""}`
          );
        } catch {}
        return;
      }
      // UI resume ≠ inference resume: re-open SSE on the same run.
      state.activeRunId = runId;
      const existing = [...document.querySelectorAll(".msg.assistant")].find(
        (el) => el.dataset.runId === String(runId)
      );
      const storedCursor = Number(localStorage.getItem(`dm_run_cursor_${runId}`) || 0) || 0;
      const hasPrefix =
        Boolean(existing?.dataset.streamedText) ||
        Boolean(existing?.querySelector(".msg-body")?.textContent?.trim());
      // Prefer restoring prefix+cursor when the bubble already holds text;
      // otherwise replay journal fragments from seq 0 (still one inference).
      const cursor = hasPrefix
        ? Number(existing?.dataset.lastSeq || 0) ||
          storedCursor ||
          state.lastEventSeq ||
          0
        : 0;
      state.lastEventSeq = cursor;
      await followRunStream(
        {
          run,
          stream_url: `/runs/${runId}/events`,
        },
        { cursor, resume: true }
      );
    } catch {
      state.activeRunId = null;
      state.lastEventSeq = 0;
      persistWorkspace();
    }
  }

  async function bootstrapWorkspace({ forceNew = false, projectId = null, temporary = false } = {}) {
    const token=state.token;
    // Explicit creation is the only path that creates a new chat when a
    // usable saved conversation already exists. Never auto-create a project.
    const listed=await api("/conversations");
    if(token!==state.token)return;
    const rows=listed.conversations||[];
    let conv=null;
    if(!forceNew){
      conv=rows.find(x=>x.id===state.conversationId&&!x.archived&&!x.temporary);
      if(!conv){
        conv=window.DMWorkspaceNavigation.sortThreads(rows.filter(x=>!x.archived&&!x.temporary))[0];
        if(state.conversationId)setChatStatus("Ancien fil indisponible dans les fils actifs. Vérifiez les archives ou la vue Fils temporaires.");
      }
    }
    if(!conv){
      // Automatic startup/recovery must not inherit stale local project IDs.
      // Explicit new-chat actions supply their chosen project independently.
      if(!forceNew)projectId=null;
      conv=await api("/conversations",{method:"POST",json:{title:temporary?"Chat temporaire":"",project_id:temporary?null:(projectId||null),temporary}});
    }
    if(token!==state.token)return;
    const msgs=await api("/conversations/"+conv.id+"/messages");
    if(token!==state.token)return;
    if(state.conversationId!==conv.id || forceNew){
      state.activeRunId=null;state.lastEventSeq=0;
      if(state.activeEs){state.activeEs.close();state.activeEs=null;}
    }
    if(state.conversationId!==conv.id)clearPendingAttachments();
    state.conversationId=conv.id; state.projectId=conv.project_id||null;
    updateChatIdentity(conv); navigation.close();
    renderThread(msgs.messages||[]);
    if(msgs.multi_chat){state.activeRunId=null;state.lastEventSeq=0;}
    persistWorkspace(); restoreComposerDraft();
    if(!forceNew)await reattachActiveRun();
    $("#btn-cancel-run").hidden=!state.activeRunId;
    await refreshProjectsRail();await refreshThreads();
    updateComposerProjectLabel();
  }

  let projectRefreshSeq=0;
  async function refreshProjectsRail() {
    const sel = $("#project-select");
    if (!sel) return;
    const sequence=++projectRefreshSeq;
    try {
      const token=state.token;
      const data = await api("/projects");
      if(token!==state.token||sequence!==projectRefreshSeq)return;
      state.projects = data.projects || [];
      if(state.managedProjectId===null||(state.managedProjectId!==""&&!state.projects.some(p=>p.id===state.managedProjectId)))state.managedProjectId=state.projects.some(p=>p.id===state.projectId)?state.projectId:"";
      sel.innerHTML = "";
      for (const p of state.projects) {
        const opt = document.createElement("option");
        opt.value = p.id;
        opt.textContent = p.name;
        if (p.id === state.managedProjectId) opt.selected = true;
        sel.appendChild(opt);
      }
      const none = document.createElement("option"); none.value = ""; none.textContent = "Hors projet";
      sel.prepend(none); sel.value = state.managedProjectId || "";
      const active = state.projects.find((p) => p.id === state.managedProjectId);
      if (active) {
        $("#project-instructions").value = active.instructions || "";
        $("#project-memory-policy").value = active.memory_policy || "inherit";
        $("#project-source-url").value = active.source_url || "";
        const ver = $("#project-url-version");
        if (ver) {
          ver.textContent = active.source_url_version
            ? `URL v${active.source_url_version}`
            : "Pas d’URL versionnée";
        }
        await refreshProjectSources();
        await refreshComposerSources();
      } else {
        $("#project-instructions").value = ""; $("#project-source-url").value = "";
        $("#project-url-version").textContent = ""; $("#project-memory-policy").value = "inherit";
        await refreshProjectSources(); await refreshComposerSources();
      }
      for(const id of ["project-instructions","project-memory-policy","project-source-url","btn-save-project","project-open-chat","project-new-chat"])$("#"+id).disabled=!active;
      updateComposerProjectLabel();
    } catch (ex) {
      sel.innerHTML = `<option>${escapeHtml(String(ex.message || ex))}</option>`;
    }
  }

  async function refreshProjectSources() {
    const ul = $("#project-sources-list");
    if (!ul) return;
    const project = state.managedProjectId, token = state.token;
    ul.replaceChildren();
    if (!project) return;
    try {
      const data = await api(`/projects/${project}/sources`);
      if (project !== state.managedProjectId || token !== state.token) return;
      for (const s of data.sources || []) {
        const li = document.createElement("li");
        li.innerHTML = `<label class="row">
          <input type="checkbox" data-source-id="${escapeHtml(s.id)}" ${s.selected ? "checked" : ""} />
          <span>${escapeHtml(s.label || s.ref_id || s.kind)}</span>
        </label>`;
        li.querySelector("input")?.addEventListener("change", async (ev) => {
          const target = ev.target, checked = target.checked;
          target.disabled = true;
          try {
            await api(`/project-sources/${s.id}`, {method:"PATCH", json:{selected:checked}});
            if (project === state.managedProjectId && token === state.token) await refreshComposerSources();
          } catch (ex) {
            target.checked = !checked;
            if (project === state.managedProjectId && token === state.token) projectStatus(ex.message);
          } finally { target.disabled = false; }
        });
        ul.appendChild(li);
      }
      if (!(data.sources || []).length) {
        ul.innerHTML = `<li class="hint">Aucune source — importez depuis le composeur</li>`;
      }
    } catch (ex) {
      if (project === state.managedProjectId && token === state.token) ul.innerHTML = `<li class="error">${escapeHtml(String(ex.message || ex))}</li>`;
    }
  }

  async function refreshComposerSources() {
    const box = $("#composer-sources");
    if (!box) return;
    const project = state.projectId, token = state.token;
    box.textContent = "";
    if (!project) return;
    try {
      const data = await api(`/projects/${project}/sources?selected=1`);
      if (project !== state.projectId || token !== state.token) return;
      window.DMMulti?.refreshSources();
      const labels = (data.sources || []).map((s) => s.label || s.ref_id).filter(Boolean);
      const pending = state.pendingAttachmentIds.length
        ? ` · pièces tour : ${state.pendingAttachmentIds.length}`
        : "";
      box.textContent = labels.length
        ? `Sources projet : ${labels.join(", ")}${pending}`
        : `Sources projet : (aucune sélectionnée)${pending}`;
    } catch {
      if (project === state.projectId && token === state.token) box.textContent = "Sélection des sources indisponible";
    }
  }

  function renderMarkdown(src) { return window.DMMarkdown.render(src); }

  function showCitation(ref) {
    const panel = $("#citation-panel");
    const body = $("#citation-body");
    if (!panel || !body || !ref) return;
    inspectionSeq++; navigation.show("citation-panel");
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
    inspectionSeq++; navigation.close();
    if (state.agenticConversation !== state.conversationId) clearAgenticStatus();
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
      if(m.speaker)window.DMMulti?.decorate(el,m.speaker);
      if (m.model || m.provider) {
        const meta = document.createElement("div");
        meta.className = "msg-model";
        meta.textContent = [m.provider, m.model].filter(Boolean).join(" / ");
        el.appendChild(meta);
      }
      if (m.partial || (m.run_state && m.run_state !== "COMPLETE")) {
        el.dataset.partial = "1";
        if (m.run_state && m.run_state !== "COMPLETE") {
          const badge = document.createElement("div");
          badge.className = "msg-meta";
          badge.textContent = `fragment · ${m.run_state}`;
          el.appendChild(badge);
        }
      }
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
    editBtn.classList.add("ordinary-chat-action");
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
      if (!content || state.sending || state.activeRunId || state.switching) return;
      state.sending=true; save.disabled=true;
      setChatError("");
      try {
        await window.DMPersonal?.flush();
        const sel = composerSelection();
        let max_output_tokens = null;
        try {
          max_output_tokens = resolveComposerCeiling();
        } catch (ceilErr) {
          setChatError(String(ceilErr.message || ceilErr));
          return;
        }
        const editBody = {
          content,
          provider: sel.provider || state.lastProvider || "mock-alpha",
          model: sel.model,
          effort: sel.effort,
          connection_id: sel.connection_id,
        };
        if (max_output_tokens !== null) editBody.max_output_tokens = max_output_tokens;
        const posted = await api(
          `/conversations/${state.conversationId}/messages/${m.id}/edit`,
          {
            method: "POST",
            json: editBody,
          }
        );
        await followRunStream(posted, { skipOptimisticUser: false, edited: true });
      } catch (ex) {
        setChatError(String(ex.message || ex));
      } finally {state.sending=false;save.disabled=false;}
    });
    row.appendChild(save);
    row.appendChild(cancel);
    el.appendChild(row);
  }

  let providerRefreshSeq=0;
  async function refreshProviders() {
    const token = state.token, seq=++providerRefreshSeq;
    let data;
    try {
      data = await api("/providers");
      if(!data || !Array.isArray(data.providers))throw new Error("Catalogue invalide.");
    } catch(ex) {
      if(token!==state.token||seq!==providerRefreshSeq)return;
      // Preserve the saved identity, not stale selectable transport rows.
      state.providerCatalog=null;
      $("#chat-provider").replaceChildren();
      $("#chat-model").replaceChildren();
      $("#connections-list").replaceChildren();
      $("#chat-model-warning").hidden=false;
      window.DMMulti?.catalogChanged();
      startupFailures.set("catalogue",true);paintStartupStatus();
      throw ex;
    }
    if (token !== state.token || seq!==providerRefreshSeq) return;
    state.providerCatalog = data;
    startupFailures.delete("catalogue");paintStartupStatus();
    const kinds = $("#connection-form select[name=kind]");
    if (kinds && Array.isArray(data.connection_kinds)) {
      const previous = kinds.value;
      const labels={ollama:"Ollama (local)","ollama-cloud":"Ollama Cloud (API distante)",allmodels:"AllModels",openai:"OpenAI",anthropic:"Anthropic",gemini:"Gemini",mistral:"Mistral","openai-compatible":"OpenAI-compatible"};
      kinds.replaceChildren(...data.connection_kinds.map(kind => new Option(labels[kind]||kind, kind)));
      if (data.connection_kinds.includes(previous)) kinds.value = previous;
    }
    window.DMMulti?.catalogChanged();
    const sel = $("#chat-provider");
    const modelSel = $("#chat-model");
    sel.innerHTML = "";
    const policy = $("#providers-policy");
    if (policy && data.pack_policy) policy.textContent = data.pack_policy;

    const emptyHint = $("#chat-empty-providers");
    const help = $("#configure-model-help");
    const live = Number(data.live_count || 0);
    const connCount = (data.connections || []).filter((c) => c.enabled).length;
    const noLive = Array.isArray(data.connection_models)
      ? !data.connection_models.some(row => row.available)
      : live <= 0 && connCount <= 0;
    if (emptyHint) emptyHint.hidden = !noLive;
    if (help) help.hidden = !noLive;
    const cfgBtn = $("#btn-configure-model");
    if (cfgBtn && !cfgBtn.dataset.bound) {
      cfgBtn.dataset.bound = "1";
      cfgBtn.addEventListener("click", () => {
        activateTab("settings");
        $("#settings-connections")?.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    }

    // Composer options: prefer connections (value keyed by connection_id so A≠B).
    const options = [];
    for (const c of data.connections || []) {
      if (!c.enabled) continue;
      for (const m of [...new Set(c.models || [])]) {
        if (Array.isArray(data.connection_models) && !data.connection_models.some(
          row => row.connection_id === c.id && row.model === m && row.available)) continue;
        options.push({
          provider: c.kind,
          model: m,
          connection_id: c.id,
          label: `${c.label || c.kind} / ${m}`,
          wire_id: `${c.kind}::${m}`,
          value: `conn:${c.id}::${m}`,
          demo: false,
        });
      }
    }
    if (!options.length) {
      for (const p of data.providers || []) {
        if (!p.available) continue;
        const isDemo = String(p.provider || "").startsWith("mock-");
        if (Array.isArray(data.connection_models) && !isDemo) continue;
        options.push({
          provider: p.provider,
          model: p.model,
          connection_id: null,
          label: isDemo
            ? `${p.provider} / ${p.model} (démo)`
            : `${p.provider} / ${p.model}`,
          wire_id: p.wire_id || `${p.provider}::${p.model}`,
          value: p.wire_id || `${p.provider}::${p.model}`,
          demo: isDemo,
        });
      }
    }
    for (const o of options) {
      const opt = document.createElement("option");
      opt.value = o.value || o.wire_id;
      opt.textContent = o.label;
      opt.dataset.provider = o.provider;
      opt.dataset.model = o.model;
      if (o.connection_id) opt.dataset.connectionId = o.connection_id;
      sel.appendChild(opt);
    }
    // Restore exact connection/model before constructing the dependent selector.
    const prior = state.lastProvider;
    // Older builds stored the first selector's value separately from the
    // actual model. Resolve legacy selections only within the SAME transport.
    const wanted = prior.startsWith("conn:")
      ? prior.split("::")[0] + "::" + (state.lastModel || prior.slice(prior.indexOf("::")+2))
      : state.lastModel && prior ? prior.split("::")[0] + "::" + state.lastModel : prior;
    const restored = [...sel.options].find(o => o.value === wanted);
    if(restored) {
      sel.value=restored.value;
      rebuildModelSelect(restored.dataset.model);
    } else if (state.lastProvider) {
      // Never send a draft to a different account/model after catalog changes.
      const unavailable = new Option("Modèle précédent indisponible — choisir", "");
      unavailable.disabled = true;
      sel.prepend(unavailable);
      sel.value = "";
      modelSel.replaceChildren();
    } else {
      rebuildModelSelect();
    }
    const warning = $("#chat-model-warning");
    warning.hidden = !!sel.value;
    const effortSelect=$("#chat-effort");
    if([...effortSelect.options].some(o=>o.value===state.lastEffort))effortSelect.value=state.lastEffort;
    if (sel.value) {
      state.lastProvider=sel.value;
      state.lastModel=modelSel.value||"";
    }
    state.lastEffort=effortSelect.value||"auto";
    sel.onchange = () => {
      warning.hidden = !!sel.value;
      rebuildModelSelect();
      state.lastProvider=sel.value;
      state.lastModel=modelSel.value;
      persistWorkspace();
      window.DMPersonal?.modelChanged();
      setChatStatus(`Modèle : ${state.lastProvider}`);
    };
    modelSel.onchange=()=>{
      const active=sel.selectedOptions[0];
      const next=[...sel.options].find(o=>o.dataset.provider===active?.dataset.provider &&
        (o.dataset.connectionId||"")===(active?.dataset.connectionId||"") &&
        o.dataset.model===modelSel.value);
      if(next)sel.value=next.value;
      state.lastModel=modelSel.value;
      state.lastProvider=sel.value;
      persistWorkspace();
    };
    effortSelect.onchange=()=>{state.lastEffort=effortSelect.value;persistWorkspace();};
    window.DMPersonal?.modelChanged();

    // Settings connections cards
    const box = $("#connections-list");
    if (box) {
      box.innerHTML = "";
      const conns = data.connections || [];
      if (!conns.length) {
        box.innerHTML = `<div class="card card-warn"><h3>Aucune connexion</h3>
          <p>Ajoutez-en une ci-dessous — zéro connexion live est autorisé.</p></div>`;
      }
      for (const c of conns) {
        const card = document.createElement("div");
        card.className = "card" + (c.enabled ? "" : " card-warn");
        const status = [
          c.configured ? "configuré" : "incomplet",
          c.authenticated ? "auth" : "sans clé",
          c.inference_ok ? "inférence OK" : "inférence non vérifiée",
        ].join(" · ");
        const endpoint = c.base_url ? `<br/>endpoint: ${escapeHtml(c.base_url)}` : "";
        card.innerHTML = `<h3>${escapeHtml(c.label || c.kind)}</h3>
          <p>${escapeHtml(c.kind)} · rév. ${c.revision}${endpoint}<br/>
          modèles: ${escapeHtml((c.models || []).join(", ") || "—")}<br/>
          <span class="hint">${escapeHtml(status)}</span>
          ${c.source === "env" ? '<br/><span class="hint">bootstrap env</span>' : ""}</p>
          <div class="row">
            <button type="button" data-test-conn="${escapeHtml(c.id)}" ${c.enabled?"":"disabled"}>Tester l’inférence</button>
            <button type="button" class="ghost" data-discover-conn="${escapeHtml(c.id)}" ${c.enabled?"":"disabled"}>Découvrir les modèles</button>
            <button type="button" class="ghost" data-edit-conn="${escapeHtml(c.id)}">Modifier</button>
            <button type="button" class="ghost" data-renew-conn="${escapeHtml(c.id)}">Renouveler clé</button>
            <button type="button" class="ghost" data-disable-conn="${escapeHtml(c.id)}">${
              c.enabled ? "Désactiver" : "Réactiver"
            }</button>
          </div>`;
        const discovery = document.createElement("div");
        discovery.className = "stack";
        discovery.hidden = true;
        card.appendChild(discovery);
        card.querySelector("[data-discover-conn]").addEventListener("click", async event => {
          const btn = event.currentTarget;
          btn.disabled = true;
          discovery.hidden = false;
          discovery.textContent = "Consultation du catalogue (sans inférence)…";
          try {
            const result = await api(`/connections/${c.id}/discover-models`, {method:"POST"});
            if (state.token !== token || !card.isConnected) return;
            discovery.replaceChildren();
            const status = document.createElement("p");
            status.className = "hint";
            status.textContent = result.models.length + " modèle(s) déclaré(s) par le fournisseur. " +
              "Inférence non vérifiée." + (result.truncated ? " Liste partielle." : "");
            discovery.appendChild(status);
            const select = document.createElement("select");
            select.multiple = true;
            select.size = Math.min(8, Math.max(2, result.models.length));
            select.setAttribute("aria-label", "Modèles découverts");
            const priceText = info => {
              const price = v => v == null ? "?" : String(v);
              return info ? " · " + price(info.prompt_usd_per_million) + " / " +
                price(info.completion_usd_per_million) + " $/M (entrée / sortie)" : "";
            };
            for (const model of result.models) select.add(new Option(
              model + priceText(result.model_details?.[model]), model));
            discovery.appendChild(select);
            const selectAll = document.createElement("button");
            selectAll.type = "button";
            selectAll.textContent = "Sélectionner tous les modèles";
            selectAll.addEventListener("click", () => {
              for (const option of select.options) option.selected = true;
              select.dispatchEvent(new Event("change"));
            });
            discovery.appendChild(selectAll);
            if (c.kind === "allmodels") {
              const routeBtn = document.createElement("button");
              routeBtn.type = "button";
              routeBtn.textContent = "Choisir le fournisseur du modèle";
              const routeBox = document.createElement("div");
              routeBox.className = "stack";
              routeBtn.addEventListener("click", async () => {
                if (select.selectedOptions.length !== 1) {
                  routeBox.textContent = "Sélectionnez un seul modèle.";
                  return;
                }
                const model = select.value;
                routeBtn.disabled = true;
                routeBox.textContent = "Lecture des routes…";
                try {
                  const routes = await api(`/connections/${c.id}/discover-routes`, {method:"POST",json:{model}});
                  if (!card.isConnected || state.token !== token) return;
                  routeBox.replaceChildren();
                  const pick = document.createElement("select");
                  pick.setAttribute("aria-label","Fournisseur AllModels");
                  pick.add(new Option("Automatique : priorité au prix, repli sous plafonds",""));
                  const prices = new Map((routes.routes || []).filter(r=>r.provider_id).map(r=>[r.provider_id,r]));
                  const ids = [...routes.providers].sort((a,b)=>
                    (prices.get(a)?.prompt_usd_per_million ?? Infinity) -
                    (prices.get(b)?.prompt_usd_per_million ?? Infinity) ||
                    (prices.get(a)?.completion_usd_per_million ?? Infinity) -
                    (prices.get(b)?.completion_usd_per_million ?? Infinity) || a.localeCompare(b));
                  for (const id of ids) pick.add(new Option(id+priceText(prices.get(id)),id));
                  const priceRows = document.createElement("ul");
                  for (const info of routes.routes || []) {
                    const li = document.createElement("li");
                    li.textContent=(info.provider_id || info.provider_name || "Route non identifiée")+
                      priceText(info)+" · fenêtre "+(info.context_length ?? "?")+
                      (info.provider_id ? "" : " · ID non attesté");
                    priceRows.appendChild(li);
                  }
                  const caps = document.createElement("div");
                  caps.className="stack";
                  const inputs = {};
                  for (const [key,label] of [["prompt","Prix maximal entrée ($/M)"],["completion","Prix maximal sortie ($/M)"]]) {
                    const wrap=document.createElement("label");
                    wrap.textContent=label;
                    const input=document.createElement("input");
                    input.type="number";input.min="0";input.max="10000";input.step="any";input.value="10";
                    input.setAttribute("aria-label",label);wrap.append(input);caps.append(wrap);inputs[key]=input;
                  }
                  pick.addEventListener("change",()=>{
                    const info=prices.get(pick.value);
                    for (const [key,input] of Object.entries(inputs)) {
                      const rate=info?.[key+"_usd_per_million"];
                      if (typeof rate==="number") input.value=rate.toFixed(9).replace(/\.?0+$/,"")||"0";
                    }
                  });
                  const manual = document.createElement("input");
                  manual.placeholder = "Ou ID exact du fournisseur (documentation)";
                  manual.setAttribute("aria-label","ID fournisseur AllModels");
                  const save = document.createElement("button");
                  save.type = "button";
                  save.textContent = "Ajouter cette route";
                  const note = document.createElement("p");
                  note.className = "hint";
                  note.textContent = "Prix annoncés, non facturés. Les deux plafonds sont transmis à AllModels ; un fournisseur explicite interdit le repli.";
                  save.addEventListener("click",async()=>{
                    save.disabled = true;
                    const id = manual.value.trim() || pick.value;
                    try {
                      const limits=Object.values(inputs).map(input=>{
                        if (!input.value || !input.checkValidity() || !Number.isFinite(Number(input.value)))
                          throw new Error("Plafond de prix invalide.");
                        return Number(input.value).toFixed(9).replace(/\.?0+$/,"") || "0";
                      });
                      if (limits.every(v=>Number(v)===0)) throw new Error("Au moins un plafond doit être positif.");
                      const identity=model+(id?"@"+id:"")+"~"+limits.join("~");
                      await api(`/connections/${c.id}`,{method:"PATCH",json:{
                        models:[...new Set([...(c.models||[]),identity])],
                        expected_revision:routes.revision}});
                      await refreshProviders();
                    } catch(ex) { note.textContent=String(ex.message||ex);save.disabled=false; }
                  });
                  routeBox.append(priceRows,pick,manual,caps,save,note);
                } catch(ex) {
                  routeBox.textContent=String(ex.message||ex)+" — utilisez Modifier et auteur/modèle@fournisseur pour une route manuelle.";
                } finally {routeBtn.disabled=false;}
              });
              discovery.append(routeBtn,routeBox);
            }
            const add = document.createElement("button");
            add.type = "button";
            add.textContent = "Ajouter les modèles sélectionnés";
            add.disabled = true;
            select.addEventListener("change", () => { add.disabled = !select.selectedOptions.length; });
            add.addEventListener("click", async () => {
              add.disabled = true;
              try {
                const models = [...new Set([...(c.models || []), ...[...select.selectedOptions].map(o=>o.value)])];
                await api(`/connections/${c.id}`, {method:"PATCH", json:{models,expected_revision:result.revision}});
                await refreshProviders();
              } catch(ex) {
                status.textContent = String(ex.message || ex);
                add.disabled = false;
              }
            });
            discovery.appendChild(add);
          } catch(ex) {
            discovery.textContent = String(ex.message || ex);
          } finally { btn.disabled = false; }
        });
        box.appendChild(card);
      }
      box.querySelectorAll("[data-test-conn]").forEach((btn) => {
        btn.addEventListener("click", () =>
          testProviderPack(null, btn.getAttribute("data-test-conn"))
        );
      });
      box.querySelectorAll("[data-disable-conn]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.getAttribute("data-disable-conn");
          const c = (data.connections || []).find((x) => x.id === id);
          if (!c) return;
          if (c.enabled) await api(`/connections/${id}/disable`, { method: "POST" });
          else await api(`/connections/${id}`, { method: "PATCH", json: { enabled: true } });
          await refreshProviders();
        });
      });
      box.querySelectorAll("[data-edit-conn]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.getAttribute("data-edit-conn");
          const c = (data.connections || []).find((x) => x.id === id);
          if (!c) return;
          const label = window.prompt("Libellé", c.label || c.kind);
          if (label === null) return;
          const models = window.prompt(
            "Modèles (virgules)",
            (c.models || []).join(", ")
          );
          if (models === null) return;
          const base_url = window.prompt("Base URL", c.base_url || "");
          if (base_url === null) return;
          await api(`/connections/${id}`, {
            method: "PATCH",
            json: {
              label,
              models: models.split(",").map((s) => s.trim()).filter(Boolean),
              base_url,
              expected_revision: c.revision,
            },
          });
          await refreshProviders();
        });
      });
      box.querySelectorAll("[data-renew-conn]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.getAttribute("data-renew-conn");
          const api_key = window.prompt("Nouvelle clé API (ne sera jamais affichée)");
          if (!api_key) return;
          await api(`/connections/${id}/renew-key`, {
            method: "POST",
            json: { api_key },
          });
          await refreshProviders();
        });
      });
    }

    persistWorkspace();
  }

  function rebuildModelSelect(preferredModel = "") {
    const sel = $("#chat-provider");
    const modelSel = $("#chat-model");
    if (!sel || !modelSel) return;
    const opt = sel.selectedOptions[0];
    modelSel.innerHTML = "";
    if (!opt || !opt.dataset.provider) return;
    const provider = opt.dataset.provider || "";
    const connectionId = opt.dataset.connectionId || null;
    const models = new Set();
    if (opt.dataset.model) models.add(opt.dataset.model);
    const catalog = state.providerCatalog || {};
    if (connectionId) {
      for (const c of catalog.connections || []) {
        if (!c.enabled || c.id !== connectionId) continue;
        (c.models || []).forEach(m => {
          if (!Array.isArray(catalog.connection_models) || catalog.connection_models.some(
            row => row.connection_id === c.id && row.model === m && row.available)) models.add(m);
        });
      }
    } else {
      for (const p of catalog.providers || []) {
        if (p.available && p.provider === provider) models.add(p.model);
      }
    }
    if (!models.size) {
      for (const p of catalog.providers || []) {
        if (p.provider === provider) models.add(p.model);
      }
    }
    for (const m of models) {
      const o = document.createElement("option");
      o.value = m;
      o.textContent = m;
      modelSel.appendChild(o);
    }
    if (preferredModel && models.has(preferredModel)) modelSel.value = preferredModel;
    else if (opt.dataset.model) modelSel.value = opt.dataset.model;
    // Effort levels stay Auto / Rapide / Approfondi for the selected model pack.
    const effortSel = $("#chat-effort");
    if (effortSel && !effortSel.options.length) {
      for (const [v, label] of [
        ["auto", "Auto"],
        ["rapide", "Rapide"],
        ["approfondi", "Approfondi"],
      ]) {
        const o = document.createElement("option");
        o.value = v;
        o.textContent = label;
        effortSel.appendChild(o);
      }
    }
  }

  async function testProviderPack(name, connectionId) {
    const out = $("#provider-test-result");
    out.hidden = false;
    try {
      const payload = {};
      if (connectionId) payload.connection_id = connectionId;
      if (name) payload.provider = name;
      const data = await api("/providers/test", {
        method: "POST",
        json: payload,
      });
      out.textContent = data.message || JSON.stringify(data);
      out.className = data.ok && data.inference ? "hint" : "error";
      if (data.ok) await refreshProviders();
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
      const mime = a.content_type || "application/octet-stream";
      const digest = (a.content_hash || "").slice(0, 12);
      const runId = (a.provenance && a.provenance.run_id) || "";
      const runLink = runId
        ? `<a href="#run-${escapeHtml(runId)}" data-run="${escapeHtml(runId)}">run ${escapeHtml(runId.slice(0, 8))}</a>`
        : "—";
      li.innerHTML = `<strong>${escapeHtml(a.filename)}</strong>
        · <span class="hint">${escapeHtml(mime)}</span>
        · ${a.byte_size} B
        · digest ${escapeHtml(digest)}
        · ${runLink}
        <div class="row">
          <a href="/attachments/${a.id}/download">télécharger</a>
          <button type="button" class="ghost" data-preview-att="${a.id}">aperçu</button>
          <button type="button" class="ghost" data-save-att="${a.id}">sauver au projet</button>
        </div>
        <pre class="code-view" hidden data-preview-box="${a.id}"></pre>`;
      ul.appendChild(li);
    }
    ul.querySelectorAll("[data-preview-att]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.getAttribute("data-preview-att");
        const prev = await api(`/attachments/${id}/preview`);
        const box = ul.querySelector(`[data-preview-box="${id}"]`);
        if (!box) return;
        box.hidden = false;
        box.textContent = prev.preview_kind === "text"
          ? (prev.content || "")
          : `(binaire ${prev.mime}, ${prev.byte_size} B, digest ${prev.digest})`;
      });
    });
    ul.querySelectorAll("[data-save-att]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.getAttribute("data-save-att");
        if (!state.projectId) {
          alert("Sélectionnez un projet");
          return;
        }
        await api(`/attachments/${id}/save-to-project`, {
          method: "POST",
          json: { project_id: state.projectId },
        });
        await refreshProjectSources();
        await refreshLibrary();
      });
    });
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
      opt.dataset.hash = v.content_hash || "";
      verSelect.appendChild(opt);
    }
    const target = version || meta.artifact.latest_version;
    verSelect.value = String(target);
    $("#artifact-title").value = meta.artifact.title || "";
    $("#artifact-language").value = meta.artifact.language || "";
    const content = await api(`/artifacts/${id}/content?version=${target}`);
    $("#artifact-editor").value = content.content || "";
    state.activeArtifactVersion = Number(content.version || target);
    state.activeArtifactHash = content.content_hash || "";
    $("#artifact-diff").hidden = true;
    $("#artifact-preview").hidden = true;
    const execOut = $("#artifact-exec-out");
    if (execOut) execOut.hidden = true;
    const digest = (state.activeArtifactHash || "").slice(0, 12);
    $("#canvas-status").textContent =
      `Chargé ${meta.artifact.title} v${target}` + (digest ? ` · ${digest}` : "");
    await refreshArtifacts();
  }

  function openArtifactTab(id, version) {
    window.DMMissions?.close();
    $$("nav [data-tab]").forEach((b) => b.classList.remove("active"));
    const tab = document.querySelector('nav [data-tab="canvas"]');
    if (tab) tab.classList.add("active");
    $$("[data-panel]").forEach((p) => {
      p.hidden = p.getAttribute("data-panel") !== "canvas";
    });
    loadArtifact(id, version).catch(ex => { $("#canvas-status").textContent = ex.message; });
  }

  function showRail(artifactId, title, snippet, version) {
    state.railArtifactId = artifactId;
    state.railArtifactVersion = version;
    const rail = $("#chat-canvas-rail");
    const layout = document.querySelector(".chat-layout");
    inspectionSeq++; navigation.show("chat-canvas-rail");
    $("#rail-title").textContent = title || "Code";
    $("#rail-snippet").textContent = snippet || "";
  }

  function hideRail() {
    state.railArtifactId = null;
    state.railArtifactVersion = null;
    navigation.close("chat-canvas-rail");
  }

  let inspectionSeq = 0, inspectionSections = null;
  function paintInspection() {
    if (!inspectionSections) return;
    const mode=$("#chat-run-inspector-filter").value;
    const {summary,context,calls,trace}=inspectionSections;
    $("#chat-run-inspector-body").textContent=[
      ...summary,...(mode==="all"||mode==="context"?context:[]),
      ...(mode==="all"||mode==="calls"?calls:[]),
      ...(mode==="all"||mode==="trace"?trace:[])
    ].join("\n");
  }
  $("#chat-run-inspector-filter").addEventListener("change",paintInspection);
  $("#chat-run-inspector-close")?.addEventListener("click", () => {
    inspectionSeq++; navigation.close("chat-run-inspector");
  });
  async function inspectChatRun(runId) {
    const seq = ++inspectionSeq, token = state.token, conversation = state.conversationId;
    navigation.show("chat-run-inspector");
    inspectionSections=null;
    $("#chat-run-inspector-filter").value="all";
    $("#chat-run-inspector-body").textContent="Chargement…";
    try {
      const row = await api("/runs/"+encodeURIComponent(runId)+"/inspect");
      if(seq !== inspectionSeq || token !== state.token || conversation !== state.conversationId || navigation.current()!=="chat-run-inspector")return;
      const b=row.budget || {};
      const lines=[row.provider+" / "+row.model, "État : "+row.state,
        "Budget engagé (estimations/réservations) : "+Number(b.cost_usd_used||0).toFixed(6)+" $ / "+b.max_cost_usd+" $",
        "Sous-total chiffré (partiel si inconnus) : "+(row.cost_summary?.known_subtotal_usd==null?"inconnu":Number(row.cost_summary.known_subtotal_usd).toFixed(6)+" $")+
          " · appels sans coût : "+(row.cost_summary?.unknown_calls??"?"),
        "Coût déclaré fournisseur : "+(row.cost_summary?.provider_reported_subtotal_usd==null?"non disponible":Number(row.cost_summary.provider_reported_subtotal_usd).toFixed(6)+" $"),
        "Coût selon tarif indicatif : "+(row.cost_summary?.tariff_estimate_subtotal_usd==null?"non disponible":Number(row.cost_summary.tariff_estimate_subtotal_usd).toFixed(6)+" $"),
        "Étapes : "+b.steps_used+" / "+b.max_steps];
      const contextLines=["","Contexte initial et réassemblages (métadonnées enregistrées) : "+(row.context_count??row.contexts?.length??0)];
      for(const x of row.contexts||[]){
        const g=x.generation||{}, parts=x.breakdown||{};
        contextLines.push("",x.kind==="rebudget"?"Réassemblage avant appel "+(x.call_index??"?"):"Contexte initial",
          "Entrée estimée : "+(g.input_tokens??"non mesurée")+" tokens",
          "Plafond de sortie autorisé : "+(g.effective_ceiling??g.output_tokens??"inconnu")+" tokens",
          "Fenêtre : "+(g.window??"inconnue")+" · "+(g.measure_quality||""),
          "Blocs : "+(x.blocks??"non enregistré")+" · mémoires : "+(x.memory_hits??"non enregistré")+" · historique : "+(x.history_blocks??"non enregistré"),
          ...(x.prompt_profile?.selected?["Profil d’instructions : "+x.prompt_profile.selected+" · "+x.prompt_profile.reason+" · "+x.prompt_profile.prompt_id+" @ "+x.prompt_profile.prompt_version+" · "+x.prompt_profile.system_chars+" caractères système"]:[]),
          "Caractères mesurés : "+(x.body_chars??"?")+" · contenu : "+(parts.content_chars??"?")+" · outils : "+(parts.tools_chars??"?")+" · images : "+(parts.image_chars??"?")+" · enveloppe : "+(parts.envelope_chars??"?"),
          "Empreinte : "+(x.request_hash||"indisponible"));
        if(g.adjustment_reason)contextLines.push("Ajustement : "+g.adjustment_reason);
        if(g.fits===false)contextLines.push("Ne tient pas dans la fenêtre.");
      }
      if(row.truncated?.contexts)contextLines.push("Affichage limité aux 16 derniers assemblages.");
      const callLines=["","Appels enregistrés ("+row.usage_count+")"];
      for(const u of row.usage||[])callLines.push([u.phase||u.purpose||u.kind,u.model,"in="+(u.input_tokens??"?"),
        "out="+(u.output_tokens??"?"),"cache="+(u.cache_read_tokens??"?"),
        u.cost_usd==null?"coût inconnu":u.cost_usd+" $ ("+(u.cost_source||"source non attestée")+")",u.reserved_cost_usd==null?"":"réservé="+Number(u.reserved_cost_usd).toFixed(6)+" $",u.budget_charge_usd==null?"":"engagé="+Number(u.budget_charge_usd).toFixed(6)+" $",u.latency_ms==null?"":u.latency_ms+" ms",u.quality].filter(Boolean).join(" · "));
      if(row.truncated?.usage)callLines.push("Affichage limité aux 64 derniers appels.");
      const traceLines=["","Décisions et outils ("+row.trace_count+")"];
      for(const e of row.trace||[])traceLines.push([e.seq,e.type,e.state,e.strategy,e.method,e.phase,e.role,e.tool,e.status,e.outcome,e.finish_reason,e.reason,e.error_type,e.refused?"refusé":e.ok===false?"échec":e.ok===true?"ok":""].filter(Boolean).join(" · "));
      if(row.truncated?.trace)traceLines.push("Affichage limité aux 100 derniers événements.");
      inspectionSections={summary:lines,context:contextLines,calls:callLines,trace:traceLines};
      paintInspection();
      navigation.show("chat-run-inspector");
      $("#chat-run-inspector").scrollIntoView({block:"nearest"});
    } catch(ex){if(seq===inspectionSeq&&token===state.token&&conversation===state.conversationId&&navigation.current()==="chat-run-inspector")$("#chat-run-inspector-body").textContent="Diagnostic indisponible : "+ex.message;}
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
        showRail(r.artifact_id, r.title, (content.content || "").slice(0, 1200), r.version);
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
      regen.classList.add("ordinary-chat-action");
      regen.addEventListener("click", async () => {
        if(state.sending||state.activeRunId||state.switching)return;
        state.sending=true; regen.disabled=true;
        setChatError("");
        try {
          await window.DMPersonal?.flush();
          const sel = composerSelection();
          let max_output_tokens = null;
          try {
            max_output_tokens = resolveComposerCeiling();
          } catch (ceilErr) {
            setChatError(String(ceilErr.message || ceilErr));
            return;
          }
          const regenBody = {
            provider: sel.provider || state.lastProvider || undefined,
            model: sel.model,
            effort: sel.effort,
            connection_id: sel.connection_id,
          };
          if (max_output_tokens !== null) regenBody.max_output_tokens = max_output_tokens;
          const posted = await api(
            `/conversations/${state.conversationId}/messages/${message.id}/regenerate`,
            {
              method: "POST",
              json: regenBody,
            }
          );
          await followRunStream(posted, { skipOptimisticUser: true, regenerated: true });
        } catch (ex) {
          setChatError(String(ex.message || ex));
        } finally {state.sending=false;regen.disabled=false;}
      });
      actions.appendChild(regen);
      if (message.run_id) {
        const inspect = document.createElement("button"); inspect.type="button"; inspect.className="ghost";
        inspect.textContent="Diagnostic du tour"; inspect.addEventListener("click",()=>inspectChatRun(message.run_id));
        actions.appendChild(inspect);
      }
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

  function clearAgenticStatus() {
    state.agenticConversation = null;
    state.agenticGoal = "";
    $("#chat-agentic-status").hidden = true;
    $("#chat-agentic-status").textContent = "";
    $("#chat-mission-suggest").hidden = true;
  }
  function showAgenticEvent(event, conversationId, goal) {
    if (conversationId !== state.conversationId) return;
    const data = event.payload || {};
    const panel = $("#chat-agentic-status");
    state.agenticConversation = conversationId;
    if (event.event_type === "agent.route") {
      const labels = {direct:"Réponse directe", react:"ReAct avec outils", research:"Recherche approfondie",
        delegated:"Délégation consultative autorisée (2 appels max.)", mission_candidate:"Mission durable conseillée (non créée)"};
      panel.textContent = labels[data.strategy] || "";
      panel.hidden = !panel.textContent;
      state.agenticGoal = data.strategy === "mission_candidate" ? goal || "" : "";
      $("#chat-mission-suggest").hidden = !state.agenticGoal;
    } else if (event.event_type === "agent.delegated" || event.event_type === "agent.result") {
      const label = event.event_type === "agent.delegated" ? "Consultation en cours" :
        data.status === "complete" ? "Contribution consultative reçue" :
        data.status === "uncertain" ? "Consultation incertaine · arrêt" : "Contribution non valide";
      panel.textContent = label + " · " + (data.role || "") + " · " + (data.model || "");
      panel.hidden = false;
    }
  }
  $("#chat-mission-suggest")?.addEventListener("click", () => {
    if (state.agenticConversation !== state.conversationId || !state.agenticGoal) return;
    activateTab("missions");
    window.DMMissions?.newMission(state.agenticGoal);
  });

  async function followRunStream(posted, opts = {}) {
    if (!opts.resume) clearAgenticStatus();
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
    if (posted.run?.model || posted.run?.provider) {
      let meta = assistant.querySelector(".msg-model");
      if (!meta) {
        meta = document.createElement("div");
        meta.className = "msg-model";
        assistant.appendChild(meta);
      }
      meta.textContent = [posted.run.provider, posted.run.model].filter(Boolean).join(" / ");
    }
    // Freeze conversation id for this stream (reconnect / late events).
    const conversationId = state.conversationId;
    assistant.dataset.conversationId = conversationId || "";

    // Seed prefix so resume with ?cursor=N keeps prefix+suffix (not suffix alone).
    let streamed =
      assistant.dataset.streamedText ||
      "";
    if (!streamed && opts.resume) {
      const prior = assistant.querySelector(".msg-body");
      if (prior && prior.dataset.rawText) streamed = prior.dataset.rawText;
    }
    let lastEventId = Number(opts.cursor || 0) || 0;
    let completed = false;
    if (state.activeEs) {
      try { state.activeEs.close(); } catch {}
    }
    const cursor = lastEventId > 0 ? lastEventId : 0;
    if (streamed) {
      const body = assistant.querySelector(".msg-body") || (() => {
        const d = document.createElement("div");
        d.className = "msg-body";
        assistant.prepend(d);
        return d;
      })();
      body.dataset.rawText = streamed;
      body.innerHTML = renderMarkdown(streamed);
      assistant.dataset.streamedText = streamed;
    }
    const es = new EventSource(
      posted.stream_url + `?cursor=${cursor}`,
      { withCredentials: true }
    );
    state.activeEs = es;
    es.onmessage = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (data.run_id && runKey && data.run_id !== runKey) return;
        // No cross-thread writes from late SSE frames.
        if (state.conversationId && conversationId && state.conversationId !== conversationId) {
          return;
        }
        if (assistant.dataset.conversationId && state.conversationId &&
            assistant.dataset.conversationId !== state.conversationId) {
          return;
        }
        if (typeof data.seq === "number") {
          lastEventId = Math.max(lastEventId, data.seq);
          state.lastEventSeq = lastEventId;
          assistant.dataset.lastSeq = String(lastEventId);
        }
        if (data.event_type === "run.call_record" || data.event_type === "run.usage" || data.event_type === "run.aux_complete") window.DMPersonal?.refreshUsage();
        if (["agent.route","agent.delegated","agent.result"].includes(data.event_type)) {
          showAgenticEvent(data, conversationId, posted.run?.goal || "");
        }
        if (data.event_type === "message.token") {
          streamed += data.payload?.text || "";
          assistant.dataset.streamedText = streamed;
          const body = assistant.querySelector(".msg-body") || (() => {
            const d = document.createElement("div");
            d.className = "msg-body";
            assistant.prepend(d);
            return d;
          })();
          body.dataset.rawText = streamed;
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
          "run.output_limited",
          "run.refused",
        ];
        if (terminal.includes(data.event_type)) {
          completed = true;
          // COMPLETE only for run.completed — limit/refuse/cancel/error stay fragments.
          assistant.dataset.partial = data.event_type === "run.completed" ? "0" : "1";
          if (typeof data.seq === "number") state.lastEventSeq = data.seq;
          es.close();
          state.activeEs = null;
          state.activeRunId = null;
          persistWorkspace();
          window.DMPersonal?.refreshUsage();
          $("#btn-cancel-run").hidden = true;
          const statusLabel = {
            "run.completed": `Terminé · ${posted.run?.model || provider}`,
            "run.output_limited": "Sortie limitée",
            "run.refused": "Refus modèle",
            "run.cancelled": "Annulé / interrompu",
            "run.failed": "Erreur",
            "run.budget_exceeded": "Budget épuisé",
          };
          setChatStatus(statusLabel[data.event_type] || `Fin : ${data.event_type}`);
          (async () => {
            try {
              const msgs = await api(`/conversations/${conversationId}/messages`);
              if(conversationId!==state.conversationId)return;
              renderThread(msgs.messages || []);
              await refreshThreads();
              const last = (msgs.messages || [])
                .slice()
                .reverse()
                .find((m) => m.role === "assistant" && (!runKey || m.run_id === runKey));
              if (last && (last.artifact_refs || []).length) {
                const r = last.artifact_refs[0];
                const c = await api(`/artifacts/${r.artifact_id}/content?version=${r.version}`);
                if(conversationId!==state.conversationId)return;
                showRail(r.artifact_id, r.title, (c.content || "").slice(0, 1200), r.version);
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
      state.lastEventSeq = lastEventId;
      // Keep activeRunId for cancel / reload; UI resume re-attaches with ?cursor=.
      persistWorkspace();
      $("#btn-cancel-run").hidden = !state.activeRunId;
    };
  }

  function selectCeilingOption(selectEl, customInput, value) {
    if (!selectEl) return;
    const raw = value == null || value === "" ? "" : String(value);
    const known = ["", "auto", "4096", "8192", "16384", "32768", "65536"];
    if (known.includes(raw)) {
      selectEl.value = raw;
      if (customInput) customInput.value = "";
    } else if (raw && /^\d+$/.test(raw)) {
      selectEl.value = "custom";
      if (customInput) customInput.value = raw;
    } else {
      selectEl.value = selectEl.id === "thread-ceiling" ? "" : "auto";
    }
  }

  async function loadPrompts() {
    const data = await api("/settings/prompts");
    $("#prompts-form [name=profile_instructions]").value = data.profile_instructions || "";
    selectCeilingOption(
      $("#profile-ceiling"),
      $("#profile-ceiling-custom"),
      data.generation_ceiling || "auto"
    );
    let threadCeil = "";
    if (state.conversationId) {
      try {
        const convs = await api("/conversations");
        const hit = (convs.conversations || []).find((c) => c.id === state.conversationId);
        threadCeil = hit?.generation_ceiling || "";
      } catch {}
    }
    selectCeilingOption($("#thread-ceiling"), $("#thread-ceiling-custom"), threadCeil);
    syncCeilingCustomVisibility();
    const st = $("#ceiling-status");
    if (st) {
      st.textContent = `Profil=${data.generation_ceiling || "auto"} · Fil=${threadCeil || "hériter"}`;
    }
  }

  async function openMissionChat(conversationId = state.conversationId, projectId = state.projectId) {
    if (!conversationId) return;
    if (state.sending || state.activeRunId || state.switching) {
      if (conversationId !== state.conversationId) throw new Error("Un chat est en cours ; terminez-le avant de changer de fil.");
      activateTab("overview");
      return;
    }
    const token = state.token, priorConversation = state.conversationId;
    const listed=await api("/conversations");
    const row=(listed.conversations||[]).find(x=>x.id===conversationId);
    if(!row||row.archived)throw new Error("Fil inaccessible ou archivé");
    const msgs = await api(`/conversations/${conversationId}/messages`);
    if (token !== state.token || priorConversation !== state.conversationId || state.activeRunId || state.sending || state.switching) return;
    if (conversationId !== priorConversation) {
      await window.DMPersonal?.flush();await window.DMMulti?.flush();
      if(token!==state.token||priorConversation!==state.conversationId)return;
      saveComposerDraft();
      state.conversationId = conversationId;
      state.projectId = row.project_id || null;updateChatIdentity(row);
      clearPendingAttachments();
      persistWorkspace();
      restoreComposerDraft(); hideRail();
      updateComposerProjectLabel();
      await refreshProjectsRail();
      await refreshComposerSources();
    }
    renderThread(msgs.messages || []);
    setChatStatus("Conversation ouverte");
    activateTab("overview");
    refreshArtifacts().catch(() => {});
  }

  window.DMMissions?.init({ api, state, composerSelection, activateTab, openMissionChat });
  window.DMPersonal?.init({api,state,composerSelection});
  window.DMMulti?.init({api,state,openMissionChat,refreshThreads,renderThread,renderMarkdown,setChatError,setChatStatus,clearComposerDraft,saveComposerDraft,autosizeChatInput});
  $("#btn-mission-from-chat")?.addEventListener("click", () => {
    activateTab("missions");
    window.DMMissions?.newMission($("#chat-input").value);
  });

  // Tabs (+ gear → Réglages)
  function activateTab(name) {
    $$("nav [data-tab], #btn-settings").forEach((b) => {
      b.classList.toggle("active",b.dataset.tab===name);
      if(b.dataset.tab===name)b.setAttribute("aria-current","page");
      else b.removeAttribute("aria-current");
    });
    $$("[data-panel]").forEach((p) => {
      p.hidden = p.getAttribute("data-panel") !== name;
    });
    if(name!=="overview"){inspectionSeq++;navigation.close();}
    if(name==="projects"){projectStatus("");refreshProjectsRail();}
    if (name === "missions") window.DMMissions?.open();
    else window.DMMissions?.close();
    if (name === "capabilities") refreshCapabilities();
    const token=state.token;
    const refreshPanel=(label,fn)=>fn().then(()=>{
      if(token===state.token){startupFailures.delete(label);paintStartupStatus();}
    }).catch(()=>{
      if(token===state.token){startupFailures.set(label,true);paintStartupStatus();}
    });
    if (name === "library") refreshPanel("bibliothèque",refreshLibrary);
    if (name === "canvas") refreshPanel("canvas",refreshArtifacts);
    if (name === "settings") {
      window.DMPersonal?.loadProfile();
      refreshProviders().catch(()=>{});
      refreshMemories();
      refreshLocalFolders();
      refreshRemoteStatus();
      loadPrompts().catch(() => {});
    }
  }
  $$("nav [data-tab], #btn-settings").forEach((btn) => {
    btn.addEventListener("click", () => activateTab(btn.dataset.tab));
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
          password_cipher: await encryptPasswordB64(fd.get("password")),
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
          password_cipher: await encryptPasswordB64(fd.get("password")),
        },
      });
      await afterAuth(data);
    } catch (ex) {
      err.textContent = String(ex.message || ex);
      err.hidden = false;
    }
  });

  $("#btn-logout").addEventListener("click", async () => {
    try { await window.DMPersonal?.flush(); await window.DMMulti?.flush(); } catch(ex) { setChatError(ex.message); return; }
    saveComposerDraft();
    try { await api("/auth/logout", { method: "POST" }); } catch {}
    state.token = "";
    localStorage.removeItem("dm_token");
    // Keep conversation ids so a new login on the same browser can resume.
    showLogin();
  });

  async function newChat(projectId=null,temporary=false) {
    if(state.sending||state.activeRunId||state.switching){setChatError("Terminez le run avant de changer de fil.");return;}
    if(!state.workspaceReady){setChatError("Réessayez d’abord le chargement de la conversation.");return;}
    state.switching=true;
    try{
      await window.DMPersonal?.flush();await window.DMMulti?.flush();
      saveComposerDraft();hideRail();clearAgenticStatus();
      await bootstrapWorkspace({forceNew:true,projectId,temporary});
      state.historyProjectId=null;$("#threads-scope").value=temporary?"temporary":"all";$("#threads-archived").checked=false;$("#threads-search").value="";
      await refreshThreads();activateTab("overview");
      $("#chat-input").focus();
    }catch(ex){setChatError(ex.message);projectStatus(ex.message);}
    finally{state.switching=false;}
  }
  $("#btn-new-chat").addEventListener("click",()=>newChat(state.projectId));
  $("#history-new").addEventListener("click",()=>newChat());
  $("#btn-temporary-chat").addEventListener("click",()=>newChat(null,true));


  $("#btn-cancel-run")?.addEventListener("click", async () => {
    if (!state.activeRunId) return;
    try {
      await api(`/runs/${state.activeRunId}/cancel`, { method: "POST" });
      setChatStatus("Arrêt demandé…");
    } catch (ex) {
      setChatError(String(ex.message || ex));
    }
  });


  $("#citation-close")?.addEventListener("click", () => {
    navigation.close("citation-panel");
  });

  function composerSelection() {
    const sel = $("#chat-provider");
    const opt = sel?.selectedOptions?.[0];
    if (!opt?.dataset?.provider || !sel.value || !$("#chat-model")?.value)
      throw new Error("Choisir explicitement un modèle disponible.");
    const provider = opt.dataset.provider;
    const model = $("#chat-model")?.value || opt?.dataset?.model || "";
    const effort = $("#chat-effort")?.value || "auto";
    const connection_id = opt?.dataset?.connectionId || null;
    return { provider, model, effort, connection_id };
  }

  function resolveComposerCeiling() {
    const sel = $("#chat-ceiling");
    if (!sel) return null;
    const v = sel.value;
    if (!v) return null; // inherit
    if (v === "custom") {
      const n = Number($("#chat-ceiling-custom")?.value);
      if (!Number.isFinite(n) || n <= 0) {
        throw new Error("Plafond tour invalide");
      }
      return n;
    }
    if (v === "auto") return "auto";
    const n = Number(v);
    if (!Number.isFinite(n) || n <= 0) throw new Error("Plafond tour invalide");
    return n;
  }

  function syncCeilingCustomVisibility() {
    const turn = $("#chat-ceiling")?.value;
    const turnCustom = $("#chat-ceiling-custom");
    if (turnCustom) turnCustom.hidden = turn !== "custom";
    const profile = $("#profile-ceiling")?.value;
    const profileWrap = $("#profile-ceiling-custom-wrap");
    if (profileWrap) profileWrap.hidden = profile !== "custom";
    const thread = $("#thread-ceiling")?.value;
    const threadWrap = $("#thread-ceiling-custom-wrap");
    if (threadWrap) threadWrap.hidden = thread !== "custom";
  }

  $("#chat-ceiling")?.addEventListener("change", syncCeilingCustomVisibility);
  $("#profile-ceiling")?.addEventListener("change", syncCeilingCustomVisibility);
  $("#thread-ceiling")?.addEventListener("change", syncCeilingCustomVisibility);

  function autosizeChatInput() {
    updateComposerMode();
    const input = $("#chat-input");
    if (!input || input.tagName !== "TEXTAREA") return;
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 192)}px`;
  }

  function updateComposerMode() {
    const input = $("#chat-input");
    if (!input) return;
    for (const b of $$("[data-research-prefix]"))
      b.setAttribute("aria-pressed", String(input.value.startsWith(b.dataset.researchPrefix)));
  }
  $$("[data-research-prefix]").forEach(b => b.addEventListener("click", () => {
    const input = $("#chat-input");
    const previous = Array.from($$("[data-research-prefix]"), x=>x.dataset.researchPrefix)
      .find(prefix=>input.value.startsWith(prefix));
    const text = previous ? input.value.slice(previous.length) : input.value;
    input.value = previous === b.dataset.researchPrefix ? text : b.dataset.researchPrefix + text;
    autosizeChatInput(); updateComposerMode(); saveComposerDraft(); input.focus();
  }));
  for(const id of ["btn-toggle-projects","history-projects"])$("#"+id).addEventListener("click",()=>activateTab("projects"));
  $("#projects-back").addEventListener("click",()=>activateTab("overview"));
  document.addEventListener("keydown",ev=>{
    if(ev.key==="Escape"&&!$("#view-app").hidden){
      if(navigation.current()){inspectionSeq++;navigation.close();}
      else if(!$("#threads-rail").hidden)navigation.history(false);
    }
  });
  $("#chat-input")?.addEventListener("input", () => {
    autosizeChatInput();
    updateComposerMode();
    saveComposerDraft();
  });
  $("#chat-input")?.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
      ev.preventDefault();
      $("#chat-form")?.requestSubmit();
    }
  });

  $("#chat-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#chat-input");
    const content = input.value.trim();
    if (!content || !state.conversationId || state.sending || state.switching || state.activeRunId) return;
    if (!state.workspaceReady) {setChatError("Conversation non chargée : réessayez le chargement.");return;}
    if (state.uploadInFlight) { setChatError("Import en cours : attendez sa confirmation avant d’envoyer."); return; }
    try { if(await window.DMMulti?.handleSend(content))return; } catch(ex){setChatError(ex.message);return;}
    if(state.sending||state.switching||state.activeRunId)return;
    let max_output_tokens;
    try { max_output_tokens = resolveComposerCeiling(); }
    catch (ex) { setChatError(ex.message); return; }
    const conversation = state.conversationId, token = state.token;
    state.sending = true;
    $("#btn-send-chat").disabled = true;
    setChatError("");
    try { await window.DMPersonal?.flush(); } catch(ex) {
      setChatError(ex.message); state.sending=false; $("#btn-send-chat").disabled=false; return;
    }
    if(conversation!==state.conversationId||token!==state.token){state.sending=false;$("#btn-send-chat").disabled=false;return;}
    let sel;
    try { sel = composerSelection(); }
    catch(ex) { setChatError(ex.message); state.sending=false; $("#btn-send-chat").disabled=false; return; }
    state.lastProvider = $("#chat-provider").value;
    state.lastModel = sel.model;
    state.lastEffort = sel.effort;
    persistWorkspace();
    const idempotencyKey =
      (window.crypto && crypto.randomUUID && crypto.randomUUID()) ||
      `k-${Date.now()}-${Math.random().toString(16).slice(2)}`;
    const attachmentIds = [...state.pendingAttachmentIds];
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
    clearComposerDraft(state.conversationId);
    autosizeChatInput();
    let posted;
    try {
      const payload = {
        content,
        provider: sel.provider,
        model: sel.model,
        effort: sel.effort,
        connection_id: sel.connection_id,
        idempotency_key: idempotencyKey,
        attachment_ids: attachmentIds,
      };
      if (max_output_tokens !== null) payload.max_output_tokens = max_output_tokens;
      posted = await api(`/conversations/${conversation}/messages`, {
        method: "POST",
        json: payload,
      });
      if (token !== state.token || conversation !== state.conversationId) return;
      clearPendingAttachments();
      await refreshComposerSources();
    } catch (ex) {
      if (token !== state.token || conversation !== state.conversationId) return;
      if (!input.value.trim()) input.value = content;
      saveComposerDraft();
      autosizeChatInput();
      assistant.remove();
      userEl.remove();
      setChatError(String(ex.message || ex));
      return;
    } finally { state.sending = false; $("#btn-send-chat").disabled = false; }
    // Remove optimistic bubbles; followRunStream owns the live assistant node.
    assistant.remove();
    if (token === state.token && conversation === state.conversationId) await followRunStream(posted, {});
  });

  $("#btn-composer-upload")?.addEventListener("click", async () => {
    const input = $("#composer-files"), button = $("#btn-composer-upload");
    if (!input?.files?.length || state.uploadInFlight || state.sending || state.switching || state.activeRunId) return;
    const token=state.token, conversation=state.conversationId, project=state.projectId;
    const sameScope=()=>token===state.token && conversation===state.conversationId && project===state.projectId;
    const fd=new FormData();
    for(const file of input.files)fd.append("file",file);
    if(project)fd.set("project_id",project);
    state.uploadInFlight=true;button.disabled=true;input.disabled=true;
    $("#composer-attach-status").textContent="Import en cours…";
    try {
      const res=await fetch("/attachments",{method:"POST",headers:token?{Authorization:`Bearer ${token}`}:{},body:fd,credentials:"same-origin"});
      if(!res.ok)throw new Error(await res.text());
      const data=await res.json();
      // The upload is durable, but a late receipt must never attach to a
      // different conversation/project or a newly authenticated account.
      if(!sameScope())return;
      for(const a of data.attachments||(data.id?[data]:[])){
        if(a.id&&!state.pendingAttachmentIds.includes(a.id))state.pendingAttachmentIds.push(a.id);
        if(a.id)state.pendingAttachments[a.id]={filename:a.filename||a.id.slice(0,8),
          parse_status:a.parse_status||"ok",origin:attachmentOriginLabel(a)};
      }
      input.value="";
      await refreshProjectSources();await refreshComposerSources();await refreshLibrary();
    }catch(ex){if(sameScope())setChatError(String(ex.message||ex));}
    finally{
      state.uploadInFlight=false;button.disabled=false;input.disabled=false;
      if(!sameScope())input.value="";
      renderPendingAttachments();
    }
  });

  $("#rail-close")?.addEventListener("click", hideRail);
  $("#rail-open-full")?.addEventListener("click", () => {
    if (state.railArtifactId) openArtifactTab(state.railArtifactId, state.railArtifactVersion);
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
    try {
      await api(`/artifacts/${state.activeArtifactId}/versions`, {
        method: "POST",
        json: {
          content: $("#artifact-editor").value,
          title: $("#artifact-title").value,
          language: $("#artifact-language").value,
          summary: "Edited in canvas",
          base_version: state.activeArtifactVersion,
          expected_content_hash: state.activeArtifactHash,
        },
      });
      await loadArtifact(state.activeArtifactId);
      $("#canvas-status").textContent = "Nouvelle version enregistrée";
    } catch (err) {
      const msg = String(err && err.message || err);
      if (/conflict|VersionConflict/i.test(msg)) {
        $("#canvas-status").textContent =
          `Conflit de version — rechargez puis réessayez (${msg})`;
        return;
      }
      throw err;
    }
  });
  $("#artifact-version")?.addEventListener("change", () => {
    if (state.activeArtifactId) {
      loadArtifact(state.activeArtifactId, Number($("#artifact-version").value));
    }
  });
  $("#btn-exec-artifact")?.addEventListener("click", async () => {
    if (!state.activeArtifactId) return;
    const ver = Number(state.activeArtifactVersion || $("#artifact-version").value);
    const hash = state.activeArtifactHash;
    if (!hash) {
      $("#canvas-status").textContent = "Digest manquant — rechargez l'artefact";
      return;
    }
    $("#canvas-status").textContent = `Exécution v${ver} (${hash.slice(0, 12)})…`;
    const data = await api(`/artifacts/${state.activeArtifactId}/exec`, {
      method: "POST",
      json: { version: ver, content_hash: hash },
    });
    const box = $("#artifact-exec-out");
    $("#artifact-diff").hidden = true;
    $("#artifact-preview").hidden = true;
    if (box) {
      box.hidden = false;
      const lines = [
        `status=${data.status || (data.ok ? "ok" : "failed")}`,
        `exit=${data.exit_code}`,
        `version=${data.version} digest=${(data.content_hash || "").slice(0, 12)}`,
        "--- stdout ---",
        data.stdout || "",
        "--- stderr ---",
        data.stderr || "",
      ];
      if (data.error) lines.push(`error: ${data.error}`);
      if (Array.isArray(data.assets) && data.assets.length) {
        lines.push("--- assets ---");
        for (const a of data.assets) {
          lines.push(
            `${a.id || a.path || "?"} size=${a.byte_size ?? a.size ?? "?"} digest=${(a.content_hash || a.digest || "").slice(0, 12)}${a.publish_failed ? " PUBLISH_FAILED" : ""}`
          );
        }
      }
      box.textContent = lines.join("\n");
    }
    if (data.status === "unavailable") {
      $("#canvas-status").textContent =
        `Indisponible — ${data.error || "backend OS non prouvé"}`;
    } else if (data.demo_limited) {
      $("#canvas-status").textContent =
        `Exécuté (démo limitée) exit=${data.exit_code}`;
    } else {
      $("#canvas-status").textContent =
        `Exécuté v${ver} exit=${data.exit_code}`;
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
    const execOut = $("#artifact-exec-out");
    if (execOut) execOut.hidden = true;
  });
  $("#btn-preview-artifact")?.addEventListener("click", async () => {
    if (!state.activeArtifactId) return;
    const ver = $("#artifact-version").value;
    const data = await api(`/artifacts/${state.activeArtifactId}/preview?version=${ver}`);
    const frame = $("#artifact-preview");
    $("#artifact-diff").hidden = true;
    const execOut = $("#artifact-exec-out");
    if (execOut) execOut.hidden = true;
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
  $("#btn-download-artifact")?.addEventListener("click", async () => {
    if (!state.activeArtifactId) return;
    const ver = $("#artifact-version").value;
    const data = await api(`/artifacts/${state.activeArtifactId}/content?version=${ver}`);
    const blob = new Blob([data.content || ""], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download =
      data.download_filename ||
      (($("#artifact-title").value || "artifact") + `.v${ver}.txt`);
    a.click();
    URL.revokeObjectURL(a.href);
    $("#canvas-status").textContent =
      `Téléchargé ${a.download} (${(data.content || "").length} car.)`;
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
        current_cipher: await encryptPasswordB64(fd.get("current")),
        new_cipher: await encryptPasswordB64(fd.get("next")),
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
        password_cipher: await encryptPasswordB64(fd.get("password")),
      },
    });
    e.target.reset();
    alert("Compte créé (session courante inchangée)");
  });

  $("#ceiling-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const profileSel = $("#profile-ceiling")?.value || "auto";
    let profileCeiling = profileSel;
    if (profileSel === "custom") {
      const n = Number($("#profile-ceiling-custom")?.value);
      if (!Number.isFinite(n) || n <= 0) {
        setChatError("Plafond profil invalide");
        return;
      }
      profileCeiling = n;
    }
    const threadSel = $("#thread-ceiling")?.value ?? "";
    let threadCeiling = threadSel;
    if (threadSel === "custom") {
      const n = Number($("#thread-ceiling-custom")?.value);
      if (!Number.isFinite(n) || n <= 0) {
        setChatError("Plafond fil invalide");
        return;
      }
      threadCeiling = n;
    }
    try {
      await api("/settings/prompts", {
        method: "POST",
        json: { generation_ceiling: profileCeiling },
      });
      if (state.conversationId) {
        await api(`/conversations/${state.conversationId}`, {
          method: "PATCH",
          json: { generation_ceiling: threadCeiling },
        });
      }
      const st = $("#ceiling-status");
      if (st) {
        st.textContent = `Enregistré — profil=${profileCeiling} · fil=${threadCeiling === "" ? "hériter" : threadCeiling}`;
      }
      await loadPrompts();
    } catch (ex) {
      setChatError(String(ex.message || ex));
    }
  });

  $("#prompts-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api("/settings/prompts", {
      method: "POST",
      json: { profile_instructions: fd.get("profile_instructions") },
    });
  });

  $("#connection-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const out = $("#provider-test-result");
    try {
      await api("/connections", {
        method: "POST",
        json: {
          kind: fd.get("kind"),
          label: fd.get("label"),
          api_key: fd.get("api_key"),
          base_url: fd.get("base_url"),
          models: String(fd.get("models") || ""),
        },
      });
      e.target.reset();
      if (out) {
        out.hidden = false;
        out.className = "hint";
        out.textContent = "Connexion enregistrée (secret conservé côté serveur).";
      }
      await refreshProviders();
    } catch (ex) {
      if (out) {
        out.hidden = false;
        out.className = "error";
        out.textContent = String(ex.message || ex);
      }
    }
  });

  let threadQuerySeq = 0;
  async function refreshThreads(q = $("#threads-search")?.value.trim() || "") {
    const seq=++threadQuerySeq, token=state.token;
    const ul = $("#threads-list");
    if (!ul) return;
    $("#threads-status").textContent="Chargement…";
    try {
      let rows = [];
      const archived = $("#threads-archived")?.checked;
      const scope=$("#threads-scope").value;
      const data=await api(archived?"/conversations?archived=1":"/conversations");
      rows=window.DMWorkspaceNavigation.filterThreads(data.conversations||[],scope,state.historyProjectId||state.projectId,archived);
      if(q){
        const needle=q.toLowerCase();
        if(!archived&&scope!=="temporary"){
          const found=await api("/conversations/search?q="+encodeURIComponent(q)+"&limit=100");
          const ids=new Set((found.hits||[]).map(h=>h.conversation_id||h.id));
          rows=rows.filter(c=>ids.has(c.id)||String(c.display_title||c.title||"").toLowerCase().includes(needle));
        }else rows=rows.filter(c=>String(c.display_title||c.title||"").toLowerCase().includes(needle));
      }
      if(seq!==threadQuerySeq||token!==state.token)return;
      rows=window.DMWorkspaceNavigation.sortThreads(rows);
      const current=rows.find(x=>x.id===state.conversationId);if(current)updateChatIdentity(current);
      ul.replaceChildren();
      const project=scope==="project"?state.projects.find(p=>p.id===(state.historyProjectId||state.projectId)):null;
      $("#threads-status").textContent=(project?project.name+" · ":"")+(rows.length?rows.length+" conversation(s)":"Aucune conversation dans cette vue");
      for (const c of rows) {
        const li = document.createElement("li");
        const id = c.conversation_id || c.id;
        li.innerHTML = `<button type="button" class="ghost">${escapeHtml(c.display_title || c.title || "Nouveau chat")}</button>`;
        const open = li.querySelector("button");
        open.disabled = !!c.archived;
        if(id===state.conversationId){li.classList.add("current-thread");open.setAttribute("aria-current","page");}
        const detail=document.createElement("small");detail.textContent=(state.projects.find(p=>p.id===c.project_id)?.name||(c.project_id?"Projet":"Hors projet"))+(c.temporary?" · temporaire":"");li.appendChild(detail);
        if (!c.temporary && Number.isInteger(c.lifecycle_revision)) {
          const action = document.createElement("button");
          action.type = "button"; action.className = "ghost";
          action.textContent = c.archived ? "Restaurer" : "Archiver";
          action.addEventListener("click", async () => {
            if (state.sending || state.activeRunId || state.switching) { setChatError("Terminez le run avant de modifier le fil."); return; }
            action.disabled = true;
            try {
              if(state.conversationId===id)await window.DMMulti?.flush();
              await api(`/conversations/${id}/lifecycle`, {method:"POST",json:{action:c.archived?"restore":"archive",revision:c.lifecycle_revision}});
              if(c.archived){$("#threads-archived").checked=false;$("#threads-search").value="";$("#threads-scope").value="all";state.historyProjectId=null;}
              if (!c.archived && state.conversationId===id) {
                saveComposerDraft(); state.conversationId=null; state.activeRunId=null;
                updateChatIdentity(null);persistWorkspace(); renderThread([]); restoreComposerDraft();
                await bootstrapWorkspace();
              }
              await refreshThreads();
            } catch(ex) { setChatError(ex.message); action.disabled=false; }
          });
          li.appendChild(action);
        }
        open.addEventListener("click", async () => {
          if (state.sending || state.activeRunId || state.switching) { setChatError("Terminez le run avant de changer de fil."); return; }
          state.switching=true;
          try {
          await window.DMPersonal?.flush();await window.DMMulti?.flush();
          const msgs = await api(`/conversations/${id}/messages`);
          if(token!==state.token)return;
          if (state.activeEs) {
            try { state.activeEs.close(); } catch {}
            state.activeEs = null;
          }
          saveComposerDraft();
          state.conversationId = id;
          state.projectId = c.project_id || null;updateChatIdentity(c);
          hideRail(); clearAgenticStatus();
          clearPendingAttachments();
          persistWorkspace();
          renderThread(msgs.messages || []);
          restoreComposerDraft();
          setChatStatus("Conversation ouverte");
          updateComposerProjectLabel();
          await refreshProjectsRail();
          await refreshComposerSources();
          if(msgs.multi_chat){state.activeRunId=null;state.lastEventSeq=0;}
          await reattachActiveRun();
          await refreshThreads();if(matchMedia("(max-width: 760px)").matches)navigation.history(false);
          } catch(ex){setChatError(ex.message);} finally {state.switching=false;}
        });
        ul.appendChild(li);
      }
    } catch (ex) {
      if(seq===threadQuerySeq&&token===state.token)$("#threads-status").textContent="Historique indisponible : "+ex.message;
    }
  }

  $("#btn-toggle-threads").addEventListener("click",()=>{navigation.history($("#threads-rail").hidden);if(!$("#threads-rail").hidden)refreshThreads();});
  $("#threads-rail-close").addEventListener("click",()=>navigation.history(false));
  $("#threads-scope").addEventListener("change",()=>{state.historyProjectId=null;refreshThreads();});
  $("#threads-archived").addEventListener("change",()=>refreshThreads());
  $("#threads-search").addEventListener("input",()=>refreshThreads());
  $("#project-select").addEventListener("change",async e=>{
    state.managedProjectId=e.target.value||"";
    projectStatus("");await refreshProjectsRail();
  });
  $("#project-open-chat").addEventListener("click",()=>{
    if(!state.managedProjectId)return;
    state.historyProjectId=state.managedProjectId;
    $("#threads-scope").value="project";$("#threads-archived").checked=false;$("#threads-search").value="";
    activateTab("overview");navigation.history(true);refreshThreads();
  });
  $("#project-new-chat").addEventListener("click",()=>newChat(state.managedProjectId));
  $("#project-create-form").addEventListener("submit",async e=>{
    e.preventDefault();const token=state.token;
    const button=e.target.querySelector("button");button.disabled=true;
    try{
      const project=await api("/projects",{method:"POST",json:{name:new FormData(e.target).get("name"),instructions:"",memory_policy:"inherit"}});
      if(token!==state.token)return;
      state.managedProjectId=project.id;e.target.reset();await refreshProjectsRail();projectStatus("Projet créé.");
    }catch(ex){projectStatus(ex.message);}finally{button.disabled=false;}
  });
  $("#btn-save-project").addEventListener("click",async()=>{
    const project=state.managedProjectId;
    if(!project)return;
    try{
      await api("/projects/"+project,{method:"PATCH",json:{instructions:$("#project-instructions").value,memory_policy:$("#project-memory-policy").value,source_url:$("#project-source-url").value}});
      await refreshProjectsRail();projectStatus("Projet enregistré.");
    }catch(ex){projectStatus(ex.message);}
  });

  async function refreshLocalFolders() {
    const status = $("#local-folder-status");
    const ul = $("#local-folder-list");
    try {
      const data = await api("/connectors/local-folder/status");
      if (status) {
        const roots = (data.local_folder?.allowed_roots || []).join(", ");
        const detail = data.local_folder?.detail || "";
        status.textContent =
          `Serveur · racines : ${roots || "(aucune)"} · RO · navigateur = import poste. ${detail}`.trim();
      }
      const listed = await api("/connectors/local-folder");
      if (ul) {
        ul.innerHTML = "";
        for (const b of listed.folders || []) {
          const li = document.createElement("li");
          li.innerHTML = `<div><strong>${escapeHtml(b.root)}</strong>
            <span class="hint">${escapeHtml(b.status)} · ${b.read_only ? "lecture seule" : "écriture"}</span></div>
            <div class="row">
              <button type="button" class="ghost" data-sync="${escapeHtml(b.id)}">Synchroniser</button>
              <button type="button" class="ghost" data-revoke="${escapeHtml(b.id)}">Révoquer</button>
            </div>`;
          li.querySelector("[data-sync]")?.addEventListener("click", async () => {
            await api(`/connectors/local-folder/${b.id}/sync`, { method: "POST", json: {} });
            await refreshProjectSources();
            alert("Dossier synchronisé dans le corpus");
          });
          li.querySelector("[data-revoke]")?.addEventListener("click", async () => {
            await api(`/connectors/local-folder/${b.id}/revoke`, { method: "POST" });
            await refreshLocalFolders();
          });
          ul.appendChild(li);
        }
        if (!(listed.folders || []).length) {
          ul.innerHTML = `<li class="hint">Aucun dossier connecté</li>`;
        }
      }
    } catch (ex) {
      if (status) status.textContent = String(ex.message || ex);
    }
  }

  async function refreshRemoteStatus() {
    const el = $("#remote-connectors-status");
    if (!el) return;
    try {
      const data = await api("/connectors/remote/status");
      const modes = (data.adapters || [])
        .map((a) => `${a.provider}:${a.mode || "?"}/${a.live_qualification || "?"}`)
        .join(" · ");
      el.textContent = `${data.detail || ""} ${modes}`.trim();
    } catch (ex) {
      el.textContent = String(ex.message || ex);
    }
  }

  $("#btn-remote-fetch")?.addEventListener("click", async () => {
    if (!state.projectId) {
      alert("Sélectionnez un projet avant le fetch distant");
      return;
    }
    try {
      const data = await api("/connectors/remote/fetch", {
        method: "POST",
        json: { project_id: state.projectId, limit: 10 },
      });
      await refreshRemoteStatus();
      await refreshProjectSources();
      const n = (data.documents || []).length;
      const mode = data.mode || (data.ok ? "ok" : "indisponible");
      alert(`Fetch distant (${mode}) : ${n} doc(s), ingested=${data.ingested ?? 0}`);
    } catch (ex) {
      alert(String(ex.message || ex));
    }
  });

  $("#local-folder-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    let root = String(fd.get("root") || "").trim();
    if (!root.startsWith("/") && !root.startsWith(".dm-data")) {
      root = `.dm-data/local-folders/${root.replace(/^\/+/, "")}`;
    }
    await api("/connectors/local-folder", {
      method: "POST",
      json: {
        root,
        read_only: !!fd.get("read_only"),
        project_id: state.projectId,
      },
    });
    e.target.reset();
    await refreshLocalFolders();
    await refreshProjectSources();
  });

  $("#btn-remote-refresh")?.addEventListener("click", () => refreshRemoteStatus());

  let memoryPage=0, memorySeq=0;
  function memoryOptions(el, choices, first) {
    const old=el.value;
    el.replaceChildren(new Option(first,""),...choices.map(x=>new Option(x.label,x.id)));
    if ([...el.options].some(o=>o.value===old)) el.value=old;
  }
  async function refreshMemories(reset=true) {
    const ul=$("#memory-list"); if(!ul)return;
    if(reset)memoryPage=0;
    const seq=++memorySeq,token=state.token;
    ul.textContent="Chargement…";
    try {
      const [projects,active,archived]=await Promise.all([api("/projects"),api("/conversations"),api("/conversations?archived=1")]);
      if(seq!==memorySeq||token!==state.token)return;
      const ps=projects.projects||[], threads=[...(active.conversations||[]),...(archived.conversations||[])];
      const project=$("#memory-project"), thread=$("#memory-thread");
      memoryOptions(project,ps.map(p=>({id:p.id,label:p.name})),"Mémoire globale / hors projet");
      memoryOptions(thread,threads.filter(t=>(t.project_id||"")===project.value).map(t=>({id:t.id,label:(t.title||t.id.slice(0,8))+(t.archived?" (archivé)":"")})),"Toutes");
      const params=new URLSearchParams({manage:"1",q:$("#memory-query").value,limit:"50",offset:String(memoryPage*50)});
      for(const [key,value] of [["project_id",project.value],["conversation_id",thread.value],["scope",$("#memory-scope").value],["status",$("#memory-status").value]])if(value)params.set(key,value);
      const data=await api("/memories?"+params.toString());
      if(seq!==memorySeq||token!==state.token)return;
      ul.replaceChildren();
      for(const m of data.memories||[]){
        const li=document.createElement("li");
        li.innerHTML=`<strong>${escapeHtml(m.subject_key||"")}</strong>
          <div style="white-space:pre-wrap;overflow-wrap:anywhere">${escapeHtml(m.content||"")}</div>
          <span class="hint">${escapeHtml(m.status||"")} · ${escapeHtml(m.scope||"")} · ${escapeHtml(m.origin||m.preference_origin||"")} · v${m.version}</span>
          <details><summary>Origine et historique</summary><pre style="white-space:pre-wrap;overflow-wrap:anywhere">${escapeHtml(JSON.stringify({passage:m.passage,created_at:m.created_at,parent_id:m.parent_id,provenance:m.provenance},null,2))}</pre></details>`;
        const controls=document.createElement("div"); controls.className="row";li.appendChild(controls);
        function button(label,fn){
          const btn=document.createElement("button");btn.type="button";btn.className="ghost";btn.textContent=label;
          btn.addEventListener("click",async()=>{btn.disabled=true;try{await fn();await refreshMemories();}catch(ex){const msg=document.createElement("p");msg.className="error";msg.textContent=ex.message;li.appendChild(msg);btn.disabled=false;}});
          controls.appendChild(btn);return btn;
        }
        const lifecycle=(action,extra={})=>api(`/memories/${m.id}/lifecycle`,{method:"POST",json:{action,version:m.version,...extra}});
        if(m.status==="active")button("Archiver",()=>lifecycle("archive"));
        if(m.status==="archived")button("Restaurer",()=>lifecycle("restore"));
        if(["active","archived"].includes(m.status)){
          const dest=document.createElement("select");dest.setAttribute("aria-label","Destination du souvenir");
          dest.append(new Option("Mémoire globale","profile"),...ps.map(p=>new Option("Projet : "+p.name,"project:"+p.id)),...(active.conversations||[]).filter(t=>!t.temporary).map(t=>new Option("Conversation : "+(t.title||t.id.slice(0,8)),"thread:"+t.id)));
          controls.appendChild(dest);
          button("Déplacer",()=>{const [scope,id]=dest.value.split(":");const t=threads.find(x=>x.id===id);return lifecycle("move",{scope,project_id:scope==="project"?id:scope==="thread"?t?.project_id:null,conversation_id:scope==="thread"?id:null});});
        }
        button("Oublier",async()=>{if(window.confirm("Oublier ce souvenir ? Cette action ne permet pas de le restaurer."))await api(`/memories/${m.id}/forget`,{method:"POST"});});
        ul.appendChild(li);
      }
      if(!(data.memories||[]).length)ul.innerHTML='<li class="hint">Aucun souvenir pour ces filtres.</li>';
      $("#memory-more").hidden=(data.memories||[]).length<50;
    } catch(ex){if(seq===memorySeq&&token===state.token)ul.innerHTML=`<li class="error">${escapeHtml(String(ex.message||ex))}</li>`;}
  }
  $("#btn-memory-refresh")?.addEventListener("click",()=>refreshMemories());
  for(const id of ["memory-query","memory-project","memory-scope","memory-thread","memory-status"])$("#"+id)?.addEventListener("change",()=>refreshMemories());
  $("#memory-more")?.addEventListener("click",()=>{memoryPage++;refreshMemories(false);});
  $("#memory-correct-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api("/memories/correct", {
      method: "POST",
      json: {
        subject_key: fd.get("subject_key"),
        content: fd.get("content"),
      },
    });
    e.target.reset();
    await refreshMemories();
  });

  $("#upload-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = e.target.querySelector('input[type="file"]');
    const fd = new FormData();
    for (const file of input?.files || []) fd.append("file", file);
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
    await refreshProjectSources();
  });

  function escapeHtml(s) {
    return s.replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[c]);
  }

  // Boot
  (async () => {
    if (!state.token) {showLogin();return;}
    try {
      const me = await api("/auth/me");
      bindProfile(me.profile,{reload:true});
      showApp();
      await loadWorkspace();
    } catch(ex) {
      // Only an explicit authentication refusal invalidates a saved session.
      if(ex.status===401||ex.status===403){
        state.token="";localStorage.removeItem("dm_token");
      }
      showLogin();
      $("#login-error").textContent=ex.status===401||ex.status===403
        ?"Session expirée : reconnectez-vous."
        :"Session non vérifiée : rechargez la page pour réessayer.";
      $("#login-error").hidden=false;
    }
  })();
})();
