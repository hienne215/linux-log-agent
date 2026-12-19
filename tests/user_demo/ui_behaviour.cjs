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
  nodes['system-target'].value='local';nodes['system-scope'].value='all';
  let server=structuredClone(initial),release;
  const requests=[],timers=new Map();let timerId=0;
  const context={console,Date,JSON,Math,Set,Object,Error,AbortController,
    document:{getElementById(id){assert.ok(nodes[id],'unknown id '+id);return nodes[id];},createElement:tag=>new Element(tag)},
    setInterval(){},setTimeout(fn){const id=++timerId;timers.set(id,fn);return id;},clearTimeout(id){timers.delete(id);},URL:{createObjectURL(){return 'blob:test';},revokeObjectURL(){}},
    async fetch(url,init={}){
      const method=init.method||'GET';requests.push({url,method,body:init.body?JSON.parse(init.body):null});
      if(method==='POST'&&options.hold)await new Promise(resolve=>{release=resolve;});
      if(method==='POST'&&options.error)return {ok:false,json:async()=>({error:options.error})};
      return {ok:true,json:async()=>method==='POST'?{accepted:true}:structuredClone(options.responses?.[url]??server)};
    }};
  vm.createContext(context);vm.runInContext(script,context);
  return {nodes,requests,context,
    async ready(){await new Promise(setImmediate);},
    render(s){context.__fixture=structuredClone(s);server=structuredClone(s);vm.runInContext('render(__fixture)',context);},
    async click(id){return nodes[id].onclick();},
    release(){assert.ok(release,'no pending request');release();},
    text(id){return nodes[id].textContent;},expireRequests(){for(const fn of [...timers.values()])fn();},pendingTimers(){return timers.size;}};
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

