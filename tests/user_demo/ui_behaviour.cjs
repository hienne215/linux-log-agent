/* Dependency-free frontend regressions. Fake HTTP/DOM only; NO real approval. */
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const {spawnSync}=require('node:child_process');
const root=path.resolve(__dirname,'../..');
const html=fs.readFileSync(path.join(root,'src/agent/user_demo/ui.html'),'utf8');
const script=html.match(/<script[^>]*>([\s\S]*?)<\/script>/)[1];
const ids=Array.from(html.matchAll(/\bid="([^"]+)"/g),m=>m[1]);
assert.equal(new Set(ids).size,ids.length,'duplicate DOM ids');
const fixtureRun=spawnSync(path.join(root,'.venv/bin/python'),['-B','-c',"import runpy,json;print(json.dumps(runpy.run_path('tests/user_demo/ui_preview.py')['states']()))"],{cwd:root,encoding:'utf8'});
assert.equal(fixtureRun.status,0,fixtureRun.stderr);
const fixtures=JSON.parse(fixtureRun.stdout);
class Element {
  constructor(tag,id){this.tagName=tag;this.id=id;this.children=[];this.dataset={};this.attributes={};this.hidden=false;this.disabled=false;this.value='';this.className='';this.open=false;this._text='';}
  set hidden(value){this._hidden=Boolean(value);}
  get hidden(){return this._hidden;}
  set disabled(value){this._disabled=Boolean(value);}
  get disabled(){return this._disabled;}
  set textContent(value){this._text=String(value??'');this.children=[];}
  get textContent(){return this._text+this.children.map(x=>x.textContent).join(' ');}
  append(...nodes){this.children.push(...nodes);}
  replaceChildren(...nodes){this._text='';this.children=[...nodes];}
  setAttribute(k,v){this.attributes[k]=v;}
  focus(){this.focused=true;}
  querySelectorAll(selector){const result=[];for(const c of this.children){if(selector==='details[open]'&&c.tagName==='details'&&c.open)result.push(c);result.push(...c.querySelectorAll(selector));}return result;}
  click(){if(!this.disabled)return this.onclick?.({preventDefault(){}});}
}
function harness(initial=fixtures.normal,options={}){
  const nodes=Object.fromEntries(ids.map(id=>[id,new Element('div',id)]));
  for(const id of ['diagnose','direct','propose','restore','reject'])nodes[id].tagName='button';
  let server=structuredClone(initial),release;
  const requests=[];
  const context={console,Date,JSON,Math,Set,Object,Error,
    document:{getElementById(id){assert.ok(nodes[id],'unknown id '+id);return nodes[id];},createElement:tag=>new Element(tag)},
    setInterval(){},setTimeout(){},URL:{createObjectURL(){return 'blob:test';},revokeObjectURL(){}},
    async fetch(url,init={}){
      const method=init.method||'GET';requests.push({url,method,body:init.body?JSON.parse(init.body):null});
      if(method==='POST'&&options.hold)await new Promise(resolve=>{release=resolve;});
      if(method==='POST'&&options.error)return {ok:false,json:async()=>({error:options.error})};
      return {ok:true,json:async()=>method==='POST'?{accepted:true}:structuredClone(server)};
    }};
  vm.createContext(context);vm.runInContext(script,context);
  return {nodes,requests,context,
    async ready(){await new Promise(setImmediate);},
    render(s){context.__fixture=structuredClone(s);server=structuredClone(s);vm.runInContext('render(__fixture)',context);},
    async click(id){return nodes[id].onclick();},
    release(){assert.ok(release,'no pending request');release();},
    text(id){return nodes[id].textContent;}};
}
let count=0;
async function test(name,run){await run();count++;console.log('PASS '+name);}
(async()=>{
await test('normal: scoped result, AI warning and no restore form',async()=>{
  const h=harness();await h.ready();assert.equal(h.text('service-value'),'Đang chạy');assert.equal(h.nodes.recovery.hidden,true);assert.equal(h.nodes['comparison-panel'].hidden,true);assert.equal(h.nodes.ai.hidden,false);assert.match(html,/Cần kiểm tra lại/);
});
await test('AI and direct buttons keep the existing two request payloads',async()=>{
  for(const [button,direct] of [['diagnose',false],['direct',true]]){const h=harness();await h.ready();await h.click(button);const post=h.requests.find(r=>r.method==='POST');assert.equal(post.url,'/api/diagnose');assert.equal(post.body.direct,direct);assert.deepEqual(Object.keys(post.body).sort(),['direct','question']);}
});
await test('config error: application file/line/log remain visible',async()=>{
  const h=harness(fixtures.error);await h.ready();assert.equal(h.nodes.extraction.hidden,false);assert.match(h.text('location'),/dòng 4.*ứng dụng trích xuất/);assert.match(h.text('location-note'),/nginx -t \+ log khớp/);assert.equal(h.nodes.propose.hidden,false);
});
await test('running AI: status, spinner and all action controls locked',async()=>{
  const h=harness(fixtures.running_ai);await h.ready();for(const id of ['diagnose','direct','restore','propose'])assert.equal(h.nodes[id].disabled,true);assert.equal(h.nodes.spinner.hidden,false);assert.match(h.text('status'),/đang giải thích/);assert.match(h.text('ai-text'),/Đang chờ AI/);assert.notEqual(h.nodes.status.className,'error');
});
await test('diff: no autofill; exact ID enables UI only; wrong ID stays locked',async()=>{
  const h=harness(fixtures.diff);await h.ready();assert.equal(h.nodes.confirmation.value,'');assert.equal(h.nodes.restore.disabled,true);h.nodes.confirmation.value='approved';h.nodes.confirmation.oninput();assert.equal(h.nodes.restore.disabled,true);h.nodes.confirmation.value=fixtures.diff.action.action_id;h.nodes.confirmation.oninput();assert.equal(h.nodes.restore.disabled,false);assert.equal(h.requests.filter(r=>r.method==='POST').length,0);
});
await test('expired proposal never enables restore or recreates approval',async()=>{
  const h=harness(fixtures.expired);await h.ready();h.nodes.confirmation.value=fixtures.expired.action.action_id;h.nodes.confirmation.oninput();assert.equal(h.nodes.restore.disabled,true);assert.equal(h.nodes.approval.hidden,true);assert.match(h.text('action-status'),/hết hạn/);assert.match(h.text('status'),/hết hạn/);
});
await test('approved fixture: before/after table and consumed confirmation',async()=>{
  const h=harness(fixtures.approved);await h.ready();assert.equal(h.nodes['comparison-panel'].hidden,false);assert.equal(h.nodes.comparison.children.length,3);assert.equal(h.nodes.approval.hidden,true);assert.match(h.text('action-status'),/Đã khôi phục/);
});
await test('insufficient data is retained, never relabelled HTTP pass',async()=>{
  const h=harness(fixtures.insufficient);await h.ready();assert.equal(h.nodes.coverage.hidden,false);assert.match(h.text('coverage'),/Chưa đủ bằng chứng/);assert.match(h.text('status'),/chưa đủ bằng chứng/);assert.equal(h.text('http-value'),'Chưa đủ dữ liệu');assert.match(h.text('timeline'),/PERMISSION_DENIED/);assert.match(h.text('ai-text'),/Không có giải thích AI hợp lệ/);
});
await test('tool origins and separate local read remain explicit',async()=>{
  const h=harness();await h.ready();assert.match(h.text('timeline'),/AI chọn/);assert.match(h.text('timeline'),/Ứng dụng thêm/);assert.match(h.text('timeline'),/không phải MCP/);
});
await test('advanced tab does not issue a tool call or change question',async()=>{
  const h=harness();await h.ready();const q=h.nodes.question.value;const n=h.requests.length;await h.click('tab-advanced');assert.equal(h.nodes['advanced-panel'].hidden,false);assert.equal(h.nodes['demo-panel'].hidden,true);await h.click('tab-demo');assert.equal(h.nodes.question.value,q);assert.equal(h.requests.length,n);
});
await test('reload: restore server result and question, never confirmation',async()=>{
  const h=harness(fixtures.diff);await h.ready();h.nodes.confirmation.value=fixtures.diff.action.action_id;
  const reload=harness(fixtures.diff);await reload.ready();assert.equal(reload.text('config-value'),'Có lỗi cú pháp');assert.equal(reload.nodes.question.value,'Kiểm tra Nginx demo.');assert.equal(reload.nodes.confirmation.value,'');assert.equal(reload.nodes.restore.disabled,true);assert.equal(reload.requests.filter(r=>r.method==='POST').length,0);
});
await test('double click diagnosis: exactly one POST and spinner stops',async()=>{
  const h=harness(fixtures.normal,{hold:true});await h.ready();const first=h.click('direct');await h.click('direct');assert.equal(h.requests.filter(r=>r.method==='POST').length,1);h.release();await first;assert.equal(h.nodes.spinner.hidden,true);assert.equal(h.nodes.direct.disabled,false);
});
await test('double click restore uses fake HTTP only, exactly one POST',async()=>{
  const h=harness(fixtures.diff,{hold:true});await h.ready();h.nodes.confirmation.value=fixtures.diff.action.action_id;h.nodes.confirmation.oninput();const first=h.click('restore');await h.click('restore');assert.equal(h.requests.filter(r=>r.method==='POST').length,1);assert.equal(h.requests.find(r=>r.method==='POST').url,'/api/restore');h.release();await first;
});
await test('request error stays readable; no retry and controls recover',async()=>{
  const h=harness(fixtures.normal,{error:'BUSY'});await h.ready();await h.click('direct');assert.match(h.text('status'),/Đang có tác vụ/);assert.equal(h.nodes.spinner.hidden,true);assert.equal(h.requests.filter(r=>r.method==='POST').length,1);
});
await test('open evidence survives model conclusion update',async()=>{
  const h=harness();await h.ready();let first=h.nodes.timeline.children[0];first.open=true;const evidence=first.children[1].children.find(e=>e.tagName==='details');evidence.open=true;const changed=structuredClone(fixtures.normal);changed.timeline.push({kind:'conclusion',text:'done',citations:[]});h.render(changed);first=h.nodes.timeline.children[0];assert.equal(first.open,true);assert.equal(first.children[1].children.find(e=>e.tagName==='details').open,true);
});
await test('a new pending diagnosis does not show old findings',async()=>{
  const h=harness(fixtures.error);await h.ready();h.render({phase:'running',operation:'diagnose',results:{},timeline:[],cleanup_pending:true});assert.equal(h.nodes.advice.hidden,true);assert.equal(h.text('config-value'),'Chưa kiểm tra');
});

await test('countdown never shows a calendar date; expires even without a new poll',async()=>{
 const h=harness(fixtures.diff);await h.ready();assert.match(h.text('expiry'),/^Còn [0-9]+:[0-9]{2} để duyệt$/);assert.doesNotMatch(h.text('expiry'),/2099|Hết hạn:/);
 const expired=structuredClone(fixtures.diff);expired.action.expires_at='2020-01-01T00:00:00Z';h.render(expired);h.nodes.confirmation.value=expired.action.action_id;h.nodes.confirmation.oninput();assert.equal(h.text('expiry'),'Đã hết hạn');assert.equal(h.nodes.restore.disabled,true);
});
await test('manual paste uses ordinary input; exact match only, no approval side effect',async()=>{
 const h=harness(fixtures.diff);await h.ready();assert.equal(h.nodes.confirmation.value,'');assert.doesNotMatch(script,/onpaste|clipboardData|navigator\.clipboard/);assert.match(html,/Tự nhập hoặc dán mã/);
 h.nodes.confirmation.value=fixtures.diff.action.action_id+' ';h.nodes.confirmation.oninput();assert.equal(h.nodes.restore.disabled,true);
 h.nodes.confirmation.value=fixtures.diff.action.action_id;h.nodes.confirmation.oninput();assert.equal(h.nodes.restore.disabled,false);assert.equal(h.requests.filter(r=>r.method==='POST').length,0);
});
await test('successful postcheck sits directly below advice; unknown is not success',async()=>{
 const h=harness(fixtures.approved);await h.ready();assert.equal(h.text('recommendation'),'Đã khôi phục thành công');assert.equal(h.nodes.extraction.hidden,true);
 assert.ok(html.indexOf('id="advice"')<html.indexOf('id="comparison-panel"'));assert.ok(html.indexOf('id="comparison-panel"')<html.indexOf('id="ai"'));
 for(const state of ['verification_incomplete','execution_unknown','restart_failed']){const s=structuredClone(fixtures.approved);s.action.state=state;h.render(s);assert.notEqual(h.text('recommendation'),'Đã khôi phục thành công');}
 const pending=structuredClone(fixtures.approved);pending.cleanup_pending=true;h.render(pending);assert.notEqual(h.text('recommendation'),'Đã khôi phục thành công');
});
await test('journal/error log counts are separate; unreadable never becomes zero',async()=>{
 const h=harness();await h.ready();assert.equal(h.text('log-value'),'Journal: 2 dòng · Error log: 0 dòng');h.render(fixtures.insufficient);assert.equal(h.text('log-value'),'Journal: không đọc được · Error log: 0 dòng');
});
await test('one collapsed row per call; no duplicated question or dropped postchecks',async()=>{
 const h=harness();await h.ready();assert.equal(h.nodes.timeline.children.length,fixtures.normal.timeline.filter(t=>t.kind==='tool').length);
 for(const row of h.nodes.timeline.children){assert.equal(row.tagName,'details');assert.equal(row.open,false);assert.equal(row.children[0].tagName,'summary');assert.doesNotMatch(row.children[0].textContent,/MCP tools|Nguồn:/);}
 const after=structuredClone(fixtures.normal);after.timeline.push({...structuredClone(after.timeline[1]),stage:'after_restore'});h.render(after);assert.equal(h.nodes.timeline.children.length,6);assert.match(h.nodes.timeline.children[5].textContent,/Hậu kiểm/);
});
await test('test banner belongs only to the isolated fixture handler',async()=>{
 assert.doesNotMatch(html,/TEST GIAO DIỆN|fixture-label/);assert.match(fs.readFileSync(path.join(root,'tests/user_demo/ui_preview.py'),'utf8'),/TEST GIAO DIỆN/);
});

await test('fresh diagnosis cannot inherit an old successful rollback label/table',async()=>{
 const h=harness(fixtures.approved);await h.ready();assert.equal(h.text('recommendation'),'Đã khôi phục thành công');assert.match(h.text('log-value'),/Error log: chưa đọc/);
 const next=structuredClone(fixtures.error);next.action=structuredClone(fixtures.approved.action);h.render(next);assert.notEqual(h.text('recommendation'),'Đã khôi phục thành công');assert.equal(h.nodes['comparison-panel'].hidden,true);assert.equal(h.nodes.extraction.hidden,false);
});
console.log(count+' frontend checks PASS; fake HTTP/DOM only, no real actions.');
})().catch(error=>{console.error(error);process.exitCode=1;});
