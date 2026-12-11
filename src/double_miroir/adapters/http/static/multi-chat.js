/* Durable multi-chat UI. A GET, reload, or SSE reconnect never dispatches a cycle. */
(() => {
  const $=s=>document.querySelector(s), clone=o=>JSON.parse(JSON.stringify(o));
  const ACTIVE=new Set(["PREPARING","RUNNING","PAUSING","PAUSED","STOPPING"]);
  const colors=["#517fa8","#b37d55","#5a9c7d","#9277b5","#c48b9b"];
  const modes={shared:"Mémoires admises du profil/projet, selon les droits.",provider:"Rappel et extraction cloisonnés par famille de fournisseurs.",biography:"Biographie explicite seulement, si le projet l’autorise.",fresh:"Aucune mémoire durable, transcript courant seulement."};
  const labels={temperature:"Température",top_p:"Top-p",top_k:"Top-k",frequency_penalty:"Pénalité fréquence",presence_penalty:"Pénalité présence",seed:"Seed",reasoning_effort:"Effort natif",reasoning_budget:"Budget réflexion",max_context_tokens:"Contexte maximal",max_prompt_tokens:"Entrée maximale",max_output_tokens:"Sortie maximale"};
  let host,ctx=null,epoch=0,settingsSeq=0,creating=false;
  function element(tag,text,cls){const e=document.createElement(tag);if(text!=null)e.textContent=text;if(cls)e.className=cls;return e;}
  function button(text,action,label){const b=element("button",text,"ghost");b.type="button";if(label)b.setAttribute("aria-label",label);b.onclick=action;return b;}
  function option(value,text){const o=element("option",text);o.value=value;return o;}
  function current(c){return c&&ctx===c&&c.thread===host.state.conversationId&&c.token===host.state.token;}
  function path(c){return "/conversations/"+c.thread+"/multi-chat";}
  function status(c,text){if(current(c))$("#multi-config-status").textContent=text;}
  function report(c,error){if(current(c)){host.setChatError(error.message||String(error));status(c,"Non enregistré / action refusée : "+error.message);}}
  function catalog(){
    const data=host.state.providerCatalog||{},list=[];
    for(const c of data.connections||[])if(c.enabled)for(const m of new Set(c.models||[])){
      if(Array.isArray(data.connection_models)&&!data.connection_models.some(r=>r.connection_id===c.id&&r.model===m&&r.available))continue;
      list.push({provider:c.kind,model:m,connection_id:c.id,label:(c.label||c.kind)+" / "+m});
    }
    if(!list.length)for(const p of data.providers||[])if(p.available&&(!Array.isArray(data.connection_models)||p.provider.startsWith("mock-")))list.push({provider:p.provider,model:p.model,connection_id:null,label:p.provider+" / "+p.model});
    return list;
  }
  function modelKey(p){return JSON.stringify([p.connection_id||null,p.provider,p.model]);}
  function makeParticipant(c,model){
    const used=new Set((c.config?.participants||[]).map(p=>p.color.toLowerCase()));
    const color=colors.find(x=>!used.has(x))||("#"+Math.floor(Math.random()*16777215).toString(16).padStart(6,"0"));
    return {id:crypto.randomUUID(),name:"Participant "+((c.config?.participants||[]).length+1),color,provider:model.provider,model:model.model,connection_id:model.connection_id||null,effort:"auto",max_output_tokens:"auto",max_cost_usd:1,settings:{},native_settings:{}};
  }
  function hidePanel(){
    window.DMNavigation.close("multi-advanced");
    settingsSeq++;
  }
  function setMode(on){
    const layout=document.querySelector(".chat-layout");
    layout.classList.toggle("multi-mode",on);
    for(const id of ["multi-config","multi-cycle","btn-multi-advanced","multi-consent"])$("#"+id).hidden=!on;
    for(const id of ["btn-chat-advanced","btn-mission-from-chat"])$("#"+id).hidden=on;
    if(on){$("#chat-advanced-close").click();$("#btn-cancel-run").hidden=true;}
    else{hidePanel();$("#btn-send-chat").textContent="Envoyer";$("#btn-send-chat").disabled=false;}
  }
  function closeStream(c){if(c?.es){c.es.close();c.es=null;}if(c)c.streamRun=null;}
  function reset(){
    epoch++;settingsSeq++;if(ctx){clearTimeout(ctx.timer);closeStream(ctx);}
    ctx=null;creating=false;setMode(false);$("#multi-participants").replaceChildren();$("#multi-order").replaceChildren();$("#multi-cycle-order").replaceChildren();
    $("#multi-consent-transcript").checked=false;$("#multi-consent-memory").checked=false;$("#multi-consent-sources").checked=false;
    $("#multi-source-list").replaceChildren();$("#multi-source-wrap").hidden=true;
  }
  async function threadChanged(force=false){
    if(!host?.state.token||!host.state.conversationId){reset();return;}
    const thread=host.state.conversationId,token=host.state.token;
    if(ctx&&ctx.thread===thread&&ctx.token===token){if(force&&ctx.config)renderConfig(ctx);return ctx.ready;}
    if(ctx){const old=ctx;closeStream(old);if(old.dirty&&!old.busy)save(old).catch(()=>{});}
    hidePanel();
    const c={thread,token,config:null,revision:0,dirty:false,busy:null,error:null,latest:null,totals:{},selected:null,es:null,streamRun:null,serial:++epoch,ready:null,action:false,starting:false,polling:false,cycleEpoch:0,requestId:null,sources:[],selectedSources:new Set(),sourceSeq:0};
    ctx=c;setMode(false);consentReset();$("#multi-source-list").replaceChildren();$("#multi-source-wrap").hidden=true;
    c.ready=(async()=>{
      try{
        const r=await host.api(path(c));
        if(!current(c))return;
        c.revision=r.revision;c.config=r.config;
        if(c.config){setMode(true);renderConfig(c);status(c,"Enregistré · révision "+c.revision);await Promise.all([poll(c),refreshSources(c)]);}
      }catch(ex){
        // Normal in-memory and non-owner conversations do not have a multi-chat surface.
        if(!current(c))return;
        if(ex.status!==400&&ex.status!==403&&ex.status!==404){c.error=ex;host.setChatError("Type du fil non vérifié : "+ex.message);}
      }
    })();
    return c.ready;
  }
  function consentReset(){ $("#multi-consent-transcript").checked=false;$("#multi-consent-memory").checked=false;$("#multi-consent-sources").checked=false; }
  async function create(){
    if(creating||host.state.sending||host.state.switching||host.state.activeRunId)return;
    creating=true;$("#btn-new-multi-chat").disabled=true;
    const token=host.state.token,project=host.state.projectId;
    try{
      await flush();const list=catalog();if(!list.length)throw Error("Configurez au moins un modèle.");
      const row=await host.api("/conversations",{method:"POST",json:{title:"Chat multi-tour",...(project?{project_id:project}:{})}});
      if(token!==host.state.token)return;
      const initial={participants:[],order:[],memory:"fresh"};
      const temp={config:initial};
      initial.participants.push(makeParticipant(temp,list[0]));initial.participants.push(makeParticipant(temp,list[1]||list[0]));
      initial.order=initial.participants.map(p=>p.id);
      await host.api("/conversations/"+row.id+"/multi-chat",{method:"PATCH",json:{revision:0,config:initial}});
      if(token!==host.state.token)return;
      await host.openMissionChat(row.id,row.project_id||null);
      await threadChanged();await host.refreshThreads();
      if(current(ctx)&&ctx.config)$("#multi-config").scrollIntoView({block:"nearest"});
    }catch(ex){host.setChatError(ex.message);}finally{creating=false;$("#btn-new-multi-chat").disabled=false;}
  }
  function changed(c,rebuild=false){
    if(!current(c))return;
    c.dirty=true;c.error=null;consentReset();clearTimeout(c.timer);
    status(c,"Modifications en attente…");$("#multi-config-reload").hidden=true;
    if(rebuild)renderConfig(c);
    c.timer=setTimeout(()=>save(c).catch(()=>{}),350);
  }
  async function save(c){
    clearTimeout(c.timer);c.timer=null;
    if(c.token!==host.state.token||!c.config)return;
    if(c.busy){await c.busy;if(c.dirty)return save(c);return;}
    if(!c.dirty){if(c.error)throw c.error;return;}
    const config=clone(c.config),revision=c.revision;c.dirty=false;
    c.busy=(async()=>{
      try{
        const row=await host.api(path(c),{method:"PATCH",json:{revision,config}});
        if(c.token!==host.state.token)return;
        c.revision=row.revision;c.error=null;
        if(!c.dirty)status(c,"Enregistré · révision "+row.revision);
      }catch(ex){c.dirty=true;c.error=ex;if(current(c))$("#multi-config-reload").hidden=false;report(c,ex);throw ex;}
    })();
    try{await c.busy;}finally{c.busy=null;}
    if(c.dirty&&!c.error)return save(c);
  }
  async function flush(){if(ctx?.config)await save(ctx);}

  function renderConfig(c){
    if(!current(c)||!c.config)return;
    const {participants,order,memory}=c.config;
    const box=$("#multi-participants");box.replaceChildren();
    const available=catalog();
    for(const p of participants){
      const card=element("div",null,"multi-participant");card.dataset.participantId=p.id;card.style.setProperty("--speaker-color",p.color);
      const top=element("div",null,"row"),color=element("input"),name=element("input");
      color.type="color";color.value=p.color;color.setAttribute("aria-label","Couleur "+p.name);
      color.onchange=()=>{p.color=color.value;changed(c,true);};
      name.value=p.name;name.maxLength=64;name.className="multi-name";name.setAttribute("aria-label","Nom du participant");
      name.oninput=()=>{p.name=name.value;changed(c);};name.onchange=()=>{renderOrder(c);renderSettingsSelect(c);};
      const remove=button("−",()=>{if(participants.length<=2)return;
        c.config.participants=participants.filter(x=>x.id!==p.id);c.config.order=order.filter(x=>x!==p.id);
        if(!c.config.order.length)c.config.order=[c.config.participants[0].id];
        if(c.selected===p.id)c.selected=null;changed(c,true);renderSettings(c);},"Retirer "+p.name);
      remove.disabled=participants.length<=2;top.append(color,name,remove);card.append(top);
      const model=element("select");model.setAttribute("aria-label","Modèle de "+p.name);
      if(!available.some(x=>modelKey(x)===modelKey(p)))model.append(option(modelKey(p),p.provider+" / "+p.model+" (indisponible)"));
      for(const x of available)model.append(option(modelKey(x),x.label));
      model.value=modelKey(p);model.onchange=()=>{const x=available.find(x=>modelKey(x)===model.value);if(!x)return;
        p.provider=x.provider;p.model=x.model;p.connection_id=x.connection_id;p.native_settings={};
        for(const k of ["temperature","max_prompt_tokens","max_context_tokens"])delete p.settings[k];
        p.max_output_tokens="auto";changed(c,true);if(c.selected===p.id)renderSettings(c);};
      const effort=element("select");effort.setAttribute("aria-label","Effort de "+p.name);
      for(const [v,t] of [["auto","Auto"],["rapide","Rapide"],["approfondi","Approfondi"]])effort.append(option(v,t));
      effort.value=p.effort;effort.onchange=()=>{p.effort=effort.value;changed(c);if(c.selected===p.id)renderSettings(c);};
      card.append(model,effort,button("Réglages",()=>{c.selected=p.id;openPanel(c);},"Réglages "+p.name));
      const usage=element("div",null,"multi-usage");usage.dataset.usageId=p.id;card.append(usage);box.append(card);
    }
    for(const [sid,u] of Object.entries(c.totals||{}))if(!participants.some(p=>p.id===sid)){
      const card=element("div",null,"multi-participant");card.style.setProperty("--speaker-color",u.color||"#888888");
      card.append(element("strong",u.name+" (ancien participant)"));
      const usage=element("div",null,"multi-usage");usage.dataset.usageId=sid;card.append(usage);box.append(card);
    }
    $("#multi-add").disabled=participants.length>=5||!available.length;
    $("#multi-memory").value=memory;$("#multi-memory-info").textContent=modes[memory]||"";
    $("#multi-consent-memory-wrap").hidden=memory==="fresh";
    renderOrder(c);renderSettingsSelect(c);renderUsage(c);
  }
  function renderOrder(c){
    const ol=$("#multi-order");ol.replaceChildren();
    c.config.order.forEach((sid,i)=>{
      const li=element("li"),row=element("div",null,"row"),sel=element("select");sel.setAttribute("aria-label","Intervention "+(i+1));
      for(const p of c.config.participants)sel.append(option(p.id,p.name));sel.value=sid;
      sel.onchange=()=>{c.config.order[i]=sel.value;changed(c);};
      const up=button("↑",()=>{[c.config.order[i-1],c.config.order[i]]=[c.config.order[i],c.config.order[i-1]];changed(c,true);},"Monter intervention "+(i+1));
      const down=button("↓",()=>{[c.config.order[i],c.config.order[i+1]]=[c.config.order[i+1],c.config.order[i]];changed(c,true);},"Descendre intervention "+(i+1));
      const del=button("−",()=>{c.config.order.splice(i,1);changed(c,true);},"Retirer intervention "+(i+1));
      up.disabled=i===0;down.disabled=i===c.config.order.length-1;del.disabled=c.config.order.length===1;
      row.append(sel,up,down,del);li.append(row);ol.append(li);
    });$("#multi-add-step").disabled=c.config.order.length>=7;
  }
  function renderSettingsSelect(c){
    const s=$("#multi-settings-participant");s.replaceChildren();
    if(!c.config.participants.some(p=>p.id===c.selected))c.selected=c.config.participants[0].id;
    for(const p of c.config.participants)s.append(option(p.id,p.name));s.value=c.selected;
  }
  function openPanel(c){
    if(!current(c)||!c.config)return;
    window.DMNavigation.show("multi-advanced");
    renderSettingsSelect(c);renderSettings(c);
  }
  async function renderSettings(c){
    if(!current(c)||!c.config||$("#multi-advanced").hidden)return;
    const p=c.config.participants.find(x=>x.id===c.selected);if(!p)return;
    const seq=++settingsSeq,key=modelKey(p),effort=p.effort;
    const sys=$("#multi-system-prompt"),budget=$("#multi-participant-budget"),ceiling=$("#multi-participant-ceiling"),box=$("#multi-native-controls");
    box.replaceChildren();sys.disabled=true;$("#multi-system-reset").disabled=true;$("#multi-native-reset").disabled=true;
    sys.value=p.settings.system_prompt??"";budget.value=p.max_cost_usd;ceiling.value=p.max_output_tokens==="auto"?"":p.max_output_tokens;
    budget.onchange=()=>{if(budget.checkValidity()&&budget.value){p.max_cost_usd=Number(budget.value);changed(c);}};
    ceiling.onchange=()=>{if(ceiling.checkValidity()){p.max_output_tokens=ceiling.value?Number(ceiling.value):"auto";changed(c);}};
    const q=new URLSearchParams({provider:p.provider,model:p.model,effort:p.effort});if(p.connection_id)q.set("connection_id",p.connection_id);
    $("#multi-model-defaults").textContent="Chargement…";
    try{
      const d=await host.api(path(c)+"/model-defaults?"+q);
      if(!current(c)||seq!==settingsSeq||c.selected!==p.id||modelKey(p)!==key||p.effort!==effort)return;
      $("#multi-model-defaults").textContent="Défauts déclarés : contexte "+(d.context_tokens??"inconnu")+" · sortie "+(d.max_output_tokens??"inconnue")+" · température "+(d.temperature??"non applicable");
      sys.value=p.settings.system_prompt??d.system_prompt??"";sys.disabled=false;
      sys.oninput=()=>{p.settings.system_prompt=sys.value;changed(c);};
      $("#multi-system-reset").disabled=false;$("#multi-system-reset").onclick=()=>{p.settings.system_prompt=null;sys.value=d.system_prompt||"";changed(c);};
      for(const [k,spec] of Object.entries(d.native_controls||{})){
        const wrap=element("label",labels[k]||k),input=element(spec.choices?"select":"input");
        input.id="multi-native-"+k;
        if(spec.choices){input.append(option("","Hériter"));for(const value of spec.choices)input.append(option(value,value));}
        else {input.type="number";input.min=spec.min;input.max=spec.max;input.step=spec.integer?"1":"any";input.placeholder=k==="temperature"&&d.temperature!=null?"Défaut "+d.temperature:"Hériter";}
        input.value=p.native_settings[k]??p.settings[k]??"";
        input.onchange=()=>{if(!input.checkValidity())return;p.native_settings[k]=input.value===""?null:spec.choices?input.value:Number(input.value);delete p.settings[k];changed(c);};
        wrap.append(input);box.append(wrap);
      }
      $("#multi-native-reset").disabled=false;$("#multi-native-reset").onclick=()=>{p.native_settings={};for(const k of ["temperature","max_prompt_tokens","max_context_tokens"])delete p.settings[k];changed(c);renderSettings(c);};
    }catch(ex){if(current(c)&&seq===settingsSeq)$("#multi-model-defaults").textContent=ex.message;}
  }
  function decorate(el,p){
    if(!p||!/^#[0-9a-f]{6}$/i.test(p.color||""))return;
    el.classList.add("multi-speaker");el.dataset.participantId=p.id||p.participant_id||"";el.style.setProperty("--speaker-color",p.color);
    if(!el.querySelector(".multi-speaker-name"))el.prepend(element("div",p.name||"Participant","multi-speaker-name"));
  }
  function renderUsage(c){
    if(!current(c))return;
    const fmt=v=>v==null?"—":Number(v).toLocaleString("fr-FR");
    for(const u of document.querySelectorAll("[data-usage-id]")){
      const x=c.totals?.[u.dataset.usageId]||{};
      u.replaceChildren(...["Entrée "+fmt(x.input_tokens),"Sortie "+fmt(x.output_tokens),"Cache lu "+fmt(x.cache_read_tokens),"Cache écrit "+fmt(x.cache_write_tokens),"Appels "+fmt(x.calls)].map(v=>element("span",v)),
        element("strong",x.cost_eur!=null?Number(x.cost_eur).toLocaleString("fr-FR",{minimumFractionDigits:4,maximumFractionDigits:4})+" €":x.cost_usd!=null?Number(x.cost_usd).toFixed(4)+" $ · — €":"— €"));
    }
  }
  function renderCycle(c){
    if(!current(c))return;
    const r=c.latest,active=r&&ACTIVE.has(r.status),paused=r?.status==="PAUSED";
    const statusEl=$("#multi-cycle-status");
    statusEl.dataset.cycleId=c.starting?"":(r?.id||"");
    statusEl.textContent=c.starting?"Lancement du cycle…":r?"Cycle : "+r.status+" · "+r.cursor+"/"+r.steps.length:"Aucun cycle";
    $("#multi-cycle-note").textContent=r?.reason?"Motif : "+r.reason:active?"La reprise est explicite après interruption du serveur.":(c.fxDate?"Coûts estimés · taux EUR du "+c.fxDate: "Coûts estimés ; EUR indisponible sans taux daté.");
    $("#multi-cycle-budget").textContent=r?"Estimé : "+Number(r.cost_usd||0).toFixed(4)+" $ / "+r.max_cost_usd+" $ · mémoire "+r.config.memory+(r.source_snapshot?.length?" · "+r.source_snapshot.length+" document(s)":""):"";
    $("#multi-pause").hidden=r?.status!=="RUNNING";$("#multi-resume").hidden=!active;
    $("#multi-resume").textContent=paused?"Reprendre":"Reprendre l’exécution";
    $("#multi-stop").hidden=!active;
    for(const id of ["multi-pause","multi-resume","multi-stop"])$("#"+id).disabled=c.action;
    $("#multi-consent").hidden=!!active;$("#btn-send-chat").textContent=paused?"Intervenir et reprendre":"Lancer le cycle";
    $("#btn-send-chat").disabled=c.action||(!!active&&!paused);
    const order=$("#multi-cycle-order");order.replaceChildren();
    for(const s of r?.steps||[]){const p=r.config.participants.find(p=>p.id===s.participant_id);const x=element("span",(s.index+1)+". "+(p?.name||s.participant_id)+" · "+s.status,"multi-step");x.dataset.state=s.status;x.style.setProperty("--speaker-color",p?.color||"#888888");order.append(x);}
  }
  function pollCurrent(c,seq){return current(c)&&!c.action&&c.cycleEpoch===seq;}
  async function reloadMessages(c,seq){
    const data=await host.api("/conversations/"+c.thread+"/messages");
    if(!pollCurrent(c,seq))return;
    const messages=data.messages||[];
    const marker=JSON.stringify(messages.map(m=>[m.id,m.run_state,m.content]));
    const committed=new Set(messages.filter(m=>m.run_id).map(m=>String(m.run_id)));
    // A terminal cycle must not retain an optimistic speaker bubble, even
    // when the committed transcript hash has not changed.
    for(const el of document.querySelectorAll('#chat-log [data-multi-live="1"]')){
      if(committed.has(el.dataset.runId)||!ACTIVE.has(c.latest?.status))el.remove();
    }
    if(marker!==c.messageMarker){c.messageMarker=marker;host.renderThread(messages);}
  }
  function stream(c,rid,p){
    if(!current(c)||c.streamRun===rid)return;
    closeStream(c);c.streamRun=rid;
    if(document.querySelector('.msg[data-run-id="'+rid+'"]'))return;
    const el=element("div",null,"msg assistant");el.dataset.runId=rid;el.dataset.partial="1";el.dataset.multiLive="1";
    const body=element("div",null,"msg-body");el.append(body);decorate(el,p);$("#chat-log").append(el);
    const es=new EventSource("/runs/"+rid+"/events?cursor=0",{withCredentials:true});c.es=es;
    let text="",last=0;
    es.onmessage=ev=>{
      if(!current(c)||c.es!==es)return;
      try{
        const d=JSON.parse(ev.data);if(d.run_id!==rid||d.seq<=last)return;last=d.seq;
        if(d.event_type==="message.token"){
          text+=d.payload?.text||"";
          const target=document.querySelector('.msg[data-run-id="'+rid+'"][data-multi-live="1"]');
          if(target)target.querySelector(".msg-body").innerHTML=host.renderMarkdown(text);
          $("#chat-log").scrollTop=$("#chat-log").scrollHeight;
        }
        if(["run.completed","run.failed","run.cancelled","run.output_limited","run.budget_exceeded","run.refused"].includes(d.event_type)){
          es.close();c.es=null;c.streamRun=null;poll(c);
        }
      }catch{}
    };
    es.onerror=()=>{es.close();if(current(c)&&c.es===es){c.es=null;c.streamRun=null;el.remove();}};
  }
  async function poll(c){
    if(!current(c)||!c.config||c.polling||c.action)return;
    c.polling=true;
    const seq=c.cycleEpoch;
    try{
      const d=await host.api(path(c)+"/cycles?summary=1");if(!pollCurrent(c,seq))return;
      c.latest=d.latest;c.totals=d.participant_usage||{};c.fxDate=d.fx_date;
      await reloadMessages(c,seq);if(!pollCurrent(c,seq))return;
      renderUsage(c);renderCycle(c);
      const r=c.latest,s=r?.steps?.[r.cursor];
      if(r&&ACTIVE.has(r.status)&&s?.run_id&&s.status==="RUNNING"){
        const p=r.config.participants.find(x=>x.id===s.participant_id);
        if(c.streamRun===s.run_id&&!document.querySelector('.msg[data-run-id="'+s.run_id+'"]'))closeStream(c);
        stream(c,s.run_id,p);
      }else closeStream(c);
    }catch(ex){if(pollCurrent(c,seq))$("#multi-cycle-note").textContent="Suivi indisponible : "+ex.message;}
    finally{c.polling=false;if(current(c)&&!c.action&&c.cycleEpoch!==seq)void poll(c);}
  }
  async function action(c,verb,intervention){
    if(!current(c)||!c.latest||c.action)return;
    c.action=true;c.cycleEpoch++;host.state.sending=true;renderCycle(c);host.setChatError("");
    try{
      // The driver can commit a step receipt between the last poll and the
      // click. Refresh the SAME cycle, never retarget the intent to a new one.
      const observed=c.latest, url=path(c)+"/cycles/"+observed.id;
      for(let attempt=0;attempt<3;attempt++){
        const fresh=await host.api(url);if(!current(c))return;
        c.latest=fresh;
        if(!ACTIVE.has(fresh.status))throw Error("Le cycle s’est terminé avant la commande.");
        if(verb==="stop"&&fresh.status==="STOPPING")return;
        if(verb==="pause"&&["PAUSING","PAUSED"].includes(fresh.status))return;
        if(verb==="resume"&&observed.status==="PAUSED"&&
            (fresh.status!=="PAUSED"||fresh.cursor!==observed.cursor))
          throw Error("Le point de reprise a changé. Vérifiez le cycle avant de reprendre.");
        const body={action:verb,revision:fresh.revision};
        if(intervention!==undefined)body.intervention=intervention;
        try{
          c.latest=await host.api(url,{method:"POST",json:body});
          if(!current(c))return;
          if(intervention!==undefined){$("#chat-input").value="";host.clearComposerDraft(c.thread);host.autosizeChatInput();}
          break;
        }catch(ex){
          // A 409 is a definitive CAS rejection (no action committed), unlike
          // an interrupted HTTP response. Only retry stop/pause on the same cycle.
          if(ex.status!==409||!["stop","pause"].includes(verb)||attempt===2)throw ex;
        }
      }
    }catch(ex){host.setChatError(ex.message);}
    finally{c.action=false;host.state.sending=false;if(current(c)){renderCycle(c);await poll(c);}}
  }
  async function handleSend(content){
    const thread=host.state.conversationId,token=host.state.token;
    await threadChanged();const c=ctx;
    if(!current(c)||thread!==c.thread||token!==c.token)throw Error("Le fil a changé.");
    if(c.error&&!c.config)throw c.error;
    if(!c.config)return false;
    if(c.action)return true;
    if(c.latest?.status==="PAUSED"){await action(c,"resume",content);return true;}
    if(c.latest&&ACTIVE.has(c.latest.status))throw Error("Mettez le cycle en pause avant d’intervenir.");
    if(host.state.pendingAttachmentIds.length)throw Error("Les pièces jointes ne sont pas prises en charge en multi-chat.");
    const transcript=$("#multi-consent-transcript").checked,memory=$("#multi-consent-memory").checked,sourceConsent=$("#multi-consent-sources").checked;
    const sourceIds=[...c.selectedSources];
    if(sourceIds.length&&!sourceConsent)throw Error("Confirmez le partage des documents cochés.");
    if(!transcript||(c.config.memory!=="fresh"&&!memory))throw Error("Confirmez les transferts de données avant de lancer le cycle.");
    const budget=$("#multi-budget");if(!budget.checkValidity()||!budget.value)throw Error("Budget du cycle invalide.");
    const confirmedConfig=JSON.stringify(c.config);
    c.action=true;c.starting=true;c.cycleEpoch++;host.state.sending=true;renderCycle(c);host.setChatError("");
    try{
      await flush();if(!current(c))return true;
      if(JSON.stringify(c.config)!==confirmedConfig||JSON.stringify([...c.selectedSources])!==JSON.stringify(sourceIds))throw Error("Configuration modifiée : confirmez de nouveau les transferts.");
      const command={content,config_revision:c.revision,max_cost_usd:Number(budget.value),consent_share_transcript:transcript,consent_share_memory:memory,source_ids:sourceIds,consent_share_sources:sourceConsent};
      const fingerprint=JSON.stringify(command);
      if(!c.requestId||c.requestId.fingerprint!==fingerprint)c.requestId={id:crypto.randomUUID(),fingerprint};
      c.latest=await host.api(path(c)+"/cycles",{method:"POST",json:{...command,cycle_id:c.requestId.id}});
      if(!current(c))return true;
      c.requestId=null;$("#chat-input").value="";host.clearComposerDraft(c.thread);host.autosizeChatInput();c.selectedSources.clear();renderSources(c);consentReset();
    }finally{host.state.sending=false;c.action=false;c.starting=false;if(current(c)){renderCycle(c);await poll(c);}}
    return true;
  }
  function renderSources(c){
    if(!current(c))return;
    const box=$("#multi-source-list");box.replaceChildren();$("#multi-source-wrap").hidden=!c.sources.length;
    for(const s of c.sources){
      const label=element("label",null,"row"),cb=element("input");cb.type="checkbox";cb.checked=c.selectedSources.has(s.id);
      cb.onchange=()=>{if(cb.checked)c.selectedSources.add(s.id);else c.selectedSources.delete(s.id);$("#multi-consent-sources").checked=false;};
      label.append(cb,element("span",s.label||s.ref_id));box.append(label);
    }
  }
  async function refreshSources(c=ctx){
    if(!current(c)||!c.config)return;
    const project=host.state.projectId,seq=++c.sourceSeq;
    try{
      const data=project?await host.api("/projects/"+project+"/sources?selected=1"):{sources:[]};
      if(!current(c)||seq!==c.sourceSeq||project!==host.state.projectId)return;
      c.sources=(data.sources||[]).filter(s=>s.kind==="attachment"&&s.ref_id);
      const allowed=new Set(c.sources.map(s=>s.id));
      for(const id of c.selectedSources)if(!allowed.has(id)){c.selectedSources.delete(id);$("#multi-consent-sources").checked=false;}
      renderSources(c);
    }catch(ex){if(current(c)){c.sources=[];c.selectedSources.clear();renderSources(c);$("#multi-consent-sources").checked=false;}}
  }
  function catalogChanged(){if(current(ctx)&&ctx.config)renderConfig(ctx);}
  function init(args){
    host=args;
    $("#btn-new-multi-chat").onclick=create;
    $("#btn-multi-advanced").onclick=()=>{$("#multi-advanced").hidden?openPanel(ctx):hidePanel();};
    $("#multi-advanced-close").onclick=hidePanel;
    $("#multi-settings-participant").onchange=()=>{if(current(ctx)){ctx.selected=$("#multi-settings-participant").value;renderSettings(ctx);}};
    $("#multi-add").onclick=()=>{const c=ctx,list=catalog();if(!current(c)||!c.config||c.config.participants.length>=5||!list.length)return;c.config.participants.push(makeParticipant(c,list[c.config.participants.length%list.length]));changed(c,true);};
    $("#multi-add-step").onclick=()=>{const c=ctx;if(!current(c)||c.config.order.length>=7)return;c.config.order.push(c.config.participants[c.config.order.length%c.config.participants.length].id);changed(c,true);};
    $("#multi-memory").onchange=()=>{if(current(ctx)){ctx.config.memory=$("#multi-memory").value;changed(ctx,true);}};
    $("#multi-config-reload").onclick=async()=>{const c=ctx;if(!current(c)||c.busy)return;if(!window.confirm("Abandonner les modifications non enregistrées ?"))return;clearTimeout(c.timer);try{const r=await host.api(path(c));if(!current(c))return;c.revision=r.revision;c.config=r.config;c.dirty=false;c.error=null;$("#multi-config-reload").hidden=true;renderConfig(c);renderSettings(c);status(c,"Enregistré · révision "+c.revision);}catch(ex){report(c,ex);}};
    $("#multi-pause").onclick=()=>action(ctx,"pause");$("#multi-resume").onclick=()=>action(ctx,"resume");$("#multi-stop").onclick=()=>action(ctx,"stop");
    setInterval(()=>{if(current(ctx)&&ctx.config&&!document.hidden)poll(ctx);},900);
  }
  window.DMMulti={init,threadChanged,catalogChanged,handleSend,flush,reset,decorate,refreshSources};
})();