const systemChecks=[['service','service_status'],['health','verify_fix'],['disk','disk_usage'],['ports','listening_ports'],['failed','list_failed_units'],['journal','query_journal'],['search','search_log'],['oom','memory_oom_events'],['auth','failed_logins'],['anomaly','detect_anomaly'],['config','check_config']].map(([scope,tool])=>({scope,tool,label:tool,question:'Read '+tool}));
function hubResponses(state={phase:'idle',cleanup_pending:false}){return {'/api/system/catalog':{checks:systemChecks},'/api/system/state':state,'/api/system/history':[],'/api/system/incidents':[],'/api/vm/state':{phase:'idle',busy:false,terminal_open:false,cleanup_pending:false}};}
await test('unified system tab exposes all eleven checks without dispatch or second port',async()=>{
 const h=harness(fixtures.normal,{responses:hubResponses()});await h.ready();await h.click('tab-system');await h.ready();assert.equal(h.nodes['system-panel'].hidden,false);assert.equal(h.nodes['system-cards'].children.length,11);assert.equal(h.requests.filter(r=>r.method==='POST').length,0);assert.doesNotMatch(html,/127\.0\.0\.1:8765|<iframe/);
});
await test('all direct cards send their own read scope once, no model or arbitrary endpoint',async()=>{
 for(const [i,c] of systemChecks.entries()){const h=harness(fixtures.normal,{responses:hubResponses()});await h.ready();await h.click('tab-system');await h.ready();await h.nodes['system-cards'].children[i].onclick();const posts=h.requests.filter(r=>r.method==='POST');assert.equal(posts.length,1);assert.equal(posts[0].url,'/api/system/diagnose');assert.equal(posts[0].body.mode,'check');assert.equal(posts[0].body.scope,c.scope);assert.equal(posts[0].body.target,'local');assert.deepEqual(Object.keys(posts[0].body).sort(),['mode','question','scope','target']);}
});
await test('system chat and cancellation use existing bounded workflow routes',async()=>{
 const running={id:'a'.repeat(32),phase:'running',cleanup_pending:true,target:'laptop này',mode:'chat'};const h=harness(fixtures.normal,{responses:hubResponses(running)});await h.ready();await h.click('tab-system');await h.ready();assert.equal(h.nodes['system-run'].disabled,true);assert.equal(h.nodes['system-stop'].disabled,false);await h.click('system-stop');assert.equal(h.requests.find(r=>r.method==='POST').url,'/api/system/cancel');
 const q=harness(fixtures.normal,{responses:hubResponses()});await q.ready();q.nodes['system-question'].value='Read disk';await q.click('system-run');assert.equal(q.requests.find(r=>r.method==='POST').body.mode,'chat');
});
await test('double click system check does not dispatch twice',async()=>{
 const h=harness(fixtures.normal,{responses:hubResponses(),hold:true});await h.ready();await h.click('tab-system');await h.ready();const first=h.nodes['system-cards'].children[0].onclick();await h.nodes['system-cards'].children[0].onclick();assert.equal(h.requests.filter(r=>r.method==='POST').length,1);h.release();await first;
});
await test('system partial/unknown keeps warning, evidence source and reference limits',async()=>{
 const h=harness(fixtures.normal,{responses:hubResponses({id:'a'.repeat(32),phase:'done',status:'limited',mode:'check',target:'laptop này',text:'PERMISSION_DENIED — insufficient data',evidence:[{id:'ev-visible',source:'fixture.system.source'}],citations:['ev-visible'],execution_state:'execution_unknown',cleanup_pending:false})});await h.ready();await h.click('tab-system');await h.ready();assert.equal(h.nodes['system-limitation'].hidden,false);assert.match(h.text('system-answer'),/PERMISSION_DENIED/);assert.match(h.text('system-evidence'),/fixture.system.source/);assert.match(h.text('system-meta'),/execution_unknown/);assert.match(h.text('system-origins'),/Ứng dụng thêm/);
});
await test('another owner busy disables demo writes and starts',async()=>{
 const h=harness({...structuredClone(fixtures.diff),other_busy:true});await h.ready();h.nodes.confirmation.value=fixtures.diff.action.action_id;h.nodes.confirmation.oninput();assert.equal(h.nodes.restore.disabled,true);await h.click('direct');assert.equal(h.requests.filter(r=>r.method==='POST').length,0);
});
await test('opening VM tab only reads state; approval never implies execution',async()=>{
 const responses=hubResponses();responses['/api/vm/state']={phase:'observed',busy:false,terminal_open:false,cleanup_pending:false,approval:{state:'approved'},execution:{action_id:'a'.repeat(32),outcome:'execution_unknown',executed:null,cleanup_pending:true}};
 const h=harness(fixtures.normal,{responses});await h.ready();await h.click('tab-vm');await h.ready();assert.equal(h.requests.filter(r=>r.method==='POST').length,0);assert.match(h.text('vm-approval'),/chưa chứng minh thực thi/);assert.match(h.text('vm-execution'),/Chưa xác định/);h.nodes['vm-action-id'].value='a'.repeat(32);h.nodes['vm-action-id'].oninput();assert.equal(h.nodes['vm-verify'].disabled,true);
});
await test('VM action button opens trusted terminal; no HTTP approval or execute',async()=>{
 const h=harness(fixtures.normal,{responses:hubResponses()});await h.ready();await h.click('tab-vm');await h.ready();await h.click('vm-open');const posts=h.requests.filter(r=>r.method==='POST');assert.equal(posts.length,1);assert.equal(posts[0].url,'/api/vm/open');assert.deepEqual(posts[0].body,{});assert.doesNotMatch(script,/api\/vm\/(approve|execute|restart|grant)/);
});
await test('records tab loads existing snapshots; saving requires explicit action',async()=>{
 const responses=hubResponses();responses['/api/system/history']=[{id:'a'.repeat(32),at:'2026-12-12T10:00:00Z',target:'laptop này',tools:['disk_usage']}];const h=harness(fixtures.normal,{responses});await h.ready();await h.click('tab-records');await h.ready();assert.equal(h.requests.filter(r=>r.method==='POST').length,0);assert.equal(h.nodes['record-save'].disabled,false);h.nodes['record-notes'].value='operator';await h.click('record-save');assert.equal(h.requests.find(r=>r.method==='POST').url,'/api/system/incidents');assert.equal(h.requests.find(r=>r.method==='POST').body.snapshot,'a'.repeat(32));
});

