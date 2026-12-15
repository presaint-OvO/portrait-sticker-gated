const $ = id => document.getElementById(id)
const icons = {
  pulse:'M2 12h5l3-8 4 16 3-8h5', left:'m15 6-6 6 6 6',right:'m9 6 6 6-6 6',
  download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',zoom:'M20 20l-4.5-4.5M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M7 10h6m-3-3v6',
  check:'m4 12 5 5L20 6',undo:'M4 10h10a6 6 0 0 1 0 12H9M9 5l-5 5 5 5',close:'M6 6l12 12M18 6 6 18',
  stack:'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5'
}
document.querySelectorAll('[data-icon]').forEach(node=>{
  node.innerHTML='<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+icons[node.dataset.icon]+'"/></svg>'
})
const txt = (id,s) => $(id).textContent=s
const make = (tag,s,cls='') => {
  const el=document.createElement(tag)
  el.textContent=s
  el.className=cls
  return el
}
const esc = s=>String(s).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';')
let state, current, items=[], historyMode=false, filter='all', selected=null, busy=false, loaded=false
let switching=false, modeRevision=0
let seq=0, req=0, toastTimer, panelMode='', listKey='', pageSize=80
function toast(s){
  clearTimeout(toastTimer)
  txt('toast',s)
  $('toast').hidden=false
  toastTimer=setTimeout(()=>$('toast').hidden=true,3200)
}
async function api(path, params){
  const response=await fetch(path,params?{method:'POST',headers:{'Content-Type':'application/json','X-Desk':'1'},body:JSON.stringify(params)}:{})
  const data=await response.json()
  if(!response.ok) throw Error(data.error||'请求失败')
  return data
}
function setGenerationMode(paused){
  if(!state)return
  const changed=state.paused!==paused||$('modeBar').dataset.mode!==(paused?'rules':'running')
  state.paused=paused
  $('modeBar').dataset.mode=paused?'rules':'running'
  const batch=state.batch
  const done=batch?.mode==='done'
  $('pauseBtn').disabled=switching||done
  $('rulesLink').hidden=!paused
  $('light').className=state.online&&!paused?'':'off'
  txt('runText',!state.online?'后台离线':paused?'生成已暂停':state.anchorsFrozen?'仅生成表情':'管线运行中')
  if(batch){
    const n=Object.keys(batch.groups).length
    txt('runText',done?'本轮已截止':!state.online?'后台离线':paused?'本轮已暂停':'仅限 '+n+' 组')
    txt('pauseLabel',done?'已截止':paused?'继续本轮':'暂停本轮')
    $('pauseBtn').title=done?'本轮已结束，其他任务保持暂停':'仅控制这 '+n+' 组表情，不影响其他队列'
    txt('rejectText','退回并反馈')
    txt('send','提交反馈')
    txt('sendDirection','提交修改方向')
    const note='保留本次意见，等待下一轮处理。不会自动恢复其他任务。'
    txt('feedbackHelp',note)
    txt('redirectHelp',note)
    return
  }
  if(!changed)return
  txt('pauseLabel',paused?'恢复生成':'暂停生成')
  $('pauseBtn').title=paused?'恢复自动初审、生成和积压的重绘任务':'暂停新图及重绘，保留人工验收和评审规则校准'
  txt('rejectText',paused?'退回并反馈':'退回修改')
  txt('send',paused?'提交反馈':'提交并重绘')
  txt('sendDirection',paused?'提交修改方向':'提交方向并重绘')
  const note='当前只根据反馈调整评审规则。恢复生成后才会修改此图的提示词并重绘。'
  txt('feedbackHelp',paused?note:'原因会用于本张重绘，并提醒评审员复查同类问题。')
  txt('redirectHelp',paused?note:'按你的方向重绘本组。累计驳回数保留，下一版再次被 Agent 驳回时会回到这里。')
  if(current)showApproval(current)
  if(typeof updatePick==='function'&&!$('caseView').hidden)updatePick()
}
function showApproval(r){
  txt('approveText',r.kind!=='neutral'?'通过表情':state.paused?'通过锚点':'通过并生成 15 个表情')
}
function drawList(){
  const key=historyMode+':'+filter+':'+items.map(r=>r.id).join()+':'+pageSize
  if(key!==listKey){
    listKey=key
    const rail=$('items')
    rail.replaceChildren()
    for (const r of items.slice(0,pageSize)){
      const el=make('button','','item')
      el.dataset.id=r.id
      const img=new Image()
      img.loading='lazy'
      img.alt=''
      img.src='/thumb/'+r.id
      const copy=make('span','')
      copy.append(make('b',r.pid),make('small',state.labels[r.kind]+' · '+(r.origin==='recheck'?'原图复评':'第 '+r.rev+' 版')))
      el.append(img,copy)
      if(historyMode) el.append(make('em',r.decision==='reject'?'退回':'通过',r.decision==='reject'?'bad':''))
      el.onclick=()=>select(r.id)
      rail.append(el)
    }
    if(!items.length) rail.append(make('p','暂无符合条件的图片','note'))
    if(items.length>pageSize){
      const more=make('button','加载更多','item')
      more.onclick=()=>{pageSize+=80;drawList()}
      rail.append(more)
    }
  }
  for(const el of $('items').children) el.classList.toggle('active',+el.dataset.id===selected)
}
async function refresh(){
  const n=++req
  try{
    const s=await api('/api/summary')
    if(n!==req) return
    state=s
    txt('count',s.pending.length)
    setGenerationMode(s.paused)
    const approved=s.batch?s.batch.ready:(s.counts.a_approved||0)
    const total=s.batch?.total||s.total
    txt('progressName',s.batch?'本轮已放行':'锚点已验收')
    txt('progress',approved+' / '+total)
    $('bar').max=total||1
    $('bar').value=approved
    draw()
    if(typeof panelList==='function') panelList()
  }catch(e){
    $('light').className='off'
    txt('runText','连接中断')
    if(!state) txt('emptyTitle','等待本地工作台连接')
  }
}
function draw(){
  if(!state) return
  const all=historyMode?state.recent:state.pending
  const countA=all.filter(r=>r.kind==='neutral').length
  const byType={all:'全部',a:'锚点 '+countA,e:'表情 '+(all.length-countA)}
  for(const b of $('filters').children){
    b.textContent=byType[b.dataset.type]
    b.classList.toggle('sel',b.dataset.type===filter)
  }
  $('zip').href=historyMode?'/export.json':'/pending.zip'
  $('zip').title=historyMode?'导出全部验收与评审记录':'下载队首最多 50 组待验收对比图'
  items=all.filter(r=>filter==='all'||(r.kind==='neutral'?'a':'e')===filter)
  if(!items.length){
    selected=null; current=null; ++seq
    $('desk').hidden=true
    $('empty').hidden=false
    txt('emptyTitle',historyMode?'暂无验收记录':filter==='e'?'暂无待验收表情':'暂无待验收图片')
    txt('emptyHint',historyMode?'判定后可在这里回看最近 100 条记录':filter==='e'?'每张锚点经你通过后，才会生成对应的 15 个表情。':'新图片通过初审后将自动出现。')
    if(!historyMode&&state.batch)txt('emptyHint',state.batch.mode==='done'?'本轮已截止，其他队列保持暂停。':'本轮只处理选定人物。可在实时进度中查看每组状态。')
    if(!historyMode&&state.panels?.length){
      const btn=make('button','另有 '+state.panels.length+' 组可在多版复核中选图 ›','openHistory')
      btn.onclick=()=>navigate('cases')
      $('emptyHint').replaceChildren(btn)
    }
    drawList()
    return
  }
  if(!items.some(r=>r.id===selected)) select(items[0].id,false)
  else {drawList();position()}
}
function position(){
  const i=items.findIndex(r=>r.id===selected)
  txt('position',(i+1)+' / '+items.length)
  $('prev').disabled=$('next').disabled=$('skip').disabled=items.length<2
}
function lockActions(){
  $('approve').disabled=$('reject').disabled=!loaded||busy
  $('send').disabled=busy||!$('reason').value.trim()
}
async function select(id,scroll=true){
  const n=++seq
  selected=id
  current=null
  loaded=false
  lockActions()
  const i=items.findIndex(r=>r.id===id)
  if(i>=pageSize) pageSize=i+50
  drawList();position()
  if(scroll) document.querySelector('.item.active')?.scrollIntoView({block:'nearest',inline:'nearest'})
  try{
    const r=await api('/detail/'+id)
    if(n!==seq) return
    current=r
    const a=r.kind==='neutral'
    $('desk').hidden=false
    $('empty').hidden=true
    txt('pid',r.pid)
    txt('stage',a?'锚点验收':'表情 · '+state.labels[r.kind])
    $('stage').className=a?'':'expression'
    txt('version',r.origin==='recheck'?'原签收图复评':'第 '+r.rev+' 版')
    $('swap').hidden=a
    txt('srcTitle','输入照片')
    txt('swap','切换为锚点')
    txt('targetTitle',a?'生成锚点':'生成表情')
    $('original').src='/source/'+id
    $('candidate').src='/candidate/'+id
    $('download').href='/pair/'+id
    txt('basis',r.review.verdict==='pass'?'初审通过':r.decision==='accept'?'人工选回':'人工复核')
    txt('why',(r.review.verdict==='pass'?'':'原判断 · ')+r.review.evidence)
    $('actions').hidden=historyMode
    $('historyInfo').hidden=!historyMode
    txt('historyInfo',r.decision==='accept'?'已通过':'已退回 · '+r.reason)
    showApproval(r)
    await Promise.all([$('original').decode(),$('candidate').decode()])
    if(n===seq){loaded=true;lockActions()}
  }catch(e){
    if(n===seq){
      toast('加载失败，请重新选择这张图')
      $('desk').hidden=true
      $('empty').hidden=false
      txt('emptyTitle','图像暂时无法加载')
    }
  }
}
function move(d){
  if(!items.length||busy) return
  const i=items.findIndex(r=>r.id===selected)
  select(items[(i+d+items.length)%items.length].id)
}
$('next').onclick=$('skip').onclick=()=>move(1)
$('prev').onclick=()=>move(-1)
document.addEventListener('keydown',e=>{
  if($('layout').hidden||document.querySelector('dialog[open]')||e.ctrlKey||e.altKey||e.metaKey) return
  if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();move(e.key==='ArrowLeft'?-1:1)}
})
for(const b of $('filters').children) b.onclick=()=>{filter=b.dataset.type;pageSize=80;draw()}
function mode(history){
  historyMode=history;filter='all';selected=null;pageSize=80
  $('inbox').classList.toggle('on',!history);$('history').classList.toggle('on',history)
  txt('listTitle',history?'最近记录':'验收队列')
  draw()
}
$('inbox').onclick=()=>mode(false)
$('history').onclick=()=>mode(true)
$('swap').onclick=()=>{
  const isPhoto=$('srcTitle').textContent==='输入照片'
  $('original').src=(isPhoto?'/anchor/':'/source/')+selected
  txt('srcTitle',isPhoto?'已通过锚点':'输入照片')
  txt('swap',isPhoto?'切换为照片':'切换为锚点')
}
document.querySelectorAll('article').forEach(el=>{
  el.querySelectorAll('.zoom,.canvas').forEach(b=>b.onclick=()=>{
    $('big').src=el.querySelector('img').src
    $('viewer').showModal()
  })
})
document.querySelectorAll('[data-close]').forEach(b=>b.onclick=()=>b.closest('dialog').close())
$('big').onclick=()=>$('viewer').close()
let rejected
$('reject').onclick=()=>{
  if(!current||!loaded||historyMode) return
  rejected=current
  $('reason').value=''
  lockActions()
  txt('feedbackFor',current.pid+' · '+state.labels[current.kind]+' · 第 '+current.rev+' 版')
  $('chips').replaceChildren()
  const tags=current.kind==='neutral'?['发型不符','年龄偏差','肤色不符','穿戴有误','多余物件','构图异常']:['表情不准','人物变样','符号不当','五官异常','姿势改变']
  for(const s of [...tags,'边缘破损']){
    const b=make('button',s)
    b.onclick=()=>{
      const t=$('reason')
      t.value=(t.value.trim()?t.value.trim()+'，':'')+s
      t.focus();lockActions()
    }
    $('chips').append(b)
  }
  $('feedback').showModal()
  $('reason').focus()
}
$('reason').oninput=lockActions
async function decide(r,action,reason=''){
  if(!r||busy||historyMode||!loaded||r.id!==selected) return
  const next=items[(items.findIndex(v=>v.id===selected)+1)%items.length]?.id
  busy=true;lockActions()
  try{
    const {paused}=await api('/api/decide',{id:r.id,digest:r.digest,action,reason})
    $('feedback').close()
    if(action==='reject')toast(state.batch?'已记录反馈，等待下一轮处理':paused?'已记录反馈，仅校准评审规则':'已记录原因，正在安排单图修复')
    else toast(r.kind!=='neutral'?'表情已通过':paused?'已通过锚点，恢复后再生成表情':'已通过，15 个表情已排队')
    if(next!==r.id&&selected===r.id) select(next)
    else {selected=null;loaded=false}
  }catch(e){$('feedback').close();toast(e.message)}
  finally{await refresh();busy=false;lockActions();pollLive()}
}
$('approve').onclick=()=>decide(current,'accept')
$('send').onclick=()=>decide(rejected,'reject',$('reason').value.trim())
$('details').onclick=()=>{
  const r=current
  if(!r) return
  panelMode='detail'
  txt('panelTitle','评审详情 · '+r.pid)
  $('content').innerHTML='<h3>原始评审依据</h3><p>'+esc(r.review.evidence)+'</p>'+
    auditChecks(r.review,r.kind)+
    (r.review.inherited?'<h3>锚点已有差异</h3><p>'+esc(r.review.inherited)+'</p>':'')+
    '<h3>本版生成提示词</h3><pre>'+esc(r.prompt)+'</pre><p class="note">'+(r.origin==='recheck'?'沿用原签收图，按本轮规则复评':r.origin==='cache'?'已校验的历史锚点':'本机生成')+' · 评审规范 '+esc(r.spec)+'</p>'
  $('panel').showModal()
}
async function control(action,id){
  try{await api('/api/control',{action,id});await refresh()}
  catch(e){alert(e.message)}
}
const initialSummary=refresh()
setInterval(refresh,5000)
