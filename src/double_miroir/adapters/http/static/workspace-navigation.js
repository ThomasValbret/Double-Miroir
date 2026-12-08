/* One authority for the history and contextual drawer. No API calls. */
(function(root){
  "use strict";
  const panels = {
    "citation-panel":"citation-close",
    "chat-run-inspector":"chat-run-inspector-close",
    "chat-advanced":"chat-advanced-close",
    "multi-advanced":"multi-advanced-close",
    "chat-canvas-rail":"rail-close"
  };
  function create(doc, narrow=()=>false){
    const $=id=>doc.getElementById(id);
    const layout=doc.querySelector(".chat-layout");
    let right=null;
    function sync(){
      const left=!$("threads-rail").hidden;
      layout.dataset.history=left?"open":"closed";
      layout.dataset.context=right||"closed";
      $("btn-toggle-threads").setAttribute("aria-expanded",String(left));
      $("btn-chat-advanced").setAttribute("aria-expanded",String(right==="chat-advanced"));
      $("btn-multi-advanced").setAttribute("aria-expanded",String(right==="multi-advanced"));
    }
    function history(open){
      $("threads-rail").hidden=!open;
      if(open&&narrow()) close();
      sync();
    }
    function show(id){
      if(!Object.hasOwn(panels,id))throw new Error("Unknown context drawer");
      right=id;
      for(const key of Object.keys(panels)) $(key).hidden=key!==id;
      if(narrow()) $("threads-rail").hidden=true;
      sync();
    }
    function close(id){
      if(id&&right!==id)return;
      right=null;
      for(const key of Object.keys(panels)) $(key).hidden=true;
      sync();
    }
    function reset(){
      close();
      history(!narrow());
    }
    return {history,show,close,reset,current:()=>right};
  }
  function sortThreads(rows){
    return [...rows].sort((a,b)=>String(b.updated_at||b.last_message_at||b.created_at||"").localeCompare(String(a.updated_at||a.last_message_at||a.created_at||""))||String(a.id).localeCompare(String(b.id)));
  }
  function filterThreads(rows,scope,projectId,archived){
    return rows.filter(c=>!!c.temporary===(scope==="temporary")&&!!c.archived===!!archived&&
      (scope==="all"||scope==="temporary"||(scope==="personal"&&!c.project_id)||(scope==="project"&&!!projectId&&c.project_id===projectId)));
  }
  const api={create,sortThreads,filterThreads};
  if(typeof module!=="undefined"&&module.exports)module.exports=api;
  else root.DMWorkspaceNavigation=api;
})(typeof window!=="undefined"?window:globalThis);
