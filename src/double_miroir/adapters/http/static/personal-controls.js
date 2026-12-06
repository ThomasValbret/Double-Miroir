/* Persisted owner preferences. No model calls from this module. */
(() => {
  const $=s=>document.querySelector(s), threadFields={"thread-system-prompt":"system_prompt","thread-temperature":"temperature",
    "thread-max-prompt":"max_prompt_tokens","thread-max-context":"max_context_tokens"};
  const profilePath="/settings/chat-preferences";
  const nativeLabels={top_p:"Top-p",top_k:"Top-k",frequency_penalty:"Pénalité de fréquence",presence_penalty:"Pénalité de présence",seed:"Seed",reasoning_effort:"Effort natif",reasoning_budget:"Budget de réflexion (tokens)",max_output_tokens:"Sortie maximale (tokens)"};
  const nativeFields={temperature:"thread-temperature",max_prompt_tokens:"thread-max-prompt",max_context_tokens:"thread-max-context"};
  let host=null,current=null,authToken="",usageSeq=0;
  const entries=new Map();
  function entry(path) {
    if(!entries.has(path))entries.set(path,{row:null,pending:{},timer:null,busy:null,token:host.state.token,error:null});
    return entries.get(path);
  }
  function status(path,text) {
    const node=path===profilePath?$("#profile-preferences-status"):path===current?$("#advanced-status"):null;
    if(node)node.textContent=text;
  }
  function active(path,e){return host?.state.token===e.token&&entries.get(path)===e;}
  function defaultsQuery(){
    const s=host.composerSelection(), q=new URLSearchParams({provider:s.provider,model:s.model,effort:s.effort});
    if(s.connection_id)q.set("connection_id",s.connection_id);
    return "?"+q.toString();
  }
  function paint(path,e){
    if(!active(path,e)||!e.row)return;
    const row=e.row, d=row.defaults||{};
    if(path===profilePath){
      $("#profile-biography").value=row.biography||"";
      $("#profile-fx-rate").value=row.usd_to_eur??"";
      $("#profile-fx-date").value=row.fx_date||"";
      for(const id of ["profile-biography","profile-fx-rate","profile-fx-date"])$("#"+id).disabled=false;
    }else if(path===current){
      for(const [id,key] of Object.entries(threadFields)){
        const el=$("#"+id);
        el.value=key==="system_prompt"?(row[key]??d.system_prompt??""):(row.model_settings?.[key]??"");
        el.disabled=key!=="system_prompt"&&!d.native_controls?.[key];
        if(key!=="system_prompt"&&d.native_controls?.[key]) {
          el.min=d.native_controls[key].min;el.max=d.native_controls[key].max;
        }
      }
      $("#thread-system-reset").disabled=false;
      $("#thread-native-reset").disabled=false;
      $("#thread-legacy-reset").hidden=!["temperature","max_context_tokens","max_prompt_tokens"].some(k=>row[k]!=null);
      const box=$("#thread-native-controls");box.replaceChildren();
      for(const [key,label] of Object.entries(nativeLabels)){
        const spec=d.native_controls?.[key];if(!spec)continue;
        const wrap=document.createElement("label");wrap.textContent=label;
        const input=document.createElement(spec.choices?"select":"input");
        input.id="native-"+key;
        if(spec.choices){for(const option of ["",...spec.choices]){
          const o=document.createElement("option");o.value=option;o.textContent=option||"Hériter";input.append(o);
        }}else{input.type="number";input.min=spec.min;input.max=spec.max;input.step=spec.integer?"1":"any";input.placeholder="Hériter";}
        input.value=row.model_settings?.[key]??"";
        input.addEventListener("change",()=>{if(input.checkValidity())enqueueModel(path,key,input.value===""?null:spec.choices?input.value:Number(input.value));});
        wrap.append(input);box.append(wrap);
      }
      $("#thread-temperature").placeholder=d.supports_temperature===false?"Non accepté":(row.temperature!=null?"Hérité du fil : "+row.temperature:"Défaut harnais : "+(d.temperature??"inconnu"));
      $("#thread-max-context").placeholder=row.max_context_tokens!=null?"Hérité du fil : "+row.max_context_tokens:d.context_tokens??"Inconnu";
      $("#thread-max-prompt").placeholder=row.max_prompt_tokens!=null?"Hérité du fil : "+row.max_prompt_tokens:"Automatique";
      $("#thread-model-defaults").textContent="Défauts déclarés : fenêtre "+(d.context_tokens??"inconnue")+
        " · sortie "+(d.max_output_tokens??"selon fenêtre")+" · température "+(d.temperature??"non applicable")+
        ". Une limite personnalisée ne peut agrandir le modèle.";
    }
    status(path,(row.durable?"Enregistré":"Mode démo, non durable")+" · révision "+row.revision);
  }
  function disableThread(){
    for(const id of Object.keys(threadFields)){$("#"+id).disabled=true;$("#"+id).value="";}
    $("#thread-system-reset").disabled=true;
    $("#thread-native-reset").disabled=true;$("#thread-legacy-reset").hidden=true;$("#thread-native-controls").replaceChildren();
    $("#thread-model-defaults").textContent="";
  }
  async function load(path,withDefaults=false){
    const e=entry(path), serial=(e.serial||0)+1;e.serial=serial;
    if(e.busy||Object.keys(e.pending).length)return;
    status(path,"Chargement…");
    const query=withDefaults?defaultsQuery():"";
    try{
      const data=await host.api(path+query);
      if(!active(path,e)||e.serial!==serial||e.busy||Object.keys(e.pending).length)return;
      if(withDefaults&&(path!==current||query!==defaultsQuery()))return;
      e.row=data;e.query=query;e.error=null;paint(path,e);
    }catch(ex){
      if(active(path,e)&&e.serial===serial){status(path,ex.message);if(path===current)disableThread();}
    }
  }
  function enqueue(path,patch,delay=350){
    const e=entry(path);
    if(!active(path,e)||!e.row)return;
    Object.assign(e.pending,patch);e.error=null;
    clearTimeout(e.timer);status(path,"Modification en attente…");
    e.timer=setTimeout(()=>save(path,e).catch(()=>{}),delay);
  }
  function enqueueModel(path,key,value){
    const e=entry(path);if(!e.row||e.query!==defaultsQuery())return;
    enqueue(path,{__model_patch:{...(e.pending.__model_patch||{}),[key]:value}});
  }
  async function save(path,e){
    clearTimeout(e.timer);e.timer=null;
    if(!active(path,e))return;
    if(e.busy){await e.busy;if(Object.keys(e.pending).length)return save(path,e);return;}
    if(!Object.keys(e.pending).length){if(e.error)throw e.error;return;}
    const patch=e.pending;e.pending={};
    status(path,"Enregistrement…");
    e.busy=(async()=>{
      try{
        const {__model_patch,...ordinary}=patch;
        const data=await host.api(path+(e.query||""),{method:"PATCH",json:{revision:e.row.revision,patch:ordinary,...(__model_patch?{model_patch:__model_patch}:{})}});
        if(!active(path,e))return;
        e.row={...e.row,...data};e.error=null;
        status(path,(data.durable?"Enregistré":"Mode démo, non durable")+" · révision "+data.revision);
        if(path===profilePath)refreshUsage();
      }catch(ex){
        if(active(path,e)){
          const modelPatch={...(patch.__model_patch||{}),...(e.pending.__model_patch||{})};
          e.pending={...patch,...e.pending};if(Object.keys(modelPatch).length)e.pending.__model_patch=modelPatch;e.error=ex;
          status(path,"Non enregistré : "+ex.message);
        }
        throw ex;
      }
    })();
    try{await e.busy;}finally{e.busy=null;}
    if(Object.keys(e.pending).length&&!e.error)return save(path,e);
  }
  async function flush(){
    for(const [p,e] of entries){
      if(active(p,e)&&(e.busy||Object.keys(e.pending).length||e.error))await save(p,e);
    }
  }
  function threadChanged(force=false){
    if(!host?.state.token||!host.state.conversationId)return;
    if(authToken!==host.state.token){reset();authToken=host.state.token;}
    const path="/conversations/"+host.state.conversationId+"/preferences";
    if(path===current&&!force)return;
    if(path!==current){disableThread();current=path;clearUsage();}
    refreshUsage();
    if(!$("#chat-advanced").hidden&&$("#chat-provider").options.length)load(path,true);
  }
  async function modelChanged(){
    if(!current||$("#chat-advanced").hidden||!$("#chat-provider").options.length)return;
    const path=current,e=entry(path);disableThread();
    try{if(e.busy||Object.keys(e.pending).length||e.error)await save(path,e);
      if(path===current)await load(path,true);
    }catch(ex){status(path,"Non enregistré : "+ex.message);}
  }
  function openPanel(open){
    $("#chat-advanced").hidden=!open;
    $("#btn-chat-advanced").setAttribute("aria-expanded",String(open));
    document.querySelector(".chat-layout").classList.toggle("with-advanced",open);
    if(open){threadChanged();if(current)load(current,true);}
  }
  function clearUsage(){
    for(const id of ["chat-usage-in","chat-usage-out","chat-usage-cache","chat-usage-write"])$("#"+id).textContent="—";
    $("#chat-usage-price").textContent="— €";$("#chat-usage-note").textContent="";
  }
  async function refreshUsage(){
    const id=host?.state.conversationId,token=host?.state.token,seq=++usageSeq;
    if(!id||!token)return;
    try{
      const row=await host.api("/conversations/"+id+"/usage");
      if(seq!==usageSeq||id!==host.state.conversationId||token!==host.state.token)return;
      const fmt=k=>row[k]==null?"—":Number(row[k]).toLocaleString("fr-FR")+(row[k+"_unknown_calls"]?"*":"");
      $("#chat-usage-in").textContent=fmt("input_tokens");
      $("#chat-usage-out").textContent=fmt("output_tokens");
      $("#chat-usage-cache").textContent=fmt("cache_read_tokens");
      $("#chat-usage-write").textContent=fmt("cache_write_tokens");
      $("#chat-usage-price").textContent=row.cost_eur==null?(row.cost_usd==null?"— €":Number(row.cost_usd).toFixed(4)+" $ · — €"):
        Number(row.cost_eur).toLocaleString("fr-FR",{minimumFractionDigits:4,maximumFractionDigits:4})+" €"+(row.cost_usd_unknown_calls?"*":"");
      $("#chat-usage-note").textContent=(row.legacy_runs?"Historique partiel. ":"")+
        (row.cost_eur==null?"Taux EUR ou coût indisponible. ":"Sous-total chiffré · taux "+row.fx_date+". ")+
        (row.provider_reported_calls?row.provider_reported_calls+" coût(s) déclaré(s) fournisseur. ":"")+
        (row.tariff_estimate_calls?row.tariff_estimate_calls+" estimation(s) locale(s). ":"")+
        (row.cost_usd_unknown_calls||row.input_tokens_unknown_calls||row.output_tokens_unknown_calls||row.cache_read_tokens_unknown_calls?"* données incomplètes. ":"")+
        (row.durable?"":"Démo.");
    }catch(ex){if(seq===usageSeq){clearUsage();$("#chat-usage-note").textContent=ex.message;}}
  }
  function loadProfile(){if(host?.state.token)load(profilePath);}
  function reset(){
    for(const e of entries.values())clearTimeout(e.timer);
    entries.clear();current=null;authToken="";usageSeq++;clearUsage();disableThread();
    $("#profile-biography").value="";$("#profile-fx-rate").value="";$("#profile-fx-date").value="";
    for(const id of ["profile-biography","profile-fx-rate","profile-fx-date"])$("#"+id).disabled=true;
    openPanel(false);
  }
  function init(args){
    host=args;
    $("#btn-chat-advanced").addEventListener("click",()=>openPanel($("#chat-advanced").hidden));
    $("#chat-advanced-close").addEventListener("click",()=>openPanel(false));
    $("#chat-model").addEventListener("change",modelChanged);
    $("#chat-effort").addEventListener("change",modelChanged);
    for(const [id,key] of Object.entries(threadFields)){
      const el=$("#"+id);
      const event=id==="thread-system-prompt"?"input":"change";
      el.addEventListener(event,()=>{
        if(!current||!el.checkValidity())return;
        if(id==="thread-system-prompt")enqueue(current,{[key]:el.value});
        else enqueueModel(current,key,el.value===""?null:Number(el.value));
      });
    }
    $("#thread-system-reset").addEventListener("click",()=>{
      if(!current)return;
      const e=entry(current);
      $("#thread-system-prompt").value=e.row?.defaults?.system_prompt||"";
      enqueue(current,{system_prompt:null},0);
    });
    $("#thread-legacy-reset").addEventListener("click",()=>{
      if(!current)return;enqueue(current,{temperature:null,max_context_tokens:null,max_prompt_tokens:null},0);
      $("#thread-legacy-reset").hidden=true;
    });
    $("#thread-native-reset").addEventListener("click",()=>{
      if(!current)return;const e=entry(current);
      for(const key of new Set([...Object.keys(e.row?.model_settings||{}),...Object.keys(e.pending.__model_patch||{})]))enqueueModel(current,key,null);
      for(const [key,id] of Object.entries(nativeFields))$("#"+id).value="";
      $("#thread-native-controls").querySelectorAll("input,select").forEach(el=>el.value="");
    });
    $("#profile-biography").addEventListener("input",()=>enqueue(profilePath,{biography:$("#profile-biography").value}));
    function fx(){
      const rate=$("#profile-fx-rate"),date=$("#profile-fx-date");
      if(!rate.checkValidity()||(rate.value&&!date.value)){status(profilePath,"Indiquez le taux et sa date.");return;}
      enqueue(profilePath,{usd_to_eur:rate.value===""?null:Number(rate.value),fx_date:date.value},0);
    }
    $("#profile-fx-rate").addEventListener("change",fx);
    $("#profile-fx-date").addEventListener("change",fx);
    reset();
    // Read-only polling includes async postprocessing after SSE terminal.
    setInterval(()=>{if(host.state.token&&host.state.conversationId&&!document.hidden)refreshUsage();},3000);
  }
  window.DMPersonal={init,threadChanged,modelChanged,refreshUsage,loadProfile,flush,reset};
})();
