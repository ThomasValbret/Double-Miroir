/* Mission supervisor. All displayed state comes from the authenticated mission API. */
(() => {
  "use strict";
  let host, opened = false, epoch = 0, selected = null, current = null, timer = null;
  let busy = false, reading = false, inspectorSeq = 0, inspectorDownload = null, readSeq = 0;
  const $ = id => document.getElementById(id);
  const el = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = String(text);
    if (cls) n.className = cls;
    return n;
  };
  const button = (label, fn, cls = "ghost") => {
    const b = el("button", label, cls);
    b.type = "button";
    b.addEventListener("click", fn);
    return b;
  };
  const field = (label, input) => {
    const l = el("label", label); l.append(input); return l;
  };
  const input = (type, value = "", placeholder = "") => {
    const n = el("input"); n.type = type; n.value = value; n.placeholder = placeholder; return n;
  };
  const textarea = (value = "", rows = 2) => {
    const n = el("textarea"); n.value = value; n.rows = rows; return n;
  };
  const select = options => {
    const n = el("select");
    for (const [value, label] of options) {
      const o = el("option", label); o.value = value; n.append(o);
    }
    return n;
  };
  const check = (label, checked = false) => {
    const n = input("checkbox"); n.checked = checked;
    const l = field(label, n); l.className = "row"; return [l, n];
  };
  const money = n => Number(n || 0).toFixed(4) + " $";
  const labels = {ready:"Prêt", planning:"Plan à approuver", dispatching:"Admission incertaine/en cours",
    running:"En cours", review:"À réceptionner", blocked:"Bloqué", cancelling:"Annulation en cours",
    cancelled:"Annulé", complete:"Terminé", accepted:"Accepté", waiting:"Dépendances en attente"};
  const terminal = m => ["complete", "cancelled"].includes(m.status);
  const base = id => "/missions/" + encodeURIComponent(id);
  const error = msg => { $("mission-error").textContent = msg || ""; $("mission-error").hidden = !msg; };
  const status = msg => { $("mission-status").textContent = msg; };
  const valid = e => opened && epoch === e && !!host.state.token;
  const still = (e, id) => valid(e) && selected === id;
  const nodeStatus = (m, i) => {
    if ((m.acquired || []).some(a => a.objective_index === i)) return "accepted";
    if (m.spec.dag_parallelism) {
      const s = m.dag_slots[i];
      if (!s) return "blocked";
      if (s.status === "ready" && !m.spec.objectives[i].depends_on.every(d =>
        (m.acquired || []).some(a => a.objective_index === d))) return "waiting";
      return s.status;
    }
    return i === m.cursor ? m.status : terminal(m) ? "cancelled" : "waiting";
  };
  function depths(objectives) {
    const levels = [];
    for (let i=0; i<objectives.length; i++) {
      const deps = objectives[i].depends_on || [];
      levels.push(deps.length ? 1 + Math.max(...deps.map(d => levels[d] || 0)) : 0);
    }
    return levels;
  }
  function parseDeps(raw, index) {
    if (!raw.trim()) return [];
    const nums = raw.split(",").map(x => Number(x.trim()) - 1);
    if (nums.some(n => !Number.isInteger(n) || n < 0 || n >= index) || new Set(nums).size !== nums.length)
      throw Error("Les dépendances doivent être des numéros distincts d'objectifs précédents.");
    return nums;
  }
  function transport(sel) {
    const opt = sel.selectedOptions[0];
    if (!opt || !opt.value) return null;
    return {provider: opt.dataset.provider, model: opt.dataset.model || "", connection_id: opt.dataset.connectionId || null};
  }
  function populateModels() {
    const src = document.getElementById("chat-provider");
    const chosen = host.composerSelection();
    const main = $("mission-model"), worker = $("mission-worker-model");
    main.replaceChildren(); worker.replaceChildren();
    const empty = el("option", "Même modèle que le superviseur"); empty.value = ""; worker.append(empty);
    for (const o of src.options) {
      const a = o.cloneNode(true), b = o.cloneNode(true);
      main.append(a); worker.append(b);
      if (o.dataset.provider === chosen.provider && o.dataset.model === chosen.model &&
          (o.dataset.connectionId || null) === chosen.connection_id) main.value = o.value;
    }
  }
  function outputRow(box, mode, initial = {}) {
    const row = el("div", undefined, "mission-objective");
    const path = input("text", initial.path || "", mode === "code" ? "out/main.py" : "out/rapport.md");
    const format = select(mode === "code" ? [["python","Python"],["text","Texte"],["markdown","Markdown"],["json","JSON"]]
      : [["markdown","Markdown"],["text","Texte"],["json","JSON"]]);
    if (initial.format) format.value = initial.format;
    const contains = textarea((initial.contains || []).join("\n"));
    row.append(field("Chemin de sortie", path), field("Format", format), field("Fragments exigés (un par ligne)", contains),
      button("Retirer ce fichier", () => { if (box.children.length > 1) row.remove(); }));
    row.read = () => ({path:path.value.trim(),format:format.value,contains:contains.value.split("\n").filter(x=>x.trim())});
    box.append(row);
  }
  function caseRow(box, initial = {}) {
    const row = el("div", undefined, "mission-objective");
    const entry = input("text", initial.entry || "", "out/main.py");
    const argv = textarea(JSON.stringify(initial.argv || []), 2);
    const stdout = textarea(initial.stdout_exact || "", 2);
    row.append(field("Programme à tester",entry),field("Arguments (tableau JSON de chaînes)",argv),
      field("Sortie exacte (retours à la ligne compris)",stdout),button("Retirer ce test",()=>{if(box.children.length>1)row.remove();}));
    row.read = () => ({entry:entry.value.trim(),argv:JSON.parse(argv.value),stdout_exact:stdout.value});
    box.append(row);
  }
  function objectiveRow(initial = {}) {
    const row = el("div", undefined, "mission-objective");
    const title = el("strong");
    const task = textarea(initial.task || "",3), criterion = textarea(initial.criterion || "");
    const deps = input("text", (initial.depends_on || []).map(x=>x+1).join(", "), "1, 2");
    const mode = select([["text","Texte isolé"],["public_research","Recherche publique"],["document","Production documentaire"],["code","Production Python"],["","Agent du chat (séquentiel)"]]);
    mode.value = initial.worker_mode === null ? "" : initial.worker_mode || "text";
    const specialty = select([["","Aucun"],["analysis","Analyse"],["research_synthesis","Synthèse"],["code_review","Critique de code"],["writing","Rédaction"]]);
    specialty.value = initial.specialty || "";
    const exact = textarea(initial.exact_output || "");
    const [textLabel,textOnly] = check("Critère purement textuel (pas de vérification factuelle)", !!initial.text_only);
    const textBox = el("div",undefined,"stack"); textBox.append(textLabel,field("Sortie textuelle exacte (facultative)",exact));
    const production = el("div",undefined,"mission-objective");
    const outputs = el("div"), cases = el("div"), caseBox = el("div");
    const [autoLabel,autoAccept] = check("Accepter automatiquement si le contrat passe", !!initial.production?.auto_accept);
    production.append(el("strong","Contrat de livraison"),outputs,button("Ajouter un fichier",()=>{if(outputs.children.length<8)outputRow(outputs,mode.value);}));
    caseBox.append(el("strong","Cas CLI indépendants"),cases,button("Ajouter un cas",()=>{if(cases.children.length<4)caseRow(cases);}));
    production.append(caseBox,autoLabel);
    let lastMode = null;
    const sync = () => {
      const p = ["code","document"].includes(mode.value);
      textBox.hidden = mode.value !== "text";
      production.hidden = !p;
      caseBox.hidden = mode.value !== "code";
      if (p && mode.value !== lastMode) {
        outputs.replaceChildren(); cases.replaceChildren();
        const seed = initial.production && lastMode === null ? initial.production : null;
        for (const o of seed?.outputs || [{}]) outputRow(outputs,mode.value,o);
        if(mode.value==="code")for(const c of seed?.cases || [{}])caseRow(cases,c);
      }
      lastMode = mode.value;
    };
    mode.addEventListener("change",sync);
    const rm = button("Retirer",()=>{if($("mission-objectives").children.length>1){row.remove();renumber();}});
    row.append(title,field("Tâche",task),field("Critère de réception",criterion),field("Type d'agent",mode),
      field("Dépendances",deps),field("Conseil spécialisé (budget cognitif)",specialty),textBox,production,rm);
    row.read = index => {
      if(!task.value.trim() || !criterion.value.trim())throw Error("Chaque objectif exige une tâche et un critère.");
      const obj={task:task.value.trim(),criterion:criterion.value.trim(),depends_on:parseDeps(deps.value,index),worker_mode:mode.value||null,specialty:specialty.value||null};
      if(mode.value==="text"){obj.text_only=textOnly.checked; if(exact.value)obj.exact_output=exact.value;}
      if(["code","document"].includes(mode.value))obj.production={outputs:[...outputs.children].map(x=>x.read()),cases:mode.value==="code"?[...cases.children].map(x=>x.read()):[],auto_accept:autoAccept.checked};
      return obj;
    };
    row.renumber = i => {title.textContent = "Objectif " + (i+1);};
    $("mission-objectives").append(row); sync(); renumber();
  }
  function renumber() { [...$("mission-objectives").children].forEach((r,i)=>r.renumber(i)); }
  function syncForm() {
    const proposal = $("mission-mode").value === "proposal";
    $("mission-slots-wrap").hidden = !proposal;
    $("mission-objectives-wrap").hidden = proposal;
    $("mission-parallel").disabled = proposal;
    if(proposal)$("mission-parallel").value="0";
  }
  function newMission(draft="") {
    if(!opened || busy)return;
    $("mission-create").reset();
    populateModels();
    $("mission-goal").value=draft;
    $("mission-objectives").replaceChildren(); objectiveRow({task:draft});
    $("mission-create").hidden=false; syncForm();
    $("mission-goal").focus();
  }
  function buildSpec() {
    const proposal=$("mission-mode").value==="proposal";
    const model=transport($("mission-model"));
    if(!host.state.conversationId || !model)throw Error("Un fil actif et un modèle configuré sont nécessaires.");
    const spec={...model,conversation_id:host.state.conversationId,goal:$("mission-goal").value.trim(),
      effort:host.composerSelection().effort,max_cost_usd:Number($("mission-budget").value),
      cognition_budget_usd:Number($("mission-cognition").value),repair_budget_usd:Number($("mission-repair-budget").value),
      max_repairs:Number($("mission-repairs").value),max_aux_calls:Number($("mission-aux").value),
      steps_per_run:Number($("mission-steps").value),seconds_per_run:Number($("mission-seconds").value),
      dag_parallelism:Number($("mission-parallel").value),auto_review_text:$("mission-auto-review").checked,
      auto_schedule:false,source_ids:[],
      objectives:proposal?[]:[...$("mission-objectives").children].map((r,i)=>r.read(i)),
      planning_slots:proposal?Number($("mission-slots").value):0};
    const worker=transport($("mission-worker-model")); if(worker)spec.worker_transport=worker;
    const weights=$("mission-weights").value.trim(); if(weights)spec.dag_cost_weights=weights.split(",").map(Number);
    if(!spec.goal || !Number.isFinite(spec.max_cost_usd) || spec.max_cost_usd<=0)throw Error("Mandat et budget explicites nécessaires.");
    return spec;
  }
  function clearInspector() {
    inspectorSeq++; inspectorDownload=null; $("mission-inspector").hidden=true;
    $("mission-inspector-content").textContent=""; $("mission-download").hidden=true;
  }
  function setInspector(title, content) {
    $("mission-inspector-title").textContent=title;
    $("mission-inspector-content").textContent=content;
    $("mission-inspector").hidden=false;
    $("mission-inspector").scrollIntoView({block:"nearest"});
  }
  async function inspectRun(rid) {
    const e=epoch,id=selected,seq=++inspectorSeq;
    inspectorDownload=null; $("mission-download").hidden=true;
    try {
      const run=await host.api(base(id)+"/runs/"+encodeURIComponent(rid));
      if(!still(e,id)||seq!==inspectorSeq)return;
      const lines=[run.provider+" / "+run.model, "État : "+run.state,
        "Budget engagé : "+money(run.budget.cost_usd_used)+" / "+money(run.budget.max_cost_usd),
        "Étapes : "+run.budget.steps_used+" / "+run.budget.max_steps,
        "", "Journal (derniers "+run.events.length+" / "+run.event_count+")",
        ...run.events.map(x=>[x.seq,x.type,x.state,x.tool,x.refused?"refusé":x.ok===undefined?"":x.ok?"ok":"échec"].filter(Boolean).join(" · ")),
        "",run.candidate?"Candidat :\n"+run.candidate.excerpt+(run.candidate.truncated?"\n[extrait tronqué]":""):"Aucun candidat complet."];
      setInspector("Run "+rid.slice(0,8),lines.join("\n"));
    } catch(ex){if(still(e,id)&&seq===inspectorSeq)error(ex.message);}
  }
  async function inspectFile(f) {
    const e=epoch,id=selected,seq=++inspectorSeq;
    inspectorDownload=null; $("mission-download").hidden=true;
    try {
      const manifest=await host.api(base(id)+"/results");
      if(!still(e,id)||seq!==inspectorSeq)return;
      const accepted=manifest.accepted.some(a=>(a.files||[]).some(x=>x.artifact_id===f.artifact_id&&x.version===f.version&&x.sha256===f.sha256));
      // Passing but not yet accepted files are visible as candidates only.
      const content=await host.api("/artifacts/"+encodeURIComponent(f.artifact_id)+"/content?version="+encodeURIComponent(f.version));
      if(!still(e,id)||seq!==inspectorSeq)return;
      if(content.version!==f.version||content.content_hash!==f.sha256)throw Error("Version ou empreinte modifiée.");
      if(window.crypto?.subtle){
        const bytes=new TextEncoder().encode(content.content);
        const digest=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",bytes)),x=>x.toString(16).padStart(2,"0")).join("");
        if(!still(e,id)||seq!==inspectorSeq)return;
        if(digest!==f.sha256)throw Error("Les octets ne correspondent pas au témoin.");
      } else throw Error("Vérification SHA-256 navigateur indisponible (HTTPS ou localhost requis).");
      inspectorDownload={content:content.content,name:f.path.split("/").pop()};
      $("mission-download").hidden=false;
      setInspector((accepted?"Artefact accepté : ":"Candidat vérifié, non reçu : ")+f.path+" · v"+f.version,content.content);
    } catch(ex){if(still(e,id)&&seq===inspectorSeq)error(ex.message);}
  }
  function actionButton(label,action,body,confirmText) {
    const b=button(label,()=>act(action,body,confirmText));
    b.dataset.missionAction=action; b.disabled=busy; return b;
  }
  async function act(action,body={},confirmText="") {
    if(busy||!current||!opened)return;
    if(confirmText&&!window.confirm(confirmText))return;
    const e=epoch,id=selected,revision=current.revision,token=host.state.token;
    busy=true; readSeq++; reading=false; error(""); status("Commande : "+action+"…");
    $("mission-detail").querySelectorAll("[data-mission-action]").forEach(b=>b.disabled=true);
    try {
      const result=await host.api(base(id)+"/"+action,{method:"POST",json:{revision,...body}});
      if(still(e,id)){current=result;renderDetail(result);status("État serveur actualisé.");}
    } catch(ex){if(still(e,id))error(ex.message+" — actualisez avant de réessayer. Aucune commande n'est répétée automatiquement.");}
    finally {if(host.state.token===token){busy=false;if(opened){if(still(e,id))renderDetail(current);await refresh(true);}}}
  }
  function metric(label,value) {const n=el("div",undefined,"mission-metric");n.append(el("span",label,"hint"),el("strong",value));return n;}
  function proofPanel(proof) {
    const box=el("details");box.append(el("summary","Contrat de production : "+proof.status));
    box.append(el("p","Run "+proof.run_id.slice(0,8)+(proof.backend?" · "+proof.backend:""),"hint"));
    for(const reason of proof.reasons||[])box.append(el("p",reason,"error"));
    for(const c of proof.cases||[])box.append(el("p",(c.passed?"PASS":"FAIL")+" · "+c.entry+" "+JSON.stringify(c.argv)+" · exit "+c.exit_code));
    for(const f of proof.files||[]){
      const line=el("div",undefined,"row");
      line.append(el("span",f.path+" · "+f.byte_size+" octets · "+f.sha256.slice(0,12)));
      if(f.artifact_id)line.append(button("Voir v"+f.version,()=>inspectFile(f)));
      box.append(line);
    }
    return box;
  }
  function renderDetail(m) {
    if(!m)return;
    const box=$("mission-detail");box.replaceChildren();
    const summary=el("section",undefined,"mission-summary");
    summary.append(el("h2",m.spec.goal),el("p",(labels[m.status]||m.status)+" · révision "+m.revision+" · "+m.bound_provider+" / "+m.bound_model,"hint"));
    if(m.detail)summary.append(el("p",m.detail,"hint"));
    summary.append(button("Ouvrir le fil de cette mission",()=>host.openMissionChat(m.spec.conversation_id,m.project_id).catch(ex=>error(ex.message))));
    const metrics=el("div",undefined,"mission-metrics");
    metrics.append(metric("Acceptés",(m.acquired||[]).length+"/"+m.spec.objectives.length),
      metric("Plafond",money(m.spec.max_cost_usd)),metric("Réservé",money(m.reserved_cost_usd)),metric("Coût soldé (estimé)",money(m.settled_cost_usd)));
    summary.append(metrics);
    const progress=el("progress");progress.max=m.spec.max_cost_usd;progress.value=m.reserved_cost_usd;progress.setAttribute("aria-label","Budget réservé");summary.append(progress);
    const controls=el("div",undefined,"row");
    if(!terminal(m)){
      if(m.status!=="blocked"){
        controls.append(actionButton("Avancer / réconcilier","advance",{},"Autoriser l’avancement dans le budget de la mission ?"));
        const count=select([["1","1 run"],["2","2 runs"],["4","4 runs"],["8","8 runs"],["16","16 runs"]]);
        controls.append(count,button("Exécuter",()=>act("drive",{max_runs:Number(count.value)},"Exécuter cette vague dans le budget autorisé ?")));
        controls.lastChild.dataset.missionAction="drive";controls.lastChild.disabled=busy;
      }
      if(m.spec.dag_parallelism&&!m.dag_cancel_requested)
        controls.append(actionButton(m.schedule_enabled?"Mettre en pause":"Autoriser l’ordonnanceur","schedule",{enabled:!m.schedule_enabled},m.schedule_enabled?"":"Autoriser le processus mission-worker à avancer cette mission ?"));
      controls.append(actionButton("Annuler","cancel",{},"Annuler la mission et demander l’arrêt des runs engagés ?"));
    }
    summary.append(controls);
    if(m.spec.dag_parallelism)summary.append(el("p",m.schedule_enabled?"Ordonnancement autorisé (processus mission-worker requis).":"Ordonnancement désactivé ; les runs déjà engagés ne sont pas annulés.","hint"));
    box.append(summary);
    if(!m.spec.dag_parallelism && ["ready","planning"].includes(m.status) && !m.repairs.some(r=>r.objective_index===m.cursor)){
      const revisionBox=el("details");revisionBox.append(el("summary","Modifier le plan restant (avancé)"));
      const remaining=m.status==="planning"?(m.proposed_plan?.objectives||[]):m.spec.objectives.slice(m.cursor);
      const edit=textarea(JSON.stringify(remaining,null,2),8);edit.setAttribute("aria-label","Objectifs restants JSON");
      revisionBox.append(el("p","Le nombre d’objectifs et les acquis restent protégés par le serveur.","hint"),edit,button("Enregistrer le plan restant",()=>{try{const objectives=JSON.parse(edit.value);if(!Array.isArray(objectives))throw Error("Liste requise");act("revise",{objectives},"Modifier le plan approuvé ou remplacer la proposition ?");}catch(ex){error(ex.message);}}));
      box.append(revisionBox);
    }
    if(m.proposed_plan){
      const plan=el("section",undefined,"card");
      plan.append(el("h3","Proposition de plan (non autorisée)"),el("p",m.proposed_plan.rationale));
      const ol=el("ol");for(const o of m.proposed_plan.objectives)ol.append(el("li",o.task+" · "+o.criterion+" · dépendances : "+(o.depends_on||[]).map(d=>"#"+(d+1)).join(", ")+" · "+(o.specialty||"sans spécialiste")));plan.append(ol);
      plan.append(actionButton("Approuver le plan","approve-plan",{},"Approuver ces objectifs ? Cette action ne lance pas les runs."));
      box.append(plan);
    }else if(m.status==="planning"){
      box.append(actionButton("Demander une proposition","propose",{},"Utiliser le budget cognitif pour proposer un plan ?"));
    }
    const graph=el("div",undefined,"mission-graph"); graph.setAttribute("aria-label","Graphe des objectifs");
    const levels=depths(m.spec.objectives), columns=new Map();
    m.spec.objectives.forEach((o,i)=>{
      const depth=m.spec.dag_parallelism?levels[i]:i;
      if(!columns.has(depth)){const col=el("div",undefined,"mission-level");col.append(el("h3","Niveau "+(depth+1)));columns.set(depth,col);graph.append(col);}
      const st=nodeStatus(m,i), slot=m.spec.dag_parallelism?m.dag_slots[i]:null, acquired=m.acquired.find(a=>a.objective_index===i);
      const n=el("article",undefined,"mission-node");n.dataset.status=st;n.dataset.objective=String(i);
      n.append(el("strong","#"+(i+1)+" · "+(labels[st]||st)),el("h4",o.task),el("p",o.criterion,"hint"),
        el("p",(o.worker_mode||"chat")+" · "+(o.depends_on.length?"← "+o.depends_on.map(x=>"#"+(x+1)).join(", "):"Sans dépendance"),"hint"));
      const weights=m.spec.dag_cost_weights||[], share=weights.length?weights[i]/weights.reduce((a,b)=>a+b,0):1/m.spec.objectives.length;
      if(o.depends_on.length){const links=el("div",undefined,"row");for(const dep of o.depends_on)links.append(button("Voir #"+(dep+1),()=>{const target=graph.querySelector("[data-objective=\""+dep+"\"]");if(target){graph.querySelectorAll(".selected").forEach(x=>x.classList.remove("selected"));target.classList.add("selected");target.scrollIntoView({block:"nearest",inline:"nearest"});}}));n.append(links);}
      n.append(el("p","Allocation initiale : "+money((m.spec.max_cost_usd-m.spec.cognition_budget_usd-m.spec.repair_budget_usd)*share),"hint"));
      if(slot?.detail)n.append(el("p",slot.detail,"hint"));
      if(acquired)n.append(el("p","Réception : "+acquired.accepted_by,"hint"));
      const run=acquired?.run_id||slot?.active_run_id||(i===m.cursor?m.active_run_id:null);
      if(run){const live=el("p","État du run à actualiser…","hint");live.dataset.runStatus=run;n.append(live,button("Inspecter le run",()=>inspectRun(run)));}
      const proofs=(m.production_receipts||[]).filter(p=>p.objective_index===i);
      for(const proof of proofs)n.append(proofPanel(proof));
      if(st==="review"){
        const body=m.spec.dag_parallelism?{objective_index:i}:{};
        if(!o.production)n.append(actionButton("Revue cognitive","review",body,"Utiliser le budget cognitif restant pour cette revue ?"));
        const note=textarea("",2);note.placeholder="Justification de réception ou de rejet";n.append(note);
        if(!o.production||proofs.some(p=>p.run_id===run&&p.status==="pass")){
          const b=button("Accepter",()=>{if(!note.value.trim()){error("Justification obligatoire.");return;}act("accept",{...body,note:note.value.trim()});});
          b.dataset.missionAction="accept";b.disabled=busy;n.append(b);
        }
        const reject=button("Rejeter",()=>{if(!note.value.trim()){error("Justification obligatoire.");return;}act("reject",{...body,note:note.value.trim()},"Bloquer cet objectif sans relance automatique ?");});
        reject.dataset.missionAction="reject";reject.disabled=busy;n.append(reject);
      }
      for(const a of (m.auxiliary||[]).filter(a=>a.cursor===i)){
        const d=el("details");d.append(el("summary",a.role+" · "+a.status+" · "+money(a.cost_usd)));
        d.append(el("pre",JSON.stringify(a.result,null,2),"code-view"));n.append(d);
      }
      for(const repair of (m.repairs||[]).filter(a=>a.objective_index===i)){
        n.append(el("p","Rejet : "+repair.reason,"hint"),button("Inspecter le candidat rejeté",()=>inspectRun(repair.run_id)));
      }
      columns.get(depth).append(n);
    });
    box.append(graph);
    const history=el("details");history.append(el("summary","Historique des runs ("+m.run_ids.length+")"));
    for(const rid of m.run_ids)history.append(button(rid.slice(0,8),()=>inspectRun(rid)));
    box.append(history);
  }
  async function refresh(force=false) {
    if(!opened||reading||busy||!host.state.token)return;
    const e=epoch,seq=++readSeq;reading=true;
    try{
      const data=await host.api("/missions");
      if(!valid(e)||seq!==readSeq||busy)return;
      const conv=host.state.conversationId;
      $("mission-scope").textContent="Fil actif : "+(conv?conv.slice(0,8):"aucun");
      const list=data.filter(m=>$("mission-all").checked||m.spec.conversation_id===conv);
      if(!list.some(m=>m.id===selected)){selected=list[0]?.id||null;current=null;clearInspector();$("mission-detail").replaceChildren();}
      $("mission-list").replaceChildren();
      for(const m of list){
        const li=el("li");const b=button(m.spec.goal+" · "+(labels[m.status]||m.status),()=>{if(busy)return;selected=m.id;current=null;clearInspector();$("mission-detail").replaceChildren();refresh(true);});
        if(m.id===selected)b.classList.add("active");li.append(b);$("mission-list").append(li);
      }
      if(!list.length){status("Aucune mission dans ce périmètre.");return;}
      const id=selected, m=await host.api(base(id));
      if(!still(e,id)||seq!==readSeq||busy)return;
      // Preserve operator input and open details during unchanged polls.
      if(force||!current||m.revision!==current.revision){current=m;renderDetail(m);}
      await updateRunStates(e,id,seq);
      if(still(e,id)&&seq===readSeq&&!busy)status("Lecture seule · actualisé "+new Date().toLocaleTimeString("fr-FR"));
    }catch(ex){if(valid(e)&&seq===readSeq)error(ex.message);}
    finally{if(epoch===e&&seq===readSeq)reading=false;}
  }
  async function updateRunStates(e,id,seq) {
    const rows=[...$("mission-detail").querySelectorAll("[data-run-status]")];
    await Promise.all(rows.map(async row=>{
      const rid=row.dataset.runStatus;
      try{
        const run=await host.api(base(id)+"/runs/"+encodeURIComponent(rid)+"?summary=1");
        if(!still(e,id)||seq!==readSeq||busy||!row.isConnected)return;
        row.textContent=run.state+" · "+run.provider+" / "+run.model+" · "+money(run.budget.cost_usd_used)+" / "+money(run.budget.max_cost_usd)+" · "+run.budget.steps_used+" étapes";
      }catch(ex){if(still(e,id)&&seq===readSeq&&row.isConnected)row.textContent="État du run indisponible : "+ex.message;}
    }));
  }
  async function create(e) {
    e.preventDefault();if(busy||!opened)return;
    let spec;try{spec=buildSpec();}catch(ex){error(ex.message);return;}
    const gen=epoch,token=host.state.token;busy=true;readSeq++;reading=false;error("");
    const submit=$("mission-create").querySelector("button[type=submit]");submit.disabled=true;
    try{
      const m=await host.api("/missions",{method:"POST",json:spec});
      if(!valid(gen))return;
      selected=m.id;current=m;$("mission-create").hidden=true;clearInspector();renderDetail(m);
    }catch(ex){if(valid(gen))error(ex.message);}
    finally{submit.disabled=false;if(host.state.token===token){busy=false;if(opened)await refresh(true);}}
  }
  function close(){opened=false;epoch++;readSeq++;clearInterval(timer);timer=null;reading=false;clearInspector();}
  function reset(){close();busy=false;selected=null;current=null;$("mission-list").replaceChildren();$("mission-detail").replaceChildren();$("mission-create").reset();$("mission-create").hidden=true;$("mission-objectives").replaceChildren();$("mission-all").checked=false;error("");status("");}
  function open(){if(opened)return;opened=true;epoch++;refresh(true);timer=setInterval(()=>refresh(),2500);}
  function init(ctx){
    host=ctx;
    $("mission-chat").addEventListener("click",()=>host.openMissionChat().catch(ex=>error(ex.message)));
    $("mission-refresh").addEventListener("click",()=>{error("");refresh(true);});
    $("mission-new").addEventListener("click",()=>newMission());
    $("mission-all").addEventListener("change",()=>{if(busy)return;selected=null;current=null;clearInspector();$("mission-detail").replaceChildren();refresh(true);});
    $("mission-create").addEventListener("submit",create);
    $("mission-create-close").addEventListener("click",()=>$("mission-create").hidden=true);
    $("mission-mode").addEventListener("change",syncForm);
    $("mission-add-objective").addEventListener("click",()=>{if($("mission-objectives").children.length<16)objectiveRow();});
    $("mission-inspector-close").addEventListener("click",clearInspector);
    $("mission-download").addEventListener("click",()=>{
      if(!inspectorDownload)return;
      const url=URL.createObjectURL(new Blob([inspectorDownload.content],{type:"text/plain;charset=utf-8"}));
      const a=el("a");a.href=url;a.download=inspectorDownload.name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
    });
  }
  window.DMMissions={init,open,close,reset,newMission};
})();
