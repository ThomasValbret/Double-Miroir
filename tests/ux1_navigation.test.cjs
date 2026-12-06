"use strict";
const {test}=require("node:test");
const assert=require("node:assert/strict");
const nav=require("../src/double_miroir/adapters/http/static/workspace-navigation.js");
function fixture(narrow=false){
  const ids=["threads-rail","btn-toggle-threads","btn-chat-advanced","btn-multi-advanced","citation-panel","chat-run-inspector","chat-advanced","multi-advanced","chat-canvas-rail"];
  const nodes=Object.fromEntries(ids.map(id=>[id,{hidden:true,attrs:{},setAttribute(k,v){this.attrs[k]=v;}}]));
  const layout={dataset:{}};
  const controller=nav.create({getElementById:id=>nodes[id],querySelector:()=>layout},()=>narrow);
  controller.reset();
  return {nodes,layout,controller};
}
test("desktop history defaults open and can actually close",()=>{
  const {nodes,layout,controller}=fixture();
  assert.equal(nodes["threads-rail"].hidden,false);
  assert.equal(layout.dataset.history,"open");
  controller.history(false);
  assert.equal(nodes["threads-rail"].hidden,true);
  assert.equal(layout.dataset.history,"closed");
  assert.equal(nodes["btn-toggle-threads"].attrs["aria-expanded"],"false");
});
test("each contextual drawer excludes all others",()=>{
  const {nodes,layout,controller}=fixture();
  for(const id of ["citation-panel","chat-run-inspector","chat-advanced","multi-advanced","chat-canvas-rail"]){
    controller.show(id);
    assert.equal(layout.dataset.context,id);
    for(const key of ["citation-panel","chat-run-inspector","chat-advanced","multi-advanced","chat-canvas-rail"])
      assert.equal(nodes[key].hidden,key!==id);
    assert.equal(nodes["threads-rail"].hidden,false);
  }
  controller.close("chat-advanced");
  assert.equal(controller.current(),"chat-canvas-rail");
  controller.close();
  assert.equal(layout.dataset.context,"closed");
});
test("narrow viewport keeps a single overlay",()=>{
  const {nodes,controller}=fixture(true);
  assert.equal(nodes["threads-rail"].hidden,true);
  controller.history(true);
  controller.show("citation-panel");
  assert.equal(nodes["threads-rail"].hidden,true);
  controller.history(true);
  assert.equal(nodes["citation-panel"].hidden,true);
  assert.equal(controller.current(),null);
});
const rows=[
  {id:"1",project_id:null,created_at:"2026-01-01",last_message_at:"2026-12-01",archived:false},
  {id:"2",project_id:"p",created_at:"2026-11-01",archived:false},
  {id:"3",project_id:"p",created_at:"2026-12-02",archived:true},
  {id:"4",project_id:null,created_at:"2026-12-03",temporary:true,archived:false},
  ...Array.from({length:10},(_,i)=>({id:"old-"+i,created_at:"2025-01-01",archived:false}))
];
test("history includes all old active conversations without project filtering by default",()=>{
  const ids=nav.sortThreads(nav.filterThreads(rows,"all",null,false)).map(x=>x.id);
  assert.equal(ids.length,12);
  assert.equal(ids[0],"1");
  assert.ok(ids.includes("old-9"));
});
test("archive, project, personal and temporary filters are disjoint",()=>{
  assert.deepEqual(nav.filterThreads(rows,"project","p",false).map(x=>x.id),["2"]);
  assert.deepEqual(nav.filterThreads(rows,"all",null,true).map(x=>x.id),["3"]);
  assert.deepEqual(nav.filterThreads(rows,"temporary",null,false).map(x=>x.id),["4"]);
  assert.equal(nav.filterThreads(rows,"personal",null,false).length,11);
});
test("sort is stable by identity and does not mutate input",()=>{
  const input=[{id:"b",created_at:"2026-01-01"},{id:"a",created_at:"2026-01-01"}];
  assert.deepEqual(nav.sortThreads(input).map(x=>x.id),["a","b"]);
  assert.equal(input[0].id,"b");
});