await test('busy work is not mislabeled pending cleanup; AI explanation is separate',async()=>{
 const responses=hubResponses({id:'a'.repeat(32),phase:'running',mode:'chat',cleanup_pending:true});const h=harness(fixtures.normal,{responses});await h.ready();await h.click('tab-system');await h.ready();assert.equal(h.nodes['system-limitation'].hidden,true);
 const completed=hubResponses({id:'a'.repeat(32),phase:'done',status:'concluded',mode:'chat',conclusion:'Model explanation to verify',cleanup_pending:false});const q=harness(fixtures.normal,{responses:completed});await q.ready();await q.click('tab-system');await q.ready();assert.equal(q.nodes['system-ai'].hidden,false);assert.match(q.text('system-ai-text'),/Model explanation/);
 completed['/api/system/state'].mode='check';const direct=harness(fixtures.normal,{responses:completed});await direct.ready();await direct.click('tab-system');await direct.ready();assert.equal(direct.nodes['system-ai'].hidden,true);
});
await test('tab labels keep demo/laptop/VM scope separate without commands',async()=>{
 const h=harness(fixtures.normal,{responses:hubResponses()});await h.ready();await h.click('tab-system');await h.ready();assert.match(h.text('target-badge'),/Laptop/);assert.match(h.text('footer-scope'),/hai instance khác nhau/);h.nodes['system-target'].value='vm';h.nodes['system-target'].onchange();assert.match(h.text('target-badge'),/VM/);await h.click('tab-demo');assert.match(h.text('target-badge'),/8080/);assert.equal(h.requests.filter(r=>r.method==='POST').length,0);
});

