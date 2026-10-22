// 真实页面脚本配合内存HTTP/DOM替身，验证保存失败、并发编辑和确认的用户行为。
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(path.resolve(__dirname,'../../web/career_workspace.html'),'utf8');
const script=source.match(/<script>([\s\S]*?)<\/script>/)[1];
function element() {
  return {children:[],value:'',textContent:'',hidden:false,disabled:false,checked:false,open:false,
    classList:{toggle(){}},append(...items){this.children.push(...items);},
    replaceChildren(...items){this.children=[...items];},setAttribute(){},removeAttribute(){},
    querySelectorAll(){return [];},showModal(){this.open=true;},close(){this.open=false;},reset(){}};
}
function ok(data) {return {ok:true,status:200,json:async()=>structuredClone(data)};}
const body={title:'虚构简历',text:'虚构初始文字',segments:[],structured_json:'',metadata:{company:'',city:'',direction:'',source:'',checked_on:null,deadline:null}};
async function mount(save, scenario={}) {
  const nodes=Object.fromEntries([...source.matchAll(/id="([^"]+)"/g)].map(match=>[match[1],element()])),timers=new Map(),events={},requests=[];
  let next=0,versionCount=0;
  const data={document:{id:'doc-a',profile_id:'profile-a',kind:'resume'},draft:{revision:0,body:structuredClone(body)},versions:[]};
  const fetch=async(url,options)=>{
    if(scenario.fetch){const response=await scenario.fetch(url,options);if(response)return response;}
    const value=options.body?JSON.parse(options.body):undefined;
    requests.push({url,value});
    if(url.endsWith('/chat-config')) return ok({mode:'disabled',real_model_enabled:false});
    if(url.endsWith('/conversation-list')) return ok({conversations:[]});
    if(url.endsWith('/profiles')) return ok({profiles:[{id:'profile-a',label:'虚构档案A'},{id:'profile-b',label:'虚构档案B'}]});
    if(url.endsWith('/overview')) {
      if(scenario.overviewFailFor===value.profile_id) throw new TypeError('synthetic offline read');
      return ok({documents:value.profile_id==='profile-a'?[{id:'doc-a',kind:'resume',title:body.title,metadata:body.metadata,version_count:versionCount}]:[]});
    }
    if(url.endsWith('/document')) return ok(data);
    if(url.endsWith('/drafts')) {
      const result=await save(value);
      if(result.ok) {const saved=await result.json();data.draft={revision:saved.revision,body:structuredClone(value.body)};}
      return result;
    }
    if(url.endsWith('/versions')) {versionCount++;return ok({number:versionCount,analysis_ready:false,saved:true});}
    throw new Error('unexpected fixture request');
  };
  const context=vm.createContext({document:{getElementById:id=>(nodes[id]??=element()),createElement:element,querySelectorAll:()=>[]},
    window:{addEventListener:(name,fn)=>{events[name]=fn;}},fetch,AbortController,TextEncoder,TypeError,performance:{now:()=>scenario.clock?.()??0},crypto:{randomUUID:()=>String(++next).padStart(32,'0')},
    matchMedia:()=>({matches:false}),setTimeout:(fn,delay)=>{const id=++next;timers.set(id,{fn,delay});return id;},clearTimeout:id=>timers.delete(id)});
  await vm.runInContext(script,context);
  async function settle(){for(let i=0;i<25;i++)await Promise.resolve();}
  await settle();
  await vm.runInContext("loadDocument('doc-a')",context);
  return {nodes,requests,timers,context,settle,edit(text){nodes['draft-text'].value=text;nodes['draft-text'].oninput();},
    save:()=>nodes['save-now'].onclick(),leave(){const event={prevented:false,preventDefault(){this.prevented=true;}};events.beforeunload(event);return event;},
    flush:()=>vm.runInContext('flush()',context)};
}

test('一秒自动保存当前编辑，并核对返回修订号后才显示成功',async()=>{
  const view=await mount(async request=>ok({document_id:request.document_id,revision:request.revision+1,saved:true}));
  view.edit('虚构修改文字');
  assert.equal(view.leave().prevented,true);
  const timer=[...view.timers.values()].find(x=>x.delay===1000);
  assert.ok(timer);
  timer.fn();await view.settle();
  const writes=view.requests.filter(r=>r.url.endsWith('/drafts'));
  assert.equal(writes.length,1);assert.equal(writes[0].value.body.text,'虚构修改文字');
  assert.match(view.nodes['save-status'].textContent,/已保存至本机/);
  assert.equal(view.leave().prevented,false);
});

test('网络失败保留编辑并使用同一标识重试，不因不确定结果改发新写入',async()=>{
  let calls=0;
  const view=await mount(async request=>{if(++calls===1)throw new TypeError('offline');return ok({document_id:request.document_id,revision:request.revision+1,saved:true});});
  view.edit('离线仍须保留的虚构文字');
  assert.equal(await view.flush(),false);
  assert.match(view.nodes['save-status'].textContent,/保存失败/);
  assert.equal(view.nodes['draft-text'].value,'离线仍须保留的虚构文字');
  assert.equal(view.leave().prevented,true);
  assert.equal(await view.flush(),true);
  const writes=view.requests.filter(r=>r.url.endsWith('/drafts'));
  assert.deepEqual(writes[0].value,writes[1].value);
  assert.match(view.nodes.notice.textContent,/已保存至本机/);
});

test('保存途中再次编辑，旧响应不能把新文字错误标成已保存',async()=>{
  let release;
  const view=await mount(async request=>{if(request.revision===0)await new Promise(resolve=>{release=resolve;});return ok({document_id:request.document_id,revision:request.revision+1,saved:true});});
  view.edit('虚构第一稿');const running=view.flush();await view.settle();
  view.edit('虚构第二稿');release();await running;
  const writes=view.requests.filter(r=>r.url.endsWith('/drafts'));
  assert.deepEqual(writes.map(r=>[r.value.revision,r.value.body.text]),[[0,'虚构第一稿'],[1,'虚构第二稿']]);
  assert.match(view.nodes['save-status'].textContent,/修订 2/);
});

test('冲突时阻止切换档案，当前编辑和原档案不被覆盖',async()=>{
  const view=await mount(async()=>({ok:false,status:409,json:async()=>({detail:'草稿已在其他页面更新。'})}));
  view.edit('本页虚构编辑');view.nodes.profile.value='profile-b';await view.nodes.profile.onchange({target:{value:'profile-b'}});
  assert.equal(view.nodes.profile.value,'profile-a');
  assert.equal(view.nodes['draft-text'].value,'本页虚构编辑');
  assert.match(view.nodes.notice.textContent,/另存当前编辑/);
  assert.equal(view.requests.filter(r=>r.url.endsWith('/overview')&&r.value.profile_id==='profile-b').length,0);
});

test('保存响应串台或不完整时不宣布已保存',async()=>{
  const view=await mount(async()=>ok({document_id:'other-document',revision:1,saved:true}));
  view.edit('虚构编辑');assert.equal(await view.flush(),false);
  assert.match(view.nodes['save-status'].textContent,/保存失败/);
  assert.equal(view.leave().prevented,true);
});

test('保存未成功时不能打开版本确认或发起确认请求',async()=>{
  const view=await mount(async()=>({ok:false,status:503,json:async()=>({detail:'存储不可用。'})}));
  view.edit('虚构未保存版本');await view.nodes['confirm-version'].onclick();
  assert.equal(view.nodes['version-dialog'].open,false);
  assert.equal(view.requests.filter(r=>r.url.endsWith('/versions')).length,0);
});

test('确定的校验拒绝后修正内容，可保存新编辑而不反复重发错误内容',async()=>{
  const view=await mount(async request=>request.body.title===''?{ok:false,status:422,json:async()=>({detail:'标题不能为空。'})}:ok({document_id:request.document_id,revision:request.revision+1,saved:true}));
  view.nodes['doc-title'].value='';view.nodes['doc-title'].oninput();
  assert.equal(await view.flush(),false);
  view.nodes['doc-title'].value='虚构修正标题';view.nodes['doc-title'].oninput();
  assert.equal(await view.flush(),true);
  assert.equal(view.requests.filter(r=>r.url.endsWith('/drafts')).at(-1).value.body.title,'虚构修正标题');
});

test('新档案读取失败不会把旧编辑器挂到新档案名下',async()=>{
  const view=await mount(async request=>ok({document_id:request.document_id,revision:request.revision+1,saved:true}),{overviewFailFor:'profile-b'});
  view.nodes.profile.value='profile-b';await view.nodes.profile.onchange({target:{value:'profile-b'}});
  assert.equal(view.nodes.profile.value,'profile-a');
  assert.equal(view.nodes['draft-text'].value,'虚构初始文字');
  view.edit('读取失败后仍属于A的虚构编辑');await view.flush();
  assert.equal(view.requests.filter(r=>r.url.endsWith('/drafts')).at(-1).value.profile_id,'profile-a');
});

function extractionResult(text='虚构提取文字') {return ok({saved:false,target:{profile_id:'profile-a',document_id:'doc-a',revision:0},segments:[{location:'段落1',text}],warnings:[]});}
const saved=request=>ok({document_id:request.document_id,revision:request.revision+1,saved:true});
test('提取只预览，采用才保存，并保留人工结构化JSON',async()=>{
 const view=await mount(saved,{fetch:async url=>url.endsWith('/extract')?extractionResult():null});
 view.nodes['import-file'].files=[{name:'fixture.txt',size:30}];
 view.nodes['structured-json'].value='手工结构化内容';
 await view.nodes['extract-file'].onclick();
 assert.equal(view.nodes['extract-dialog'].open,true);assert.equal(view.nodes['draft-text'].value,'虚构初始文字');
 assert.equal(view.requests.filter(r=>r.url.endsWith('/drafts')).length,0);
 view.nodes['extract-preview'].value='校对后的虚构文字';await view.nodes['extract-adopt'].onclick();
 const write=view.requests.find(r=>r.url.endsWith('/drafts')).value;
 assert.equal(write.body.text,'校对后的虚构文字');assert.equal(write.body.structured_json,'手工结构化内容');assert.equal(write.body.segments[0].location,'段落1');
});
test('取消或编辑后到达的提取响应不覆盖当前草稿',async()=>{
 for(const cancel of [true,false]){
  let release;const view=await mount(saved,{fetch:async url=>url.endsWith('/extract')?new Promise(resolve=>{release=()=>resolve(extractionResult());}):null});
  view.nodes['import-file'].files=[{name:'fixture.txt',size:30}];const running=view.nodes['extract-file'].onclick();await view.settle();
  if(cancel)view.nodes['cancel-extract'].onclick();else view.edit('响应前的新文字');
  release();await running;
  assert.equal(view.nodes['extract-dialog'].open,false);
  assert.equal(view.nodes['draft-text'].value,cancel?'虚构初始文字':'响应前的新文字');
 }
});
test('超过草稿容量的预览禁止采用，不截断、不保存',async()=>{
 const view=await mount(saved,{fetch:async url=>url.endsWith('/extract')?extractionResult('字'.repeat(60001)):null});
 view.nodes['import-file'].files=[{name:'fixture.txt',size:180003}];await view.nodes['extract-file'].onclick();await view.nodes['extract-adopt'].onclick();
 assert.match(view.nodes['extract-error'].textContent,/超过草稿保存上限/);assert.equal(view.nodes['draft-text'].value,'虚构初始文字');
 assert.equal(view.requests.filter(r=>r.url.endsWith('/drafts')).length,0);
});
test('分析失败重试绑定原版本及操作，切换档案后晚响应不显示到新档案',async()=>{
 let calls=0,release;const writes=[];
 const view=await mount(saved,{fetch:async(url,options)=>{
  if(url.endsWith('/analyses')){writes.push(JSON.parse(options.body));if(++calls===1)throw new TypeError('offline');return new Promise(resolve=>{release=()=>resolve(ok({saved:true,status:'completed',analysis_id:'run-a'}));});}
  return null;
 }});
 vm.runInContext("view='chat';analysisCommand={profile_id:'profile-a',resume_version_id:'resume-v1',job_version_ids:['job-v1'],data_kind:'synthetic_private_test',analysis_confirmed:true,operation_id:'same-operation'}",view.context);
 await view.nodes['analysis-submit'].onclick();
 assert.match(view.nodes['analysis-error'].textContent,/未响应|中断/);
 const running=view.nodes['analysis-submit'].onclick();await view.settle();
 vm.runInContext("profileId='profile-b'",view.context);release();await running;
 assert.deepEqual(writes[0],writes[1]);assert.equal(view.nodes['analysis-result'].children.length,0);
 assert.equal(view.requests.filter(r=>r.url.endsWith('/analysis')).length,0);
});

function conversationFixture(id='conversation-a') {return {conversation_id:id,mode:'fixture',context:{rule_context:{snapshots:[]},reports:[]},messages:[],runs:[],proposals:[],historical_inputs:false};}
test('聊天预览不发送消息，明确确认后才使用预览ID发送',async()=>{
 const calls=[];
 const view=await mount(saved,{fetch:async(url,options)=>{
  const request=options.body?JSON.parse(options.body):null;
  if(url.endsWith('/chat-preview')){calls.push('preview');return ok({preview_id:'preview-a',mode:'fixture',notice:'本机替身，无外发',payload:{question:request.text}});}
  if(url.endsWith('/chat-send')){calls.push('send');return ok({saved:true,run_id:'run-a'});}
  if(url.endsWith('/conversation'))return ok(conversationFixture());
  return null;
 }});
 vm.runInContext("view='chat';conversationOwner='profile-a';conversation="+JSON.stringify(conversationFixture()),view.context);
 view.nodes['chat-question'].value='虚构问题';await view.nodes['chat-preview-button'].onclick();
 assert.deepEqual(calls,['preview']);assert.equal(view.nodes['chat-dialog'].open,true);assert.match(view.nodes['chat-payload'].textContent,/虚构问题/);
 await view.nodes['chat-send-submit'].onclick();assert.deepEqual(calls,['preview','send']);assert.equal(view.nodes['chat-question'].value,'');
});
test('未发送预览关闭后可修改问题重新预览，旧预览不会被误发',async()=>{
 const questions=[];const view=await mount(saved,{fetch:async(url,options)=>{
  if(url.endsWith('/chat-preview')){const value=JSON.parse(options.body);questions.push(value.text);return ok({preview_id:'preview-'+questions.length,notice:'替身',payload:{question:value.text}});}return null;
 }});
 vm.runInContext("view='chat';conversationOwner='profile-a';conversation="+JSON.stringify(conversationFixture()),view.context);
 view.nodes['chat-question'].value='问题一';await view.nodes['chat-preview-button'].onclick();view.nodes['chat-preview-close'].onclick();
 view.nodes['chat-question'].value='问题二';await view.nodes['chat-preview-button'].onclick();
 assert.deepEqual(questions,['问题一','问题二']);assert.match(view.nodes['chat-payload'].textContent,/问题二/);
});
test('旧会话读取晚于档案切换时不展示其消息',async()=>{
 let release;const view=await mount(saved,{fetch:async url=>url.endsWith('/conversation')?new Promise(resolve=>{release=()=>resolve(ok(conversationFixture()));}):null});
 vm.runInContext("view='chat'",view.context);
 const running=vm.runInContext("openConversation('conversation-a')",view.context);await view.settle();vm.runInContext("profileId='profile-b'",view.context);release();await running;
 assert.equal(view.nodes['conversation-editor'].hidden,true);assert.equal(vm.runInContext('conversation',view.context),null);
});
test('聊天发送断连后重试原操作，晚响应不刷新新档案会话',async()=>{
 let release,calls=[];
 const view=await mount(saved,{fetch:async(url,options)=>{
  if(url.endsWith('/chat-send')){calls.push(JSON.parse(options.body));if(calls.length===1)throw new TypeError('offline');return new Promise(resolve=>{release=()=>resolve(ok({saved:true,run_id:'run-a'}));});}return null;
 }});
 vm.runInContext("view='chat';conversationOwner='profile-a';conversation="+JSON.stringify(conversationFixture())+";chatSendCommand={profile_id:'profile-a',conversation_id:'conversation-a',preview_id:'preview-a',confirmed:true,operation_id:'same-op'}",view.context);
 await view.nodes['chat-send-submit'].onclick();assert.match(view.nodes['chat-send-error'].textContent,/中断|未响应/);
 const running=view.nodes['chat-send-submit'].onclick();await view.settle();vm.runInContext("profileId='profile-b';conversation="+JSON.stringify(conversationFixture('conversation-b')),view.context);release();await running;
 assert.deepEqual(calls[0],calls[1]);assert.equal(vm.runInContext('conversation.conversation_id',view.context),'conversation-b');
});

test('发送预览的晚响应不能把原档案内容显示为新会话预览',async()=>{
 let release;const view=await mount(saved,{fetch:async(url,options)=>url.endsWith('/chat-preview')?new Promise(resolve=>{release=()=>resolve(ok({preview_id:'preview-a',notice:'A的预览',payload:{question:JSON.parse(options.body).text}}));}):null});
 vm.runInContext("view='chat';conversationOwner='profile-a';conversation="+JSON.stringify(conversationFixture()),view.context);
 view.nodes['chat-question'].value='A的虚构问题';const running=view.nodes['chat-preview-button'].onclick();await view.settle();
 vm.runInContext("clearConversation();profileId='profile-b';conversationOwner='profile-b';conversation="+JSON.stringify(conversationFixture('conversation-b')),view.context);
 release();await running;
 assert.equal(view.nodes['chat-dialog'].open,false);assert.equal(vm.runInContext('chatSendCommand',view.context),null);
 assert.equal(view.nodes['chat-payload'].textContent,'');
});

test('岗位状态必须明确确认，断连重试保持原操作且不刷新新档案',async()=>{
 const writes=[];let release;
 const view=await mount(saved,{fetch:async(url,options)=>{
  if(url.endsWith('/job-state')){writes.push(JSON.parse(options.body));if(writes.length===1)throw new TypeError('offline');return new Promise(resolve=>{release=()=>resolve(ok({saved:true,revision:1}));});}return null;
 }});
 vm.runInContext("view='actions';presentWorkflow('job-state',{profile_id:'profile-a',document_id:'job-a',revision:0,availability:'open',application_status:'已投递',confirmed:true,operation_id:'fixed-op'},'确认投递',{原状态:'未投递',新状态:'已投递'})",view.context);
 assert.equal(writes.length,0);assert.equal(view.nodes['workflow-dialog'].open,true);
 await view.nodes['workflow-submit'].onclick();assert.match(view.nodes['workflow-error'].textContent,/中断|未响应/);
 const running=view.nodes['workflow-submit'].onclick();await view.settle();vm.runInContext("profileId='profile-b'",view.context);release();await running;
 assert.deepEqual(writes[0],writes[1]);assert.equal(view.requests.filter(r=>r.url.endsWith('/jobs')).length,0);
});

function gapFixture(){return {preview_id:'gap-preview',items:[{key:'verify:python',title:'核对Python',detail:'人工核对来源',job_version_ids:['v-a','v-b'],job_titles:['岗位A · V1','岗位B · V1'],existing_action_id:null},{key:'collect:sql',title:'补充SQL',detail:'人工补充来源',job_version_ids:['v-a'],job_titles:['岗位A · V1'],existing_action_id:null}]};}
test('共享行动预览只保存预览，确认只写入勾选的编辑内容',async()=>{
 const writes=[];const view=await mount(saved,{fetch:async(url,options)=>{
  if(url.endsWith('/task-preview'))return ok(gapFixture());if(url.endsWith('/task-confirm')){writes.push(JSON.parse(options.body));return ok({saved:true,action_ids:['task-a']});}return null;
 }});
 vm.runInContext("view='compare';comparisonCurrent={id:'comparison-a'}",view.context);await vm.runInContext("previewGapTasks('comparison-a')",view.context);
 assert.equal(writes.length,0);vm.runInContext("gapRows[0].title.value='编辑后的共同任务';gapRows[1].check.checked=false",view.context);await view.nodes['gap-submit'].onclick();
 assert.equal(writes.length,1);assert.equal(writes[0].items.length,1);assert.equal(writes[0].items[0].key,'verify:python');assert.equal(writes[0].items[0].title,'编辑后的共同任务');
 assert.equal(writes[0].items[0].job_version_ids,undefined);assert.match(view.nodes.notice.textContent,/共享行动已保存/);
});
test('共享行动保存结果不确定时冻结原勾选，重试不改写新编辑',async()=>{
 const writes=[];const view=await mount(saved,{fetch:async(url,options)=>{
  if(url.endsWith('/task-preview'))return ok(gapFixture());if(url.endsWith('/task-confirm')){writes.push(JSON.parse(options.body));if(writes.length===1)throw new TypeError('offline');return ok({saved:true,action_ids:['task-a']});}return null;
 }});
 vm.runInContext("view='compare';comparisonCurrent={id:'comparison-a'}",view.context);await vm.runInContext("previewGapTasks('comparison-a')",view.context);await view.nodes['gap-submit'].onclick();
 assert.equal(vm.runInContext('gapRows[0].title.disabled',view.context),true);vm.runInContext("gapRows[0].title.value='后来的编辑'",view.context);await view.nodes['gap-submit'].onclick();assert.deepEqual(writes[0],writes[1]);
});
test('比较页面旧档案读取晚到时不回填偏好或历史',async()=>{
 let release;const view=await mount(saved,{fetch:async url=>{
  if(url.endsWith('/preferences'))return new Promise(resolve=>{release=()=>resolve(ok({revision:7,body:{directions:['A的方向'],cities:['A的地点']}}));});
  if(url.endsWith('/analysis-history'))return ok({analyses:[]});if(url.endsWith('/comparison-list'))return ok({comparisons:[]});return null;
 }});
 vm.runInContext("view='compare'",view.context);const running=vm.runInContext('loadPriority()',view.context);await view.settle();vm.runInContext("profileId='profile-b'",view.context);release();await running;
 assert.equal(view.nodes['preferred-cities'].value,'');assert.equal(view.nodes['priority-history'].children.length,0);
});

test('共享行动确定校验拒绝后可保留并修正编辑，减少选项重试',async()=>{
 const writes=[];const view=await mount(saved,{fetch:async(url,options)=>{
  if(url.endsWith('/task-preview'))return ok(gapFixture());if(url.endsWith('/task-confirm')){writes.push(JSON.parse(options.body));if(writes.length===1)return {ok:false,status:422,json:async()=>({detail:'请修正标题。'})};return ok({saved:true,action_ids:['task-a']});}return null;
 }});
 vm.runInContext("view='compare';comparisonCurrent={id:'comparison-a'}",view.context);await vm.runInContext("previewGapTasks('comparison-a')",view.context);
 vm.runInContext("gapRows[0].title.value=''",view.context);await view.nodes['gap-submit'].onclick();assert.equal(vm.runInContext('gapRows[0].title.disabled',view.context),false);
 vm.runInContext("gapRows[0].title.value='修正后的标题';gapRows[1].check.checked=false",view.context);await view.nodes['gap-submit'].onclick();
 assert.equal(writes[1].items.length,1);assert.equal(writes[1].items[0].title,'修正后的标题');assert.notEqual(writes[0].operation_id,writes[1].operation_id);
});


function timingRecord(overrides={}) {return {id:'timer-a',profile_id:'profile-a',mode:'countdown',status:'running',duration_ms:10000,elapsed_ms:2000,started_ms:98000,deadline_ms:108000,created_ms:98000,updated_ms:98000,ended_ms:null,revision:0,notified:0,...overrides};}
function timingState(active=null,history=[]) {return {active,history,server_now_ms:100000};}

test('计时投影根据实际经过时间，后台回调不逐秒累计，暂停不增加',async()=>{
 let clock=0;let active=timingRecord();const view=await mount(saved,{clock:()=>clock,fetch:async url=>url.endsWith('/timers')?ok(timingState(active)):null});
 vm.runInContext("view='tools'",view.context);await vm.runInContext('loadTimers()',view.context);
 assert.equal(view.nodes['timer-clock'].textContent,'00:08');clock=4500;vm.runInContext('renderTimer()',view.context);assert.equal(view.nodes['timer-clock'].textContent,'00:04');
 active=timingRecord({status:'paused',elapsed_ms:6500,deadline_ms:null,started_ms:null});await vm.runInContext('loadTimers()',view.context);clock=99000;vm.runInContext('renderTimer()',view.context);assert.equal(view.nodes['timer-clock'].textContent,'00:04');
 assert.equal(view.nodes['timer-resume'].hidden,false);assert.equal(view.nodes['timer-pause'].hidden,true);
});

test('计时写入失败冻结原命令，重试不读取后来编辑的时长',async()=>{
 let calls=0,active=null;const writes=[];const view=await mount(saved,{fetch:async(url,options)=>{
  if(url.endsWith('/timers'))return ok(timingState(active));if(url.endsWith('/timer-start')){writes.push(JSON.parse(options.body));if(++calls===1)throw new TypeError('fixture offline');active=timingRecord();return ok({saved:true,timer:active});}return null;
 }});
 vm.runInContext("view='tools'",view.context);await vm.runInContext('loadTimers()',view.context);view.nodes['timer-mode'].value='countdown';view.nodes['timer-duration'].value='10';await view.nodes['timer-start'].onclick();
 assert.equal(view.nodes['timer-retry'].hidden,false);assert.match(view.nodes['timer-message'].textContent,/结果待核对/);assert.equal(view.nodes['timer-start'].disabled,true);
 view.nodes['timer-duration'].value='30';await view.nodes['timer-retry'].onclick();assert.deepEqual(writes[0],writes[1]);assert.equal(writes[1].duration_seconds,10);assert.equal(view.nodes['timer-retry'].hidden,true);assert.equal(view.nodes['timer-pause'].hidden,false);
});

test('计时写入晚响应不回填另一档案，原档案命令按归属结束',async()=>{
 let release;const view=await mount(saved,{fetch:async(url)=>{
  if(url.endsWith('/timers'))return ok(timingState());if(url.endsWith('/timer-start'))return new Promise(resolve=>{release=()=>resolve(ok({saved:true,timer:timingRecord()}));});return null;
 }});
 vm.runInContext("view='tools'",view.context);await vm.runInContext('loadTimers()',view.context);view.nodes['timer-mode'].value='focus';const running=view.nodes['timer-start'].onclick();await view.settle();
 vm.runInContext("profileId='profile-b'",view.context);await vm.runInContext('loadTimers()',view.context);const before=view.nodes['timer-state'].textContent;release();await running;
 assert.equal(view.nodes['timer-state'].textContent,before);assert.match(before,/暂无活动/);assert.equal(vm.runInContext("timerCommands.has('profile-a')",view.context),false);
});

test('到期记录领取一次页面提醒，重读不重复或自动开始下一轮',async()=>{
 let notified=false,claims=0;const view=await mount(saved,{fetch:async url=>{
  if(url.endsWith('/timers'))return ok(timingState(null,[timingRecord({status:'completed',elapsed_ms:10000,ended_ms:108000,notified:notified?1:0})]));
  if(url.endsWith('/timer-notify')){claims++;const claimed=!notified;notified=true;return ok({claimed,timer_id:'timer-a'});}return null;
 }});
 vm.runInContext("view='tools'",view.context);await vm.runInContext('loadTimers()',view.context);assert.match(view.nodes['timer-alert'].textContent,/已到期/);view.nodes['timer-alert'].textContent='';
 await vm.runInContext('loadTimers()',view.context);assert.equal(claims,1);assert.equal(view.nodes['timer-alert'].textContent,'');assert.equal(view.nodes['timer-start'].disabled,false);assert.equal(view.requests.filter(r=>r.url.endsWith('/timer-start')).length,0);
});

test('旧档案计时读取晚到不覆盖新档案，当前刷新恢复失败状态',async()=>{
 let release;const view=await mount(saved,{fetch:async(url,options)=>{
  if(url.endsWith('/timers')){if(JSON.parse(options.body).profile_id==='profile-a')return new Promise(resolve=>{release=()=>resolve(ok(timingState(timingRecord())));});return ok(timingState());}return null;
 }});
 vm.runInContext("view='tools'",view.context);const running=vm.runInContext('loadTimers()',view.context);await view.settle();vm.runInContext("profileId='profile-b'",view.context);await vm.runInContext('loadTimers()',view.context);release();await running;
 assert.match(view.nodes['timer-state'].textContent,/暂无活动/);assert.equal(view.nodes['timer-history'].children.length,1);
});

test('计时状态冲突重新读取而不使用旧修订继续写入',async()=>{
 let reads=0;const writes=[];const view=await mount(saved,{fetch:async(url,options)=>{
  if(url.endsWith('/timers'))return ok(timingState(timingRecord({status:++reads>1?'paused':'running',revision:reads>1?1:0})));
  if(url.endsWith('/timer-control')){writes.push(JSON.parse(options.body));return {ok:false,status:409,json:async()=>({detail:'计时已在其他页面更新。'})};}return null;
 }});
 vm.runInContext("view='tools'",view.context);await vm.runInContext('loadTimers()',view.context);await view.nodes['timer-pause'].onclick();assert.equal(writes[0].revision,0);assert.equal(view.nodes['timer-retry'].hidden,true);assert.equal(view.nodes['timer-resume'].hidden,false);assert.match(view.nodes['timer-message'].textContent,/其他页面更新/);
});
