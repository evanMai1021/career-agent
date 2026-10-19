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
    window:{addEventListener:(name,fn)=>{events[name]=fn;}},fetch,AbortController,TextEncoder,TypeError,crypto:{randomUUID:()=>String(++next).padStart(32,'0')},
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
