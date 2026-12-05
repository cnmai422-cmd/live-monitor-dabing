const $ = (s, root=document) => root.querySelector(s);
const $$ = (s, root=document) => [...root.querySelectorAll(s)];
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const platform = {douyin:'抖音',kuaishou:'快手',demo:'模拟测试'};
const statuses = {paused:'已暂停',waiting:'等待开播',checking:'检测中',recording:'录制中',error:'采集异常',login:'等待登录',starting:'准备录制',finished:'已完成',stopped:'已停止',interrupted:'上次异常中断'};
let state = {accounts:[],sessions:[],events:[],health:{}}, selectedSession=null, detailData=null, toastTimer, connected=false;
const pendingActions = new Set();
let accountsExpanded=false;
let metricKey="online", previewGeneration=0;
let sessionRequest=0, stoppingAll=false, libraryPage=0, libraryRequest=0;
const pendingMutations=new Set();
let depthEnabled=true;
try{depthEnabled=localStorage.getItem('live-desk-depth')!=='off'&&!matchMedia('(prefers-reduced-motion: reduce)').matches;}catch(_){}
function setDepth(enabled){depthEnabled=enabled;document.body.dataset.depth=enabled?'on':'off';$('#depth-toggle').setAttribute('aria-pressed',String(enabled));$('#depth-toggle').textContent=enabled?'◈ 3D 立体':'◇ 简洁模式';try{localStorage.setItem('live-desk-depth',enabled?'on':'off');}catch(_){}}
setDepth(depthEnabled);
$('#depth-toggle').onclick=()=>setDepth(!depthEnabled);
let focusMode=false;
try{focusMode=localStorage.getItem('live-desk-focus')==='on';}catch(_){}
function setFocus(enabled){focusMode=enabled;document.body.dataset.focus=enabled?'on':'off';$('#focus-toggle').setAttribute('aria-pressed',String(enabled));$('#focus-toggle').textContent=enabled?'▣ 退出专注':'▣ 专注录制';try{localStorage.setItem('live-desk-focus',enabled?'on':'off');}catch(_){}}
setFocus(focusMode);$('#focus-toggle').onclick=()=>setFocus(!focusMode);
const writeSamples=new Map();
const scene=$('.depth-scene'),rig=$('.scene-rig');let sceneFrame=0;
scene.addEventListener('pointermove',event=>{if(!depthEnabled||!matchMedia('(hover: hover)').matches)return;cancelAnimationFrame(sceneFrame);sceneFrame=requestAnimationFrame(()=>{const box=scene.getBoundingClientRect();rig.style.setProperty('--scene-x',(-5-(event.clientY-box.top-box.height/2)/box.height*12)+'deg');rig.style.setProperty('--scene-y',(-13+(event.clientX-box.left-box.width/2)/box.width*18)+'deg');});});
scene.addEventListener('pointerleave',()=>{cancelAnimationFrame(sceneFrame);rig.style.removeProperty('--scene-x');rig.style.removeProperty('--scene-y');});
// One delegated light/tilt interaction; no polling animations or extra timers.
let surfaceFrame=0,litSurface=null;
document.addEventListener('pointermove',event=>{
  if(!depthEnabled||!matchMedia('(hover: hover)').matches)return;
  const surface=event.target.closest('.summary,.pipeline-step,.live-card');
  if(litSurface&&litSurface!==surface){litSurface.style.removeProperty('--tilt-x');litSurface.style.removeProperty('--tilt-y');}
  litSurface=surface;if(!surface)return;
  cancelAnimationFrame(surfaceFrame);surfaceFrame=requestAnimationFrame(()=>{if(!surface.isConnected)return;const r=surface.getBoundingClientRect(),x=(event.clientX-r.left)/r.width,y=(event.clientY-r.top)/r.height;surface.style.setProperty('--light-x',`${x*100}%`);surface.style.setProperty('--light-y',`${y*100}%`);surface.style.setProperty('--tilt-x',`${(0.5-y)*4}deg`);surface.style.setProperty('--tilt-y',`${(x-0.5)*4}deg`);});
},{passive:true});
document.addEventListener('pointerout',event=>{if(!event.relatedTarget&&litSurface){litSurface.style.removeProperty('--tilt-x');litSurface.style.removeProperty('--tilt-y');litSurface=null;}});
$$('[data-pipeline]').forEach(button=>button.onclick=()=>{const stage=button.dataset.pipeline;if(stage==='service')view('settings');else if(stage==='archive')view('recordings');else if(stage==='chat')view('comments');else $('#zone-live').scrollIntoView({behavior:depthEnabled?'smooth':'auto',block:'start'});});
function renderPipeline(){
  const active=state.sessions.filter(s=>!s.ended),writing=active.filter(s=>s.bytes>0),chats=active.filter(s=>['collecting','waiting','demo'].includes(s.comment_status)),trouble=active.filter(s=>!s.demo&&!['collecting','waiting','disabled','off'].includes(s.comment_status));
  let rate=0,hasRate=false;
  for(const s of writing){const old=writeSamples.get(s.id);if(old&&state.now>old.at&&s.bytes>=old.bytes){rate+=(s.bytes-old.bytes)/(state.now-old.at);hasRate=true;}writeSamples.set(s.id,{at:state.now,bytes:s.bytes});}
  for(const id of writeSamples.keys()){if(!active.some(s=>s.id===id))writeSamples.delete(id);}
  const disk=$('#disk-status');disk.textContent=state.disk?`${(state.disk.free/1024**3).toFixed(1)} GB 可用`:'';disk.classList.toggle('low',Boolean(state.disk&&state.disk.free<5*1024**3));
  const stages={service:[connected?'本机后台已连接':'连接已断开',connected?'ready':'error'],video:[writing.length?`${writing.length} 场持续写入${hasRate?' · '+(rate/1024).toFixed(0)+' KB/s':''}`:active.length?'正在准备首帧':'待命 · 等待开播',writing.length?'ready':'idle'],chat:[chats.length?`${chats.length} 场消息已接通`:trouble.length?`${trouble.length} 场正在重连`:'待命 · 暂无消息',trouble.length?'warning':chats.length?'ready':'idle'],archive:[`${state.sessions.filter(s=>s.ended).length} 场近期归档 · 打开素材库`,'ready']};
  for(const [stage,[text,tone]]of Object.entries(stages)){const node=$('#pipeline-'+stage);node.textContent=connected?text:stage==='service'?text:'等待重新连接';node.closest('button').dataset.tone=connected?tone:'idle';}
  document.body.dataset.recording=String(connected&&writing.length>0);
  const health=$('#capture-health');health.classList.toggle('hidden',!connected||!trouble.length);health.textContent=trouble.length?`${trouble.map(s=>s.name).join('、')}：${writing.length?'录像正在独立保存':'正在等待画面首帧'}，弹幕连接尚未成功；可在“评论与数据”查看原因。`:'';
}
const fmt = n => n == null ? '—' : Number(n).toLocaleString('zh-CN');
const dt = t => t ? new Date(t*1000).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}) : '—';
const clock = t => new Date(t*1000).toLocaleTimeString('zh-CN',{hour12:false});
const bytes = n => n>=1024**3 ? [(n/1024**3).toFixed(2),'GB'] : [(n/1024**2).toFixed(1),'MB'];
const stamp = ms => ms == null ? '等待首帧' : [Math.floor(ms/3600000),Math.floor(ms/60000)%60,Math.floor(ms/1000)%60].map(n=>String(n).padStart(2,'0')).join(':');
const badge = status => `<span class="status ${esc(status)}">${esc(statuses[status] || status)}</span>`;
const duration = s => stamp(Math.max(0, ((s.ended || state.now || Date.now()/1000) - (s.media_started || s.started))*1000));
const currentSession = id => state.sessions.find(s=>s.account_id===id && !s.ended);
function commentInfo(s){
  if(!s)return '';
  const labels={rate_limited:'平台限流 · 等待重试',auth_required:'需要登录或安全验证',disabled:'直播间未开放弹幕',off:'未启用弹幕采集',connecting:'弹幕连接中',waiting:'已连接 · 等待新弹幕',collecting:'弹幕采集中',error:'弹幕连接异常 · 自动重试',demo:'模拟弹幕'};
  const ended=s.ended&&['connecting','waiting','collecting'].includes(s.comment_status);
  return `<span class="comment-state ${esc(s.comment_status||'unknown')}" title="${esc((s.comment_detail||'暂未确认评论采集状态')+(s.comment_retry_at&&!s.ended?' · 下次重试 '+clock(s.comment_retry_at):''))}">${esc(ended?(s.comment_count?'本场评论已归档':'本场未采集到弹幕'):labels[s.comment_status]||'评论状态待确认')}</span>`;
}
function toast(message){$('#toast').textContent=message;$('#toast').classList.remove('hidden');clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#toast').classList.add('hidden'),5000);}
async function api(path, data){
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),data===undefined?10000:30000);
  const request=(async()=>{try{const response=await fetch(path,data === undefined ? {signal:controller.signal} : {method:'POST',signal:controller.signal,headers:{'Content-Type':'application/json','X-CSRF-Token':$('meta[name=csrf-token]').content},body:JSON.stringify(data)});const result=await response.json();if(!response.ok)throw new Error(result.error || '操作失败');return result;}catch(error){if(error.name==='AbortError')throw new Error('后台响应超时，请检查连接后重试');throw error;}finally{clearTimeout(timer);}})();
  if(data!==undefined)pendingMutations.add(request);
  try{return await request;}finally{pendingMutations.delete(request);}
}
async function stopAllMonitoring(){
  if(stoppingAll)return;
  stoppingAll=true;$('#stop-all').disabled=true;$('#stop-all').textContent='正在停止…';accounts();
  try{await Promise.allSettled([...pendingMutations]);await api('/api/monitoring/pause-all',{});toast('全部监控已关闭，正在保存进行中的录像');await refresh();}
  catch(error){toast('停止失败：'+error.message);}finally{stoppingAll=false;$('#stop-all').textContent='Ⅱ 停止全部';renderWorkspaceStatus();accounts();}
}
$('#stop-all').onclick=stopAllMonitoring;
$('#refresh-state').onclick=async()=>{const button=$('#refresh-state');button.disabled=true;await refresh();button.disabled=false;toast(connected?'状态已刷新':'后台尚未连接，请检查采集服务');};
function renderWorkspaceStatus(){renderPipeline();const enabled=state.accounts.filter(a=>a.enabled).length,recording=state.sessions.filter(s=>!s.ended).length;document.body.dataset.online=String(connected);$('#workspace-status').textContent=connected?`${recording} 场采集中 · ${enabled} 个账号已开启监控`:'采集后台未连接，当前数据为上次快照';$('#stop-all').disabled=stoppingAll||!connected||(!enabled&&!recording);$('#scene-recordings').textContent=connected?String(recording):'—';$('#workspace-status').title=state.engine_version&&state.engine_version!==state.version?'新版界面已就绪；当前采集后台保持原版本，避免中断正在进行的录像。录制结束后重启后台即可启用新引擎。':'';$('#scene-mode').textContent=connected?(recording?'正在写入本机':'待命 / READY'):'OFFLINE';}
function view(name){$$('.view').forEach(el=>el.classList.toggle('hidden',el.id!==`view-${name}`));$$('.nav').forEach(el=>el.classList.toggle('active',el.dataset.view===name));$('#breadcrumb-title').textContent={overview:'采集总览',recordings:'录制素材',comments:'评论与数据',settings:'运行设置'}[name];if(name==='recordings')loadLibrary();}
$$('[data-view]').forEach(el=>el.onclick=()=>view(el.dataset.view));$$('[data-go]').forEach(el=>el.onclick=()=>view(el.dataset.go));
$$('[data-close]').forEach(el=>el.onclick=()=>{const d=$('#'+el.dataset.close);d.close();if(d.id==='session-dialog')selectedSession=null;});
$('#session-dialog').addEventListener('close',()=>{selectedSession=null;sessionRequest++;previewGeneration++;const v=$('#recording-video');if(v){v.pause();v.removeAttribute('src');v.load();}});
$$('dialog').forEach(d=>d.addEventListener('click',e=>{if(e.target===d){const r=d.getBoundingClientRect();if(e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom)d.close();}}));
$('#session-dialog').addEventListener('close',()=>selectedSession=null);
function accountForm(a){
  const form=$('#account-form');form.reset();$('#form-error').textContent='';form.elements.id.value=a?.id || '';
  form.elements.platform.disabled=!!a;form.elements.platform.value=a?.platform || 'douyin';
  $('#form-title').textContent=a?'编辑监控账号':'添加监控账号';
  $('#start-option').classList.toggle('hidden',!!a);
  const submit=$('[type=submit]',form);
  const labelSubmit=()=>submit.textContent=a?'保存修改':form.elements.start_after_save.checked?'添加并开始监控':'保存账号';
  form.elements.start_after_save.onchange=labelSubmit;labelSubmit();
  if(a){form.elements.name.value=a.name;form.elements.url.value=a.url;for(const k of ['interval','segment_minutes','quality','comment_selector'])form.elements[k].value=a.config[k] || '';form.elements.comments.checked=a.config.comments;}
  $('#account-dialog').showModal();
}
$('#add-account').onclick=$('#empty-add').onclick=()=>accountForm();
$('#account-form').onsubmit=async e=>{e.preventDefault();const f=e.target;const btn=$('[type=submit]',f);btn.disabled=true;try{
  const data={platform:f.elements.platform.value,name:f.elements.name.value,url:f.elements.url.value,clear_cookie:f.elements.clear_cookie.checked,
    config:{interval:Number(f.elements.interval.value),segment_minutes:Number(f.elements.segment_minutes.value),quality:f.elements.quality.value,comments:f.elements.comments.checked,cookie:f.elements.cookie.value,comment_selector:f.elements.comment_selector.value}};
  const editing=!!f.elements.id.value;
  const result=await api(editing?`/api/accounts/${f.elements.id.value}/update`:'/api/accounts',data);
  $('#account-dialog').close();
  if(!editing&&f.elements.start_after_save.checked){
    try{await api(`/api/accounts/${result.id}/start`,{});toast('账号已添加，监控已开启，开播后自动录制');}
    catch(err){toast('账号已保存，但启动失败：'+err.message);}
  }else toast(editing?'账号设置已更新':'账号已保存，尚未开启监控；请点击「开始监控」');
  await refresh();
}catch(err){$('#form-error').textContent=err.message;}finally{btn.disabled=false;}};
$('#demo-button').onclick=async()=>{try{const a=await api('/api/accounts',{name:'本地流程测试',platform:'demo',config:{interval:10,segment_minutes:1,comments:true}});await api(`/api/accounts/${a.id}/start`,{});toast('已开始 60 秒模拟测试，生成的内容均标记为模拟数据');await refresh();}catch(e){toast(e.message);}};
async function action(id,action){
  if(stoppingAll||pendingActions.has(id))return;
  const a=state.accounts.find(a=>a.id===id);if(action==='edit'){if(a.platform==='demo')return toast('模拟账号使用固定设置');return accountForm(a);}
  if(action==='delete'&&!confirm(`移除「${a.name}」的监控配置？已录制的素材和数据会保留。`))return;
  pendingActions.add(id);accounts();
  try{await api(`/api/accounts/${id}/${action}`,{});toast({start:'监控已开启，开播后自动录制',pause:'正在结束当前场次并保存录像',check:'已请求立即检测，不会中断录像',authenticate:'已打开独立登录窗口，完成后关闭即可；录像继续',login:'正在打开专用浏览器，登录后关闭该窗口即可',delete:'已移除监控配置'}[action]);}catch(e){toast(e.message);}finally{pendingActions.delete(id);await refresh();}
}
function accounts(){
  const filter=$('#platform-filter').value, status=$('#status-filter').value, query=$('#account-search').value.trim().toLowerCase();
  const items=state.accounts.filter(a=>(filter==='all'||a.platform===filter)&&(!query||(a.name+a.url).toLowerCase().includes(query))&&(status==='all'||(status==='active'?a.enabled:status==='paused'?!a.enabled:a.status===status)))
    .sort((a,b)=>(a.status==='recording'?-2:a.status==='error'?-1:0)-(b.status==='recording'?-2:b.status==='error'?-1:0));
  const previewLimit=2;
  const visibleItems=accountsExpanded?items:items.slice(0,previewLimit);
  $('.account-panel').classList.toggle('accounts-expanded',accountsExpanded);
  $('#account-fold').classList.toggle('hidden',items.length<=previewLimit);
  $('#account-fold-summary').textContent=`显示 ${visibleItems.length} / ${items.length} 个账号`;
  $('#account-fold-toggle').textContent=accountsExpanded?'收起账号列表 ⌃':`展开全部 ${items.length} 个账号 ⌄`;
  $('#account-fold-toggle').setAttribute('aria-expanded',String(accountsExpanded));
  $('#account-count').textContent=state.accounts.length;
  $('#accounts-empty').classList.toggle('hidden',state.accounts.length>0);
  const focused=document.activeElement;const focusAction=$('#accounts-body').contains(focused)?{id:focused.dataset.id,action:focused.dataset.action}:null;
  $('#accounts-body').innerHTML=visibleItems.map(a=>{
    const s=currentSession(a.id), busy=stoppingAll||pendingActions.has(a.id), stopping=!a.enabled&&s, ready=!a.enabled&&!stopping&&a.status!=='login';
    const unstarted=!a.enabled&&!a.checked, detail=unstarted?'尚未开启监控，点击「开始监控」':stopping?'正在保存录像，请稍候':a.detail;
    return `<tr class="${a.status==='recording'?'recording-row':''}"><td data-label="直播间"><div class="account-info"><div class="avatar ${esc(a.platform)}">${a.platform==='douyin'?'♪':a.platform==='kuaishou'?'快':'◈'}</div><div><div class="account-name">${esc(a.name)}</div><div class="account-sub"><span class="platform-label">${platform[a.platform]}</span> ${a.platform==='demo'?'本地测试信号':`<a href="${esc(a.url)}" target="_blank" rel="noopener noreferrer" title="打开直播间">${esc(a.url.split('/').filter(Boolean).pop())} ↗</a>`}</div></div></div></td><td data-label="监控状态">${unstarted?'<span class="status not-started">待启动</span>':stopping?'<span class="status waiting">保存中</span>':badge(a.status)}<div class="detail-line" title="${esc(detail)}">${esc(detail)}</div></td><td data-label="录制与采集">${s?`<strong class="row-duration">${duration(s)}</strong><div class="detail-line">${bytes(s.bytes).join(' ')} · ${fmt(s.comment_count)} 条评论</div>${commentInfo(s)}`:`<span>每 ${a.config.interval} 秒检测</span><div class="detail-line">${a.config.segment_minutes} 分钟分段 · ${a.config.comments?'采集评论':'仅录像'}</div>`}</td><td data-label="操作"><div class="actions">${busy?'<button disabled>处理中…</button>':a.enabled?`<button class="pause" data-action="pause" data-id="${a.id}">暂停监控</button>`:`<button class="start" data-action="start" data-id="${a.id}" ${!ready?'disabled':''}>${stopping?'保存中…':'开始监控'}</button>`}${s?`<button class="session-action" data-session="${s.id}">查看录像</button>`:''}${!s?.demo&&!busy&&(!state.engine_version||state.engine_version===state.version)&&a.platform!=='demo'&&s?`<button data-action="authenticate" data-id="${a.id}" ${a.auth_status==='waiting'?'disabled':''}>${a.auth_status==='waiting'?'等待登录完成':'连接弹幕'}</button>`:''}${a.enabled&&!s&&!busy&&a.status!=='checking'&&(!state.engine_version||state.engine_version===state.version)?`<button data-action="check" data-id="${a.id}">立即检测</button>`:''}${ready&&!busy?`<button data-action="edit" data-id="${a.id}">编辑</button>${a.platform!=='demo'?`<button data-action="login" data-id="${a.id}">登录</button>`:''}<button class="delete-action" data-action="delete" data-id="${a.id}" aria-label="移除账号">移除</button>`:''}</div></td></tr>`;
  }).join('') || (state.accounts.length?'<tr><td colspan="4" class="empty filter-empty">没有符合条件的账号，请调整搜索或筛选条件。</td></tr>':'');
  $$('[data-action]').forEach(b=>b.onclick=()=>action(b.dataset.id,b.dataset.action));
  if(focusAction){const replacement=$$('[data-action]',$('#accounts-body')).find(b=>b.dataset.id===focusAction.id&&b.dataset.action===focusAction.action);replacement?.focus({preventScroll:true});}
  $$('[data-session]',$('#accounts-body')).forEach(b=>b.onclick=()=>showSession(b.dataset.session));
}
$('#account-fold-toggle').onclick=()=>{accountsExpanded=!accountsExpanded;accounts();$('.account-panel .table-scroll').scrollTop=0;if(!accountsExpanded&&$('.account-panel').getBoundingClientRect().top<0)$('.account-panel').scrollIntoView({behavior:depthEnabled?'smooth':'auto',block:'start'});};
$('#platform-filter').onchange=accounts;
$('#status-filter').onchange=accounts;
$('#account-search').oninput=accounts;
$('#clear-filters').onclick=()=>{$('#account-search').value='';$('#platform-filter').value='all';$('#status-filter').value='all';accounts();};
function liveOverview(){
  const recording=state.sessions.filter(s=>!s.ended && s.status==='recording');
  const paused=state.accounts.filter(a=>!a.enabled&&a.status!=='login'&&!currentSession(a.id));
  const errors=state.accounts.filter(a=>a.enabled&&a.status==='error');
  const active=state.accounts.filter(a=>a.enabled).length;
  $('#monitor-notice').className='monitor-notice '+(paused.length||errors.length?'attention':'');
  $('#monitor-notice').innerHTML=errors.length?`<span class="notice-icon">!</span><div><strong>${errors.length} 个账号采集异常</strong><span>查看账号下方的原因；已录制的素材会保留。</span></div><button class="text-button" id="notice-filter">查看异常 →</button>`:
    paused.length?`<span class="notice-icon">Ⅱ</span><div><strong>${paused.length} 个账号尚未开启监控</strong><span>保存账号不会自动录制，请点击账号右侧的「开始监控」。</span></div><button class="text-button" id="notice-filter">查看待启动 →</button>`:
    active?`<span class="notice-icon">✓</span><div><strong>${active} 个账号已开启监控</strong><span>${recording.length?`${recording.length} 场正在录制，录像持续保存在本机。`:'正在检测开播状态，开播后自动录制。'}</span></div><span class="monitor-hint">关闭网页不影响采集</span>`:
    '<span class="notice-icon">↗</span><div><strong>从一个直播间开始</strong><span>添加账号 → 开启监控 → 开播自动录制 → 素材按场次归档</span></div>';
  const noticeButton=$('#notice-filter');if(noticeButton)noticeButton.onclick=()=>{$('#status-filter').value=errors.length?'error':'paused';accounts();$('.account-panel').scrollIntoView({behavior:'smooth',block:'start'});};
  const host=$('#live-recordings');host.classList.toggle('hidden',!recording.length);
  $('#live-zone-empty').classList.toggle('hidden',!!recording.length);
  $('#live-zone-empty').textContent=active?'当前暂无正在录制的场次，检测到开播后将在这里显示。':'当前暂无正在录制的场次。到下方「账号管理」开启监控。';
  host.innerHTML=recording.map(s=>`<article class="live-card"><div class="live-card-top"><span class="live-pill"><i></i> ${s.bytes?'正在录制':'等待首帧'}${s.demo?' · 模拟信号':''}</span><span class="live-card-platform">${platform[s.platform]}</span></div><div class="live-card-main"><div><h2>${esc(s.name)}</h2><p>${esc(s.title||'直播画面持续保存中')}</p></div><div class="live-timer">${duration(s)}<small>本场录制时长</small></div></div><div class="live-metrics"><span>在线人数<strong>${fmt(s.online)}</strong></span><span>点赞<strong>${fmt(s.likes)}</strong></span><span>累计观看<strong>${fmt(s.views)}</strong></span></div><div class="live-card-bottom"><span><strong>${bytes(s.bytes).join(' ')}</strong> 已保存</span><span><strong>${fmt(s.comment_count)}</strong> 条评论</span>${commentInfo(s)}<button class="text-button" data-session="${s.id}">播放录像 ↗</button></div></article>`).join('');
}
function sessionRows(items){return items.length?items.map(s=>{const size=bytes(s.bytes);return `<div class="session-row"><div class="session-icon">▻</div><div class="session-info"><strong>${esc(s.name)} ${s.demo?'<span class="status login">模拟数据</span>':''}</strong><small>${platform[s.platform]} · ${dt(s.started)} · ${esc(s.id)} · ${fmt(s.comment_count)} 条评论</small></div>${badge(s.status)}<span class="session-size">${size.join(' ')}</span><button class="text-button" data-session="${s.id}">播放与数据 ↗</button></div>`;}).join(''):'<div class="empty"><p>暂无录制场次。开始监控后，开播画面会自动保存到这里。</p></div>';}
function renderSessions(){
  const search=$('#session-search').value.toLowerCase();
  $('#recent-sessions').innerHTML=sessionRows(state.sessions.slice(0,3));$('#comment-sessions').innerHTML=sessionRows(state.sessions);
  $$('[data-session]').forEach(b=>b.onclick=()=>showSession(b.dataset.session));
}
let libraryTimer;
async function loadLibrary(){const request=++libraryRequest;try{const data=await api(`/api/library?page=${libraryPage}&limit=20&q=${encodeURIComponent($('#session-search').value)}`);if(request!==libraryRequest)return;$('#all-sessions').innerHTML=sessionRows(data.sessions);$('#library-count').textContent=`共 ${data.total} 场 · 第 ${libraryPage+1} / ${Math.max(1,Math.ceil(data.total/20))} 页`;$('#library-prev').disabled=libraryPage===0;$('#library-next').disabled=(libraryPage+1)*20>=data.total;$$('[data-session]',$('#all-sessions')).forEach(b=>b.onclick=()=>showSession(b.dataset.session));}catch(error){if(request===libraryRequest){$('#all-sessions').innerHTML='<div class="empty"><p>素材库暂时无法读取，请刷新重试。</p></div>';toast(error.message);}}}
$('#session-search').oninput=()=>{clearTimeout(libraryTimer);libraryTimer=setTimeout(()=>{libraryPage=0;loadLibrary();},250);};
$('#library-prev').onclick=()=>{libraryPage=Math.max(0,libraryPage-1);loadLibrary();};
$('#library-next').onclick=()=>{libraryPage++;loadLibrary();};
function render(){
  renderWorkspaceStatus();
  $('#stat-accounts').textContent=state.accounts.length;$('#stat-recording').innerHTML=state.accounts.filter(a=>a.status==='recording').length+'<span>场</span>';
  const storage=bytes(state.sessions.reduce((sum,s)=>sum+s.bytes,0));$('#stat-storage').innerHTML=storage[0]+`<span>${storage[1]}</span>`;$('#stat-sessions').textContent=`最近 ${state.sessions.length} 场直播记录`;
  $('#stat-comments').textContent=fmt(state.sessions.reduce((sum,s)=>sum+s.comment_count,0));$('#nav-recordings').textContent=state.sessions.length;
  const closed=state.sessions.filter(s=>!s.ended&&s.comment_status==='disabled');
  $('#stat-comments').nextElementSibling.textContent=closed.length?`${closed.length} 场直播未开放评论`:'附带采集时间与录像偏移';
  liveOverview();accounts();renderSessions();
  const resolvedAccounts=new Set(state.sessions.filter(s=>!s.ended&&['disabled','collecting'].includes(s.comment_status)).map(s=>s.account_id));
  const events=state.events.filter(e=>!(resolvedAccounts.has(e.account_id)&&(/90 秒未采集到新评论/.test(e.message)||/评论页面已连接，当前匹配 0/.test(e.message))));
  $('#events').innerHTML=events.length?events.slice(0,10).map(e=>`<div class="event ${esc(e.level)}"><div>${esc(e.message)}</div><div class="event-time">${dt(e.timestamp)}</div></div>`).join(''):'<div class="event-empty">工作空间已就绪。<br>添加直播间后，采集动态会显示在这里。</div>';
  const labels={ffmpeg:'FFmpeg 录像引擎',streamget:'直播平台解析',playwright:'浏览器评论采集',node:'JavaScript 运行时',chrome:'本机 Google Chrome'};
  $('#health-items').innerHTML=`<div class="health-item">Python<span>${esc(state.health.python)}</span></div>`+Object.entries(labels).map(([k,v])=>`<div class="health-item">${v}<span class="${state.health[k]?'ok':'missing'}">${state.health[k]?'● 已就绪':'○ 未检测到'}</span></div>`).join('');$('#data-dir').textContent=state.data_dir;
}
function renderComments(){
  const query=$('#comment-query').value.toLowerCase();const rows=detailData.comments.filter(c=>(c.user+c.text).toLowerCase().includes(query));
  const empty=query?'没有匹配的评论，请尝试其他关键词。':detailData.session.comment_status==='disabled'?`本场未开放观众评论，因此没有可采集的弹幕。${detailData.session.ended?'录像已保存，可在录像回放中查看。':'视频录制不受影响。'}`:detailData.session.comment_status==='off'?'本场没有开启评论采集。可在账号设置中开启，供下一场录制使用。':'还没有采集到新评论，请查看上方评论连接状态。';
  $('#comment-list').innerHTML=rows.map(c=>`<div class="comment-row">${c.segment_name&&detailData.files.some(f=>f.name===c.segment_name)?`<button class="comment-offset seek-comment" data-comment-id="${c.id}" title="定位 ${esc(c.segment_name)} · 段内 ${stamp(c.segment_offset_ms)}">${stamp(c.recording_offset_ms)} ↗</button>`:`<span class="comment-offset" title="${esc(c.match_status==='missing_clock'?'尚未取得首帧时间基准':c.segment_name?'对应录像文件暂不可用':'未匹配到录像分段；保留原始接收时间 '+dt(c.timestamp))}">${c.recording_offset_ms<0?'录像前':stamp(c.recording_offset_ms??c.offset_ms)}</span>`}<span class="comment-user">${esc(c.user||'未提取昵称')}</span><span class="comment-text">${esc(c.text)}<small class="comment-received">${esc(dt(c.timestamp))}${c.segment_name?' · '+esc(c.segment_name):''}</small></span></div>`).join('')||`<div class="empty"><div class="empty-symbol">☷</div><p>${empty}</p></div>`;
  $$('[data-comment-id]').forEach(button=>button.onclick=()=>{const row=detailData.comments.find(c=>String(c.id)===button.dataset.commentId);if(row?.segment_name){setSessionTab('video');$('#video-segment').value=row.segment_name;preparePreview(row.segment_offset_ms/1000);}});
}
const metricNames={online:'在线人数',likes:'点赞',views:'累计观看'};
const metricColors={online:'#c5eacf',likes:'#ded3a5',views:'#9edac7'};
function chart(metrics,key=metricKey){
  const points=metrics.filter(m=>m[key]!=null);
  if(!points.length)return `<div class="notice">平台暂未提供${metricNames[key]}数据。缺失值保留为空，采集到数据后自动更新。</div>`;
  const max=Math.max(1,...points.map(m=>m[key])),minTime=metrics[0].timestamp,maxTime=metrics.at(-1).timestamp;
  const x=m=>35+((m.timestamp-minTime)/Math.max(1,maxTime-minTime))*720,y=m=>130-(m[key]/max)*105;
  let started=false;const path=metrics.map(m=>{if(m[key]==null){started=false;return '';}const command=started?'L':'M';started=true;return `${command}${x(m).toFixed(2)},${y(m).toFixed(2)}`;}).join(' ');
  const color=metricColors[key];
  return `<div class="chart"><div class="chart-label"><span>${metricNames[key]} · 可用采样 ${points.length} 条</span><span>最高 ${fmt(Math.max(...points.map(m=>m[key])))} · 最新 ${fmt(points.at(-1)[key])}</span></div><svg viewBox="0 0 800 160" role="img" aria-label="${metricNames[key]}趋势">${[25,60,95,130].map(v=>`<line x1="35" x2="775" y1="${v}" y2="${v}" stroke="#bfdfc71c" stroke-dasharray="3 5"/>`).join('')}<text x="0" y="29" fill="#84a38c" font-size="9">${fmt(max)}</text><text x="10" y="134" fill="#84a38c" font-size="9">0</text><path d="${path}" fill="none" stroke="${color}" stroke-width="2.5" stroke-linejoin="round"/>${points.length<80?points.map(m=>`<circle cx="${x(m)}" cy="${y(m)}" r="3" fill="${color}"><title>${clock(m.timestamp)} · ${fmt(m[key])}</title></circle>`).join(''):''}</svg><div class="chart-label"><span>${clock(minTime)}</span><span>${clock(maxTime)}</span></div></div>`;
}
function updateMetrics(data){
  const latest={};for(const k of Object.keys(metricNames))latest[k]=[...data.metrics].reverse().find(m=>m[k]!=null);
  $('#session-metrics').innerHTML=Object.keys(metricNames).map(k=>{const old=!data.session.ended&&latest[k]&&Date.now()/1000-latest[k].timestamp>90;return `<article class="metric-card"><span>${metricNames[k]}</span><strong>${fmt(latest[k]?.[k])}</strong><small>${latest[k]?`${old?'历史值 · ':''}采样于 ${clock(latest[k].timestamp)}`:'平台暂未提供'}</small></article>`;}).join('');
  const summary=data.metric_summary||{};
  $('#metric-summary').textContent=`全场采样 ${fmt(summary.samples??data.metrics.length)} 次 · 在线峰值 ${fmt(summary.online_peak)} · 展示最近 ${data.metrics.length} 次采样`;
  $('#metric-chart').innerHTML=chart(data.metrics);
  $('#metric-source').textContent='在线人数为采样时刻的在场观众；点赞和累计观看采用平台返回值，可能包含本次录制开始前的累计值。来源：'+([...new Set(data.metrics.map(m=>m.source))].map(v=>({'platform-response':'平台响应','browser-visible-rounded':'网页显示（近似）','browser-websocket-rounded':'平台实时计数（显示精度）',demo:'模拟数据'}[v]||v)).join('、')||'等待采样')+'。平台未返回的指标显示「—」，不会用在线人数代替累计观看。';
}
function setSessionTab(tab){
  $$('.session-tab').forEach(b=>b.classList.toggle('active',b.dataset.tab===tab));
  $('#video-pane').classList.toggle('hidden',tab!=='video');$('#data-pane').classList.toggle('hidden',tab!=='data');
  $('#alignment-pane')?.classList.toggle('hidden',tab!=='alignment');
  if(tab!=='video')$('#recording-video')?.pause();
}
function updateTimeline(data){
  const t=data.timeline;
  $('#timeline-summary').textContent=t?`${t.segments.length} 个录像分段 · 当前展示的 ${t.comment_count} 条弹幕中，${t.matched_comments} 条已匹配、${t.unmatched_comments} 条待匹配`:'等待时间映射数据';
  const input=$('#alignment-seconds');if(document.activeElement!==input)input.value=((data.session.alignment_ms||0)/1000).toString();
  $('#timeline-clock').textContent=t?.media_started_utc?`录像时间基准（UTC）：${t.media_started_utc}；该基准为首帧估计时间，受网络和播放延迟影响。`:'尚未取得录像首帧时间基准，弹幕原始时间仍会保留，不伪造录像位置。';
  $('#timeline-segments').innerHTML=t?.segments.length?`<table><thead><tr><th>录像文件</th><th>本场起点</th><th>时长</th><th>时间状态</th></tr></thead><tbody>${t.segments.slice(0,30).map(s=>`<tr><td>${esc(s.file)}</td><td>${stamp(s.start_ms)}</td><td>${stamp(s.duration_ms)}</td><td>${s.timing_quality==='media_segment_list'?'媒体时间已确认':'当前分段 · 估计'}</td></tr>`).join('')}</tbody></table>`:'<p class="detail-line">暂无可映射的分段。录制停止并保存后会补全时间表。</p>';
}
function updateSegments(data){
  const select=$('#video-segment'),old=select.value,files=data.files.filter(f=>/^part-\d+\.ts$/.test(f.name));
  select.innerHTML=files.map((f,i)=>`<option value="${esc(f.name)}">第 ${i+1} 段 · ${esc(f.name)} · ${bytes(f.bytes).join(' ')}</option>`).join('')||'<option value="">等待录像写入</option>';
  if(files.some(f=>f.name===old))select.value=old;
  if(!files.length){$('#prepare-preview').disabled=true;$('#refresh-preview').disabled=true;$('#preview-status').textContent='还没有可播放的录像分段，写入后会自动出现在上方列表。';}
  else if(!select.dataset.available){select.dataset.available='yes';$('#prepare-preview').disabled=false;$('#refresh-preview').disabled=false;$('#preview-status').textContent='选择录像分段，直接在这里回看已保存的画面。';}
}
async function preparePreview(seekSeconds=0){
  if(!Number.isFinite(seekSeconds))seekSeconds=0;
  const sid=selectedSession,name=$('#video-segment').value;if(!sid||!name)return;
  const generation=++previewGeneration,button=$('#prepare-preview');button.disabled=true;$('#refresh-preview').disabled=true;
  const status=$('#preview-status');status.textContent='正在准备可播放的视频，请稍候…';$('#playback-message').textContent='正在准备视频预览…';
  try{
    let job=await api(`/api/sessions/${sid}/preview`,{name});
    while(job.status==='preparing'){
      await new Promise(resolve=>setTimeout(resolve,1000));if(generation!==previewGeneration||selectedSession!==sid)return;
      job=await api(`/api/sessions/${sid}/preview-status/${job.id}`);
    }
    if(generation!==previewGeneration||selectedSession!==sid)return;
    if(job.status!=='ready')throw new Error(job.error||'视频准备失败');
    const video=$('#recording-video');video.src=job.url;video.classList.remove('hidden');$('#video-placeholder').classList.add('hidden');
    video.onerror=()=>{status.textContent='浏览器无法解码此录像。可下载原始分段，用本地播放器打开。';$('#playback-message').textContent=status.textContent;$('#video-placeholder').classList.remove('hidden');video.classList.add('hidden');};
    video.onloadedmetadata=()=>{if(seekSeconds>0)video.currentTime=Math.min(seekSeconds,Math.max(0,video.duration-.1));$('#playback-message').textContent=seekSeconds>0?`已定位到本段 ${stamp(seekSeconds*1000)}；可按画面与声音校正弹幕延迟。`:'视频已就绪，可播放、拖动进度和全屏查看。';};
    video.load();
  }catch(e){if(generation===previewGeneration){status.textContent=e.message;$('#playback-message').textContent=e.message;toast(e.message);}}
  finally{if(generation===previewGeneration){button.disabled=false;$('#refresh-preview').disabled=false;}}
}
async function showSession(id,quiet=false){try{
  if(!quiet){sessionRequest++;selectedSession=id;}
  const request=sessionRequest;
  const data=await api(`/api/sessions/${id}`);if(request!==sessionRequest||selectedSession!==id)return;
  const fresh=$('#detail-body').dataset.session!==id||!$('#session-metrics');detailData=data;const s=data.session;
  $('#detail-title').textContent=s.name+(s.demo?' · 模拟测试':'');$('#detail-meta').textContent=`${platform[s.platform]} · ${dt(s.started)} → ${s.ended?dt(s.ended):'正在录制'} · ${statuses[s.status]||s.status}`;
  if(fresh){
    $('#detail-body').dataset.session=id;
    previewGeneration++;metricKey='online';
    $('#detail-body').innerHTML=`<div id="session-error"></div>
    <div class="session-tabs"><button class="session-tab active" data-tab="video">录像回放</button><button class="session-tab" data-tab="data">数据与弹幕</button><button class="session-tab" data-tab="alignment">时间与 AI 导出</button></div>
    <section id="video-pane"><div class="video-shell"><div class="video-toolbar"><select id="video-segment" aria-label="选择录像分段"></select><button id="refresh-preview" class="secondary">更新预览</button></div>
    <div class="video-stage"><video id="recording-video" class="hidden" controls playsinline preload="metadata" aria-label="录制视频播放器"></video><div id="video-placeholder" class="video-placeholder"><div class="empty-symbol">▷</div><h3>回看已保存的画面</h3><p id="preview-status">选择录像分段，直接在这里回看已保存的画面。</p><button class="primary" id="prepare-preview">加载已保存录像</button></div></div></div>
    <p class="player-note"><span id="playback-message" aria-live="polite"></span><br>录制中也可回看已保存部分；「更新预览」获取当前分段的最新画面。切换分段后点击播放。首次准备需要少许时间；若浏览器不支持该录像编码，可下载原文件播放。</p></section>
    <section id="data-pane" class="hidden"><div class="metrics-heading"><h2>直播数据</h2><small id="metric-summary"></small></div><div id="session-metrics" class="metric-grid"></div>
    <div class="chart-switch">${Object.entries(metricNames).map(([k,v])=>`<button data-metric="${k}" class="${k==='online'?'active':''}">${v}趋势</button>`).join('')}</div><div id="metric-chart"></div><div id="metric-source" class="metric-source"></div>
    <div class="detail-tools"><a href="/api/sessions/${id}/export?type=comments">↓ 导出全部评论 CSV</a><a href="/api/sessions/${id}/export?type=metrics">↓ 导出全部统计 CSV</a><a href="/api/sessions/${id}/ai-bundle">↓ AI 时间对齐包</a></div>
    <div class="comment-search"><h3>评论时间轴 <span id="detail-comment-count" class="count"></span></h3><input id="comment-query" type="search" placeholder="搜索评论或昵称" aria-label="搜索评论"></div>
    <div id="comment-connection" class="comment-connection"></div><div id="comment-list" class="comment-list"></div><div class="notice">点击可定位的弹幕时间，可回看对应录像分段。时间受播放延迟影响，校正后可导出给 AI。</div></section>
    <section id="alignment-pane" class="hidden"><div class="alignment-hero"><span class="eyebrow">VIDEO + COMMENTS + TIME</span><h2>弹幕与录像，放在同一条时间线上</h2><p>每条弹幕保留绝对接收时间、录像偏移与分段位置。打包后，把对应录像和时间包一起交给 AI。</p><a class="bundle-button" href="/api/sessions/${id}/ai-bundle">↓ 导出 AI 时间对齐包</a><small>包含全场弹幕、三项统计和分段时间表；不包含录像文件或登录信息。</small></div>
    <p id="timeline-summary" class="metric-source"></p><p id="timeline-clock" class="metric-source"></p>
    <form id="alignment-form" class="alignment-form"><label>弹幕／数据整体校正（秒）<input id="alignment-seconds" type="number" min="-600" max="600" step="0.1" value="0" required></label><button class="secondary" type="submit">保存时间校正</button><p>正值向后移，负值向前移。先回看画面确认延迟再调整；原始接收时间不会被改写。</p></form><div id="timeline-segments" class="timeline-segments"></div><div class="notice">这里提供可检查的时间映射，不保证逐帧同步。录制中的最后一段标记为估计；缺少基准或没有匹配的弹幕保留待匹配状态。</div></section>
    <div class="metrics-heading"><h2>素材文件</h2><small>原始录像与完整采集记录</small></div><div id="session-files" class="file-list"></div><div id="session-folder" class="detail-line"></div>`;
    $$('.session-tab').forEach(b=>b.onclick=()=>setSessionTab(b.dataset.tab));
    $$('[data-metric]').forEach(b=>b.onclick=()=>{metricKey=b.dataset.metric;$$('[data-metric]').forEach(t=>t.classList.toggle('active',t===b));$('#metric-chart').innerHTML=chart(detailData.metrics);});
    $('#prepare-preview').onclick=$('#refresh-preview').onclick=preparePreview;
    $('#video-segment').onchange=()=>{previewGeneration++;const video=$('#recording-video');video.pause();video.removeAttribute('src');video.load();video.classList.add('hidden');$('#video-placeholder').classList.remove('hidden');$('#preview-status').textContent='分段已切换，点击下方按钮准备播放。';$('#playback-message').textContent='';$('#prepare-preview').disabled=false;$('#refresh-preview').disabled=false;};
    $('#comment-query').oninput=renderComments;
    $('#alignment-form').onsubmit=async e=>{e.preventDefault();const button=$('button',e.target);button.disabled=true;try{await api(`/api/sessions/${selectedSession}/alignment`,{alignment_ms:Math.round(Number($('#alignment-seconds').value)*1000)});toast('时间校正已保存；导出包会使用新的映射');await showSession(selectedSession,true);}catch(error){toast(error.message);}finally{button.disabled=false;}};
  }
  $('#session-error').innerHTML=s.error?`<div class="notice">${esc(s.error)}</div>`:'';
  updateMetrics(data);updateSegments(data);updateTimeline(data);
  $('#detail-comment-count').textContent=`全场 ${data.comment_summary?.total??data.comments.length} 条 · 最近 ${data.comments.length} 条`;
  $('#comment-connection').innerHTML=commentInfo(s)+`<span>${esc(s.comment_detail||'尚未确认评论采集状态')}${s.comment_retry_at&&!s.ended?' · '+clock(s.comment_retry_at)+' 后重试':''}</span>`;
  const scroll=$('#comment-list').scrollTop;renderComments();$('#comment-list').scrollTop=scroll;
  $('#session-files').innerHTML=data.files.map(f=>`<a href="/api/sessions/${id}/file/${encodeURIComponent(f.name)}">↓ ${esc(f.name)} · ${bytes(f.bytes).join(' ')}</a>`).join('')||'<span class="detail-line">等待视频写入</span>';
  $('#session-folder').textContent='本地目录：'+s.folder;
  if(!$('#session-dialog').open)$('#session-dialog').showModal();
}catch(e){if(!quiet)toast(e.message);}}

