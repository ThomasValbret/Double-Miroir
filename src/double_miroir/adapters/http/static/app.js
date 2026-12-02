/* Double-Miroir SPA — login-at-start, RSA-OAEP password envelope, chat/settings/providers/library */
(() => {
  const state = {
    token: localStorage.getItem("dm_token") || "",
    pubkey: "",
    profile: null,
    conversationId: null,
    projectId: null,
  };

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
    await loadPrompts();
  }

  async function bootstrapWorkspace() {
    const project = await api("/projects", {
      method: "POST",
      json: { name: "Personal", instructions: "" },
    });
    state.projectId = project.id;
    const conv = await api("/conversations", {
      method: "POST",
      json: { project_id: project.id, title: "Overview" },
    });
    state.conversationId = conv.id;
    $("#chat-log").innerHTML = "";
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
      li.innerHTML = `<strong>${a.filename}</strong> · ${a.format} · ${a.byte_size} B · ${a.parse_status}
        <div><a href="/attachments/${a.id}/download">télécharger</a></div>`;
      ul.appendChild(li);
    }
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
    showLogin();
  });

  $("#chat-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#chat-input");
    const content = input.value.trim();
    if (!content || !state.conversationId) return;
    input.value = "";
    const log = $("#chat-log");
    log.innerHTML += `<div class="msg user">${escapeHtml(content)}</div>`;
    const assistant = document.createElement("div");
    assistant.className = "msg assistant";
    assistant.textContent = "";
    log.appendChild(assistant);
    const posted = await api(`/conversations/${state.conversationId}/messages`, {
      method: "POST",
      json: { content, provider: $("#chat-provider").value || "mock-alpha" },
    });
    const es = new EventSource(posted.stream_url + `?cursor=0`, { withCredentials: true });
    // EventSource cannot set Authorization — rely on cookie set at login.
    es.onmessage = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (data.event_type === "message.token") {
          assistant.textContent += data.payload?.text || "";
          log.scrollTop = log.scrollHeight;
        }
        if (data.event_type === "run.completed" || data.event_type === "run.failed") {
          es.close();
        }
      } catch {}
    };
    es.onerror = () => es.close();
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