await test('system reload restores the actual question/scope/target without dispatch',async()=>{
 const responses=hubResponses({id:'a'.repeat(32),phase:'done',status:'limited',mode:'chat',question:'Read disk on VM',scope:'disk',target_id:'vm',target:'VM',cleanup_pending:false});const h=harness(fixtures.normal,{responses});await h.ready();await h.click('tab-system');await h.ready();assert.equal(h.nodes['system-question'].value,'Read disk on VM');assert.equal(h.nodes['system-scope'].value,'disk');assert.equal(h.nodes['system-target'].value,'vm');assert.match(h.text('target-badge'),/VM/);assert.equal(h.requests.filter(r=>r.method==='POST').length,0);
});
await test('system evidence expands actual text safely, without interpreting HTML',async()=>{
 const state={phase:'done',id:'a'.repeat(32),status:'limited',mode:'check',cleanup_pending:false,evidence:[{id:'observed',source:'actual-collector',text:'<script>untrusted text</script>',preview_truncated:true}]};
 const h=harness(fixtures.normal,{responses:hubResponses(state)});await h.ready();await h.click('tab-system');await h.ready();const row=h.nodes['system-evidence'].children[0];assert.equal(row.tagName,'details');assert.equal(row.open,false);assert.match(row.textContent,/actual-collector/);assert.match(row.textContent,/<script>untrusted text<\/script>/);assert.match(row.textContent,/rút gọn/);assert.doesNotMatch(script,/innerHTML\s*=/);
});
await test('system cancellation, unknown and insufficient evidence have distinct status',async()=>{
 for(const [phase,status,outcome,expected] of [['cancelled','cancelled','execution_unknown',/Đã hủy/],['done','limited','execution_unknown',/Chưa xác định kết quả/],['done','budget_exhausted','unknown',/Chưa xác định kết quả/],['done','budget_exhausted','response_received',/hết thời gian/],['done','data_policy','not_dispatched',/không hợp lệ/],['done','tool_error','response_received',/chưa kiểm tra được/],['done','insufficient_evidence','response_received',/Chưa đủ bằng chứng/]]){
  const h=harness(fixtures.normal,{responses:hubResponses({phase,status,execution_state:outcome,id:'a'.repeat(32),cleanup_pending:false})});await h.ready();await h.click('tab-system');await h.ready();assert.match(h.text('system-status'),expected);
 }
});
await test('rejected system request stays visible across polling and never retries',async()=>{
 const h=harness(fixtures.normal,{responses:hubResponses(),error:'READ_ONLY_ONLY'});await h.ready();await h.click('tab-system');await h.ready();h.nodes['system-question'].value='restart nginx';await h.click('system-run');assert.match(h.text('system-status'),/Yêu cầu ghi bị từ chối/);
 vm.runInContext('renderSystem({phase:"idle",cleanup_pending:false})',h.context);assert.match(h.text('system-status'),/Yêu cầu ghi bị từ chối/);assert.equal(h.requests.filter(r=>r.method==='POST').length,1);
});
await test('system polling preserves an expanded unchanged evidence and clears old data for a new run',async()=>{
 const state={phase:'done',id:'a'.repeat(32),status:'concluded',cleanup_pending:false,evidence:[{id:'actual',source:'collector',text:'actual contents'}]};
 const h=harness(fixtures.normal,{responses:hubResponses(state)});await h.ready();await h.click('tab-system');await h.ready();const row=h.nodes['system-evidence'].children[0];row.open=true;h.context.__same=state;vm.runInContext('renderSystem(__same)',h.context);assert.equal(h.nodes['system-evidence'].children[0],row);assert.equal(row.open,true);
 vm.runInContext('renderSystem({phase:"running",id:"new",evidence:[]})',h.context);assert.doesNotMatch(h.text('system-evidence'),/actual contents/);
});
await test('AI deadline is clearly an explanation failure, not a failed restore',async()=>{
 const s=structuredClone(fixtures.insufficient);s.audit={...s.audit,error:'DEADLINE_EXCEEDED',ai_available:false};const h=harness(s);await h.ready();assert.match(h.text('ai-note'),/AI đã hết thời gian chờ/);assert.doesNotMatch(h.text('ai-note'),/Chưa hoàn tất thao tác/);
});
await test('reopened result is historical and old proposal remains expired',async()=>{
 const s=structuredClone(fixtures.expired);s.recovered_history=true;s.action.recovered=true;const h=harness(s);await h.ready();assert.match(h.text('status'),/dữ liệu cũ/);assert.match(h.text('action-status'),/Lịch sử/);assert.equal(h.nodes.restore.disabled,true);assert.equal(h.nodes.confirmation.value,'');assert.equal(h.requests.filter(r=>r.method==='POST').length,0);
});
await test('old verified snapshot is not presented as a fresh recovery',async()=>{
 const s=structuredClone(fixtures.approved);s.recovered_history=true;const h=harness(s);await h.ready();assert.match(h.text('status'),/dữ liệu cũ/);assert.doesNotMatch(h.text('advice'),/Đã khôi phục thành công/);
});
await test('interrupted and unsaved state have readable errors, no retry',async()=>{
 for(const code of ['SESSION_INTERRUPTED','RECOVERY_REQUIRED','STATE_SAVE_FAILED']){const h=harness({...fixtures.normal,phase:'error',error:code});await h.ready();assert.doesNotMatch(h.text('status'),/Mã lỗi:/);assert.equal(h.requests.filter(r=>r.method==='POST').length,0);}
});
await test('lost connection locks restore and recovers even when saved state is unchanged',async()=>{
 const h=harness(fixtures.diff);await h.ready();h.nodes.confirmation.value=fixtures.diff.action.action_id;h.nodes.confirmation.oninput();assert.equal(h.nodes.restore.disabled,false);
 const fetch=h.context.fetch;h.context.fetch=async()=>{throw Error('offline')};await vm.runInContext('poll()',h.context);
 assert.equal(h.nodes.restore.disabled,true);assert.equal(h.nodes.direct.disabled,true);assert.equal(h.nodes.spinner.hidden,true);assert.match(h.text('status'),/Mất kết nối/);
 await h.click('restore');assert.equal(h.requests.filter(r=>r.method==='POST').length,0);
 h.context.fetch=fetch;await vm.runInContext('poll()',h.context);assert.doesNotMatch(h.text('status'),/Mất kết nối/);assert.equal(h.nodes.direct.disabled,false);assert.equal(h.nodes.confirmation.value,'');assert.equal(h.nodes.restore.disabled,true);
});
await test('slow polling has one owner and never overlaps state reads',async()=>{
 const h=harness();await h.ready();const fetch=h.context.fetch;let release,reads=0;
 h.context.fetch=async(...args)=>{reads++;await new Promise(resolve=>{release=resolve});return fetch(...args)};
 const first=vm.runInContext('poll()',h.context);await vm.runInContext('poll()',h.context);assert.equal(reads,1);release();await first;
});
await test('hung state request times out, retains evidence and releases polling owner',async()=>{
 const h=harness(fixtures.error);await h.ready();const fetch=h.context.fetch;
 h.context.fetch=async(url,init)=>new Promise((resolve,reject)=>init.signal.addEventListener('abort',()=>reject(Error('timeout')),{once:true}));
 const pending=vm.runInContext('poll()',h.context);assert.equal(h.pendingTimers(),1);h.expireRequests();await pending;
 assert.equal(h.pendingTimers(),0);assert.equal(h.nodes.direct.disabled,true);assert.match(h.text('location'),/dòng 4/);
 h.context.fetch=fetch;await vm.runInContext('poll()',h.context);assert.equal(h.nodes.direct.disabled,false);assert.equal(h.pendingTimers(),0);
});
await test('unconfirmed restore is never replayed after connection recovers',async()=>{
 const h=harness(fixtures.diff);await h.ready();h.nodes.confirmation.value=fixtures.diff.action.action_id;h.nodes.confirmation.oninput();const fetch=h.context.fetch;
 h.context.fetch=async(url,init)=>{if(init.method==='POST'){await fetch(url,init);throw Error('response lost after dispatch')}return fetch(url,init)};
 await h.click('restore');await h.ready();assert.equal(h.requests.filter(r=>r.method==='POST').length,1);assert.equal(h.nodes.restore.disabled,true);assert.match(h.text('status'),/có thể đã được nhận/);
 h.context.fetch=fetch;await vm.runInContext('poll()',h.context);assert.equal(h.nodes.confirmation.value,'');assert.equal(h.nodes.restore.disabled,true);assert.equal(h.requests.filter(r=>r.method==='POST').length,1);
});
await test('connection loss also locks system, records and VM operations',async()=>{
 const responses=hubResponses();responses['/api/system/history']=[{id:'a'.repeat(32),at:'2026-12-12T10:00:00Z',target:'laptop',tools:['disk_usage']}];
 const h=harness(fixtures.normal,{responses});await h.ready();await h.click('tab-system');await h.ready();await h.click('tab-records');await h.ready();assert.equal(h.nodes['record-save'].disabled,false);
 h.context.fetch=async()=>{throw Error('offline')};await vm.runInContext('poll()',h.context);
 for(const id of ['system-run','system-stop','record-save','record-compare','vm-open','vm-refresh','vm-verify'])assert.equal(h.nodes[id].disabled,true,id);
 await h.click('record-save');await h.click('vm-open');await h.click('system-run');assert.equal(h.requests.filter(r=>r.method==='POST').length,0);
});
await test('new server token requires explicit page reload and never renews approval',async()=>{
 const h=harness(fixtures.diff);await h.ready();h.nodes.confirmation.value=fixtures.diff.action.action_id;
 h.context.fetch=async()=>({ok:false,json:async()=>({error:'TOKEN_REQUIRED'})});await vm.runInContext('poll()',h.context);
 assert.match(h.text('status'),/Tải lại trang/);assert.equal(h.nodes.restore.disabled,true);assert.equal(h.nodes.confirmation.value,'');assert.equal(h.requests.filter(r=>r.method==='POST').length,0);
});
await test('change monitor hides absent data and never invents editor identity',async()=>{
 const h=harness(fixtures.normal);await h.ready();assert.equal(h.nodes['changes-panel'].hidden,true);
 const next=structuredClone(fixtures.normal);next.config_changes={status:'watching',coverage:'STARTS_WITH_APPLICATION',events:[],diagnosis_link:null};h.render(next);
 assert.equal(h.nodes['changes-panel'].hidden,false);assert.match(h.text('changes-summary'),/chưa quan sát/);assert.match(h.text('changes-scope'),/Không xác định user\/PID/);assert.equal(h.requests.filter(r=>r.method==='POST').length,0);
});
await test('change history uses text nodes, same-hash link and honest coverage',async()=>{
 const next=structuredClone(fixtures.error);next.config_changes={status:'watching',coverage:'EVENTS_LOST',events:[{change_id:'chg-test',observed_at:'2026-12-19T12:00:00Z',kind:'content_changed',actor:null,diff:'-old\n+<script>not executable</script>',before_sha256:'a',after_sha256:'b',diff_truncated:false}],diagnosis_link:{change_id:'chg-test',file:'<demo>/conf/nginx.conf',line:2,log_matched:true,config_evidence_ids:['config-id'],log_evidence_ids:['log-id']}};
 const h=harness(next);await h.ready();assert.match(h.text('changes-summary'),/Người sửa: chưa xác định/);assert.match(h.text('changes-link'),/dòng 2/);assert.match(h.text('changes-scope'),/bị tràn/);assert.match(h.text('changes-history'),/<script>not executable<\/script>/);assert.match(h.text('changes-history'),/config-id/);assert.equal(h.nodes.restore.disabled,true);
});
await test('unavailable monitor does not claim no changes or block diagnostics',async()=>{
 const next=structuredClone(fixtures.normal);next.config_changes={status:'unavailable',coverage:'READ_GAP',events:[],diagnosis_link:null};const h=harness(next);await h.ready();assert.match(h.text('changes-summary'),/chưa khả dụng/);assert.equal(h.nodes.direct.disabled,false);assert.match(h.text('changes-scope'),/không đầy đủ/);
});
console.log(count+' frontend checks PASS; fake HTTP/DOM only, no real actions.');
})().catch(error=>{console.error(error);process.exitCode=1;});