async function refresh(){try{state=await api('/api/state');if(['1.2.0','1.3.0'].includes(state.version)&&location.port==='8876'){location.replace('http://127.0.0.1:8878');return;}connected=true;render();$('#connection').textContent='● 本地服务运行中';$('#connection').classList.remove('offline');$('#refresh-time').textContent='更新于 '+clock(state.now);if(selectedSession)await showSession(selectedSession,true);if(!$('#view-recordings').classList.contains('hidden'))await loadLibrary();}catch(e){connected=false;renderWorkspaceStatus();$('#connection').textContent='○ 服务已断开';$('#connection').classList.add('offline');
  if(!state.now){
    $('#live-zone-empty').textContent='连接采集后台后，将在这里显示当前录制任务。';
    for(const id of ['stat-accounts','stat-recording','stat-storage','stat-comments'])$('#'+id).textContent='—';
    $('#monitor-notice').className='monitor-notice attention';
    $('#monitor-notice').innerHTML='<span class="notice-icon">○</span><div><strong>采集后台尚未连接</strong><span>启动「直播采集台」后，账号、录像与统计会自动显示。</span></div>';
    $('#events').innerHTML='<div class="event-empty">连接采集后台后，<br>这里将显示实时运行动态。</div>';
    $('#recent-sessions').innerHTML='<div class="empty"><p>等待连接采集后台，读取已有录像。</p></div>';
  }
}}
setInterval(()=>$('#clock').textContent=new Date().toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}),1000);
async function poll(){await refresh();setTimeout(poll,3000);}poll();
