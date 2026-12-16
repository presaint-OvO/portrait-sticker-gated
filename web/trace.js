// Version history is read-only. Only a pending item in the inbox can be signed off.
let page='inbox', liveState, activityKey='', trace, focus, compare, list=[], cursor='', more=false
let loadedTotal=-1, fetching=false, listRequest=0, traceRequest=0, traceSignature='', searchTimer
const navIds=['inbox','history','returns','monitor','cases']
const stateName={queued:'等待生成',rendering:'正在生成',review:'等待初审',reviewing:'正在评审',pending:'待验收',approved:'人工通过',rejected:'评审退回',held:'冷却中',blocked:'处理异常'}
Object.assign(stateName,{anchor_hold:'锚点生成已停',anchor_review_hold:'锚点复评暂缓',panel:'待复核',parked:'暂停重绘',archived:'已归档'})
const labelOf = r => state?.labels[r.kind]||r.kind
const statusOf = r => r.decision==='reject'?'人工退回':(stateName[r.state]||'处理中')
const colorOf = r => r.decision==='reject'||r.state==='rejected'?'red':r.state==='approved'?'ok':r.state==='pending'?'blue':''
const titleOf = r => r.pid+' · '+labelOf(r)+' · V'+r.rev
const formatTime=(n,date=false)=>n?new Date(n*1000).toLocaleString('zh-CN',{...(date?{month:'2-digit',day:'2-digit'}:{}),hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}):''
const elapsed=secs=>secs>=3600?Math.floor(secs/3600)+' 小时 '+Math.floor(secs%3600/60)+' 分':secs>=60?Math.floor(secs/60)+' 分 '+secs%60+' 秒':Math.max(0,secs)+' 秒'
const tag=r=>'<span class="tag '+colorOf(r)+'">'+statusOf(r)+'</span>'
function switchTo(key){
  page=key
  for(const id of navIds) $(id).classList.toggle('on',id===key)
  $('layout').hidden=key!=='inbox'&&key!=='history'
  $('caseView').hidden=key!=='cases'
  $('traceView').hidden=key!=='returns'
  $('liveView').hidden=key!=='monitor'
  if(key==='monitor'&&liveState&&state) showLive(liveState)
  if(key==='inbox'||key==='history') mode(key==='history')
}
function navigate(key){
  if(location.hash==='#'+key) readLocation()
  else location.hash=key
}
function readLocation(){
  if(!state) return
  const hash=location.hash.slice(1)
  if(hash==='cases'||hash==='learning'||hash==='policies'||hash==='criteria'||/^pick-\d+$/.test(hash)){
    switchTo('cases')
    showCase(Number(hash.split('-')[1]),hash==='learning',hash==='policies',hash==='criteria')
    return
  }
  if(hash==='monitor'){switchTo('monitor');return}
  if(hash==='returns'||/^trail-\d+$/.test(hash)){
    switchTo('returns')
    focus=hash==='returns'?null:Number(hash.split('-')[1])
    if(focus) openTrail(focus)
    fetchList(false)
    return
  }
  switchTo(hash==='history'?'history':'inbox')
}
for(const id of navIds) $(id).onclick=()=>navigate(id)
$('run').onclick=$('strip').onclick=()=>navigate('monitor')
$('chain').onclick=()=>{if(current)navigate('trail-'+current.id)}
$('pauseBtn').onclick=async e=>{
  if(!state||switching||e.detail>1)return
  const action=state.paused?'resume':'pause'
  switching=true
  ++modeRevision
  ++req
  $('pauseBtn').disabled=true
  try{
    const {paused}=await api('/api/control',{action})
    ++req
    setGenerationMode(paused)
    if(liveState)showLive({...liveState,paused})
    toast(state.batch?(paused?'本轮已暂停，已提交任务会收尾':'仅继续本轮任务'):paused?'已暂停生成，继续根据反馈校准评审规则':'已恢复生成，继续处理保留的任务')
  }catch(e){toast('状态切换失败 · '+e.message)}
  finally{
    switching=false
    ++modeRevision
    await Promise.all([refresh(),pollLive()])
    $('pauseBtn').disabled=state.batch?.mode==='done'
  }
}
window.addEventListener('hashchange',readLocation)
const emptyRow=s=>'<p class="note">'+esc(s)+'</p>'
const markupCache=new WeakMap()
function change(el,html){
  if(markupCache.get(el)!==html){el.innerHTML=html;markupCache.set(el,html)}
}
function showLive(d){
  const a=d.active, gen=a.filter(j=>j.state==='rendering'), judge=a.filter(j=>j.state==='reviewing')
  const g=gen.find(x=>x.operation.startsWith('图像')||x.operation.startsWith('GPU 正在'))||gen[0]
  const online=state.online
  txt('failCount',d.rejected)
  const limits=[]
  if(state.fresh?.expression>=24)limits.push('表情')
  if(state.fresh?.anchor>=20)limits.push('锚点')
  const backpressure=limits.length&&!d.paused?limits.join('和')+'正在等待初审腾出位置，队列缩短后自动继续生成':''
  const batch=state.batch, done=batch?.mode==='done'
  const message=done?'本轮已截止 · 其余任务保持暂停':batch&&d.paused?'本轮已暂停':d.paused?(gen.length?'生成已暂停 · '+gen.length+' 张收尾中':'生成已暂停 · 仅校准评审规则'):
    !online?'后台离线':g?titleOf(g)+'　'+g.operation:backpressure|| (judge.length?'生成队列等待调度':'等待新任务')
  const progress=batch?'放行 '+batch.ready+' / '+batch.total+'　'+judge.length+' 张评审中':d.paused?(!online?'后台离线':d.learning?d.learning+' 条反馈待完成':'可继续验收和复核'):
    gen.length+' 张生成中　'+judge.length+' 张评审中'
  const mini='<span class="miniSpin"></span><b>'+esc(message)+'</b><span>'+esc(progress)+'</span>'+(page==='monitor'||d.paused?'':'<strong>实时进度 ›</strong>')
  change($('strip'),mini)
  if(page!=='monitor') return
  txt('stamp',formatTime(d.now)+' 更新 · 每 2 秒刷新 · '+(!online?'后台离线':d.paused?'仅校准评审规则':'后台运行中'))
  function metric(name,num,note,total){
    return '<div class="metric"><small>'+esc(name)+'</small><b>'+num+(total?' <small>/ '+total+'</small>':'')+'</b><small>'+esc(note)+'</small></div>'
  }
  const e=d.totals.find(t=>!t.anchor)||{}, c=state.counts
  $('batchView').hidden=!batch
  if(batch){
    const n=Object.keys(batch.groups).length, u=batch.upset, st=batch.states
    txt('stamp',formatTime(d.now)+' 更新 · '+(done?'本轮已截止':!online?'后台离线':d.paused?'本轮已暂停':'仅处理选定的 '+n+' 组，结束后自动停止'))
    change($('metrics'),(batch.retry?metric('已签收整组',batch.signed,'每组签满 15 张后自动拼成 4×4',n):metric('烦躁已放行',(u.pending||0)+(u.approved||0),'优先生成 · '+(u.panel||0)+' 组待选版',n))+
      metric('全部表情已放行',batch.complete,'每组 15 个表情',n)+
      metric('本轮已放行',batch.ready,'实际出图 '+batch.rendered+' 张，含重绘',batch.total)+
      metric('本轮待验收 / 多版复核',(st.pending||0)+' / '+(st.panel||0),(st.review||0)+' 等评审 · '+(st.queued||0)+' 等出图 · '+(st.blocked||0)+' 异常'))
    change($('batchGroups'),Object.entries(batch.groups).map(([pid,k])=>{
      const ready=(k.pending||0)+(k.approved||0)
      const label=[(k.approved||0)+' 已签收',k.panel?k.panel+' 待选版':'',k.blocked?k.blocked+' 异常':'',k.feedback?k.feedback+' 已退回':'',k.pending?k.pending+' 待签收':''].filter(Boolean).join(' · ')
      const sheet=batch.sheets?.includes(pid)
      return '<button data-person="'+esc(pid)+'" '+(k.pending||k.panel||sheet?'':'disabled')+'><b>'+esc(pid)+'</b><span>'+ready+' / 15</span><progress max="15" value="'+ready+'"></progress><small>'+esc(label+(sheet?' · 下载 4×4':''))+'</small></button>'
    }).join(''))
  }else change($('metrics'),metric(state.anchorsFrozen?'已签收锚点 · 停止新增':'锚点已通过',c.a_approved||0,state.anchorsFrozen?'只使用已签收的锚点生成表情':(c.a_pending||0)+' 张待验收 · '+state.waiting+' 张等外观描述',state.anchorsFrozen?0:state.total)+
    metric('已生成首版表情',e.done||0,'人工已通过 '+(c.e_approved||0)+' 张',e.total)+
    metric('近 15 分钟生成',d.stats.review?.n||0,'其中 '+(d.stats.review?.firsts||0)+' 张是首版表情')+
    metric('待验收 / 多版复核',state.pending.length+' / '+(state.panels?.length||0),(state.states.review||0)+' 张等评审 · '+(state.states.queued||0)+' 张等生成'))
  txt('gpuLine',d.gpu?'共享 GPU 共 '+d.gpu.total+' 个作业，本站 '+d.gpu.own+' 个':'GPU 队列暂时不可用')
  txt('critics',batch&&d.paused?(done?'已截止':'已暂停'):d.paused?'普通初审已暂停 · '+d.learning+' 条反馈待完成':judge.length+' 张 · 原图与候选图比对')
  const row=(j,op,age='')=>'<button class="job" data-job="'+j.id+'"><b>'+esc(titleOf(j))+'</b><span>'+esc(op)+'</span><small>'+esc(age)+'</small></button>'
  for(const [dest,group] of [['generating',gen],['judging',judge]]){
    const extra=dest==='generating'&&d.paused?emptyRow(gen.length?'只完成已经开始的任务，不再领取新图。':'首版和重绘均已暂停。'):
      dest==='generating'&&backpressure?emptyRow(backpressure):''
    const html=group.map(j=>row(j,j.operation,elapsed(d.now-j.updated))).join('')
    change($(dest),html+extra||emptyRow('当前无在途任务'))
  }
  change($('reviewLearning'),(state.learning||[]).filter(j=>!j.lesson&&j.action==='accept').map(j=>row(j,j.error?'复盘等待重试':'人工选回复盘 · 核对原拦截点',elapsed(d.now-j.decided))).join(''))
  txt('queueHint',batch?(done?'本轮已截止':'仅限本轮，烦躁优先'):d.paused?'已保留，恢复生成后继续':'按当前优先级预览，调度时会轮换')
  const hold=d.deferred||{}
  const retained=(state.states.queued||0)+' 张已排队 · '+(hold.expressions||0)+' 张锚点待派发表情 · '+((hold.repair||0)+(hold.redraw||0))+' 张待修复'
  change($('upNext'),done?emptyRow('没有后续生成任务'):d.paused?emptyRow(retained):d.queue.map(j=>row(j,j.rev>1?'局部重绘':'首次生成')).join('')||emptyRow('暂时没有可调度任务'))
  change($('reviewNext'),d.waiting.map(j=>row(j,j.reason?'处理人工意见':d.paused?'初审已暂停':j.recheck?'等候独立复评':'等待评审',elapsed(d.now-j.updated))).join('')||emptyRow('没有积压'))
  change($('caution'),d.attention.map(j=>'<div class="line">'+row(j,j.error?.startsWith('Command [')?'评审超时，将单独重试':j.error||'冷却至 '+formatTime(j.due))+
    (['held','blocked'].includes(j.state)?'<button data-retry="'+j.id+'">立即重试</button>':'')+'</div>').join('')||emptyRow('暂无异常或冷却任务'))
  let key=JSON.stringify(d.timeline)
  if(key!==activityKey){
    activityKey=key
    $('activity').innerHTML=d.timeline.map(j=>{
      const returned=j.decision==='reject'&&j.at===j.decided&&j.state==='review'
      const action=j.recheck&&j.state==='review'?'排队复评':returned?'人工退回':j.state==='rejected'&&j.calibrated?'规则已校准':j.state==='review'?(j.decision==='reject'&&j.at>j.decided?'等待修复':'生成完成'):j.state==='pending'?'初审通过':stateName[j.state]
      return '<button class="event" data-job="'+j.id+'"><small>'+formatTime(j.at)+'</small><b>'+esc(titleOf(j))+'</b><span class="tag '+(returned?'red':colorOf({...j,decision:null}))+'">'+action+'</span></button>'
    }).join('')||emptyRow('正在收集记录')
  }
}
$('liveView').addEventListener('click',async e=>{
  const b=e.target.closest('button')
  if(b?.dataset.person){
    const pid=b.dataset.person
    const j=state.pending.find(r=>r.pid===pid), choice=state.panels.find(r=>r.pid===pid)
    if(j){window.history.replaceState(null,'','#inbox');switchTo('inbox');select(j.id)}
    else if(choice)navigate('pick-'+choice.id)
    else if(state.batch?.sheets?.includes(pid))location.href='/sheet/'+encodeURIComponent(pid)
    return
  }
  if(b?.dataset.job)navigate((state.panels?.some(p=>p.id===+b.dataset.job)?'pick-':'trail-')+b.dataset.job)
  if(b?.dataset.retry){await control('retry',Number(b.dataset.retry));await pollLive()}
})
let started=false,ticks=0
async function pollLive(){
  if(fetching||switching)return
  const version=modeRevision
  fetching=true
  try{
    const d=await api('/api/live')
    if(!state||version!==modeRevision)return
    liveState=d
    setGenerationMode(d.paused)
    if(!started){
      started=true
      for(const [key,lab] of Object.entries(state.labels)) $('kind').add(new Option(lab,key))
      if(location.hash)readLocation()
    }
    showLive(d)
    if(page==='returns'){
      if(d.rejected!==loadedTotal)fetchList(false,true)
      if(focus&&++ticks%2===0)openTrail(focus,true)
    }
  }catch(e){
    markupCache.delete($('strip'))
    txt('stamp','实时连接中断，正在重试')
    txt('strip','实时连接中断 · 点击查看')
  }finally{fetching=false}
}
function search(){
  clearTimeout(searchTimer)
  searchTimer=setTimeout(()=>{if(page!=='returns')return;focus=null;trace=null;compare=null;window.history.replaceState(null,'','#returns');fetchList(false)},180)
}
$('keyword').oninput=search
$('who').onchange=$('kind').onchange=search
async function fetchList(append=false,preserve=false){
  const serial=++listRequest
  const params=new URLSearchParams({who:$('who').value,kind:$('kind').value,pid:$('keyword').value.trim()})
  if(append&&cursor)params.set('before',cursor)
  try{
    const d=await api('/api/rejected?'+params)
    if(serial!==listRequest||page!=='returns')return
    loadedTotal=liveState?.rejected??-1
    const prev=list
    list=append?[...list,...d.rows]:d.rows
    if(preserve&&prev.length>40){
      const seen=new Set(list.map(x=>x.id))
      list.push(...prev.filter(x=>!seen.has(x.id)))
    }
    const last=list.at(-1)
    cursor=last?last.stamp+'-'+last.id:''
    more=list.length<d.total
    txt('matched',d.total+' 条')
    renderRejects()
    if(!focus&&list.length)choose(list[0].id)
    if(!focus&&!list.length)$('trail').innerHTML=emptyRow('没有匹配的退回记录。试试其他编号或筛选条件。')
  }catch(e){toast(e.message)}
}
function renderRejects(){
  const rail=$('rejectList')
  rail.innerHTML=list.map(r=>'<button class="failure" data-job="'+r.id+'"><img src="/thumb/'+r.id+'" alt="" loading="lazy"><span><b>'+esc(r.pid)+' · '+esc(labelOf(r))+'</b><small class="'+(r.decision?'human':'')+'">'+(r.decision==='reject'?'人工退回':r.decision==='accept'?'人工选回':'评审退回')+' · V'+r.rev+'</small><small>'+esc(r.evidence)+'</small></span></button>').join('')+
    (more?'<button id="loadMore">查看更多退回记录</button>':'')
  markList()
}
function markList(){
  for(const b of $('rejectList').children)b.classList.toggle('chosen',+b.dataset.job===focus)
}
function choose(id){
  window.history.replaceState(null,'','#trail-'+id)
  focus=id
  markList()
  openTrail(id)
}
$('rejectList').onclick=e=>{
  const b=e.target.closest('button')
  if(b?.dataset.job)choose(+b.dataset.job)
  if(b?.id==='loadMore')fetchList(true)
}
async function openTrail(id,quiet=false){
  const serial=++traceRequest
  if(!quiet){trace=null;compare=null;traceSignature='';$('trail').innerHTML=emptyRow('正在读取版本…')}
  try{
    const d=await api('/api/trail/'+id)
    if(serial!==traceRequest||focus!==id||page!=='returns')return
    const sig=JSON.stringify([d.family,d.focus,d.audits,state.paused])
    if(sig===traceSignature)return
    traceSignature=sig;trace=d
    const i=d.versions.findIndex(r=>r.id===id)
    if(!compare)compare=d.versions[i+1]?.id||d.versions[i-1]?.id||null
    drawTrail(quiet)
  }catch(e){if(!quiet)$('trail').textContent=e.message}
}
function picture(r,label,source=false){
  const src=source?'/source/':'/candidate/'
  if(!r)return '<article><div><strong>'+label+'</strong></div><p class="waiting">尚无下一版</p></article>'
  const srcRow=source?trace.family.find(x=>x.ready):r
  const available=srcRow&&(source||r.verdict)
  return '<article><div><strong>'+label+'</strong>'+(source?'':tag(r))+'</div>'+
   (available?'<button class="zoomBoard" data-enlarge="'+src+srcRow.id+'"><img src="'+src+srcRow.id+'" alt="'+esc(label)+'"></button>':
   '<p class="waiting">'+(r.state==='held'?'冷却至 '+formatTime(r.due):esc(statusOf(r)))+'<br><small>完成初审后自动显示</small></p>')+'</article>'
}
function drawTrail(quiet=false){
  const root=$('trail'), sc=root.scrollTop, horizontal=$('versions')?.scrollLeft||0
  const expanded=root.querySelector('details[open]')!==null
  const v=trace.versions, r=v.find(item=>item.id===focus), other=v.find(x=>x.id===compare)
  const next=v[r.rev], prev=v[r.rev-2], latest=v.at(-1)
  const repair=r.repair?.review, ai=r.verdict
  const activeCase=trace.audits?.find(x=>!x.action)
  const audit=trace.audits?.find(x=>x.chosen===r.id)
  const stamp=r.decided||r.updated
  const who=r.decision==='reject'?'人工退回原因':ai?.verdict==='fail'?'评审退回原因':'评审依据'
  const label=other?(other.rev===r.rev+1?'修改后':other.rev===r.rev-1?'修改前':'对照版本')+' · V'+other.rev:'修改后'
  const picks=v.filter(x=>x.id!==r.id).map(x=>'<option value="'+x.id+'" '+(x.id===compare?'selected':'')+'>V'+x.rev+' · '+statusOf(x)+'</option>').join('')
  const family=new Map()
  for(const item of trace.family){
    if(family.get(item.kind)?.last.state==='approved')continue
    family.set(item.kind,{last:item,shown:item.ready?item:null})
  }
  const buttons=Array.from(family.values()).map(({last:x,shown:y})=>'<button class="relative '+(x.kind===r.kind?'selected':'')+'" data-job="'+x.id+'">'+
    (y?'<img src="/thumb/'+y.id+'" loading="lazy" alt="">':'<span class="placeholder">…</span>')+'<b>'+esc(labelOf(x))+'</b><small>V'+x.rev+' · '+statusOf(x)+'</small></button>').join('')
  const versions=v.map(x=>'<button data-job="'+x.id+'" class="ver '+colorOf(x)+(x.id===focus?' chosen':'')+'">'+(x.verdict?'<img loading="lazy" src="/thumb/'+x.id+'" alt="">':'')+'<span>V'+x.rev+'<small>'+statusOf(x)+'</small></span></button>').join('')
  const fix=repair?.fix?.replace(/^REPLACE: /,'')
  const note=next?'已生成 V'+next.rev+' 的提示词 · '+statusOf(next):r.state==='panel'?'本组暂停重绘。可从「多版复核」选择任意已评审版本。':
    r.decision==='reject'&&state.paused?(repair?.lesson?'评审规则已校准，恢复生成后再重绘。':'正在根据反馈校准评审规则，暂不重绘。'):
    r.decision==='reject'?'已进入修复队列，等待评审给出修改建议。':prev?'本版已应用 V'+prev.rev+' 的修改建议。':'该版本暂无后续修改。'
  const before=prev?.repair?.review?.fix?.replace(/^REPLACE: /,'')
  root.innerHTML='<div class="trailWrap"><div class="title"><div class="idLine"><h1>'+esc(r.pid)+'</h1><b>'+esc(labelOf(r))+' · V'+r.rev+'</b>'+tag(r)+'</div>'+
    '<div class="row">'+(activeCase?'<button class="primary" data-pick="'+activeCase.head+'">多版复核</button>':'')+(r.state==='pending'?'<button class="primary" id="goInbox">去验收</button>':'')+
    (r.verdict?'<a class="link" href="/pair/'+r.id+'">下载对比图</a>':'')+'</div></div>'+
    '<div class="track"><b>版本链 · '+v.length+' 版 · Agent 驳回 '+trace.failures+' 次</b><div class="row">'+(latest.id!==focus?'<button data-job="'+latest.id+'">查看最新版</button>':'')+(picks?'<label>对照 <select id="compareVersion">'+picks+'</select></label>':'')+'</div></div>'+
    '<div id="versions">'+versions+'</div>'+
    checkHistory(r)+auditChecks(ai,r.kind)+
    (audit?'<p class="auditMessage">'+(audit.action==='accept'?'人工选中本版':'整组退回 · '+esc(audit.direction))+(audit.lesson?'　复盘建议 · '+esc(audit.lesson):'')+'</p>':'')+
    '<div class="triptych">'+picture(r,'输入照片',true)+picture(r,'当前 · V'+r.rev)+(other||r.decision==='reject'||r.state==='rejected'?picture(other,label):'')+'</div>'+
    '<div class="explain"><section class="block"><h3>'+who+' <small>'+formatTime(stamp,true)+'</small></h3><p>'+esc(r.reason||ai?.evidence||statusOf(r))+'</p>'+
    (r.reason&&repair?'<p class="note">复核意见 · '+esc(repair.evidence)+'</p>':'')+
    (r.reason&&ai?'<p class="note">原初审 · '+esc(ai.evidence)+'</p>':'')+
    (ai?.inherited?'<p class="note">锚点已有 · '+esc(ai.inherited)+'</p>':'')+
    (repair?.lesson?'<p class="note">复盘建议 · '+esc(repair.lesson)+'</p>':'')+'</section>'+
    '<section class="block"><h3>'+(fix?'修改建议'+(next?' · V'+r.rev+' → V'+next.rev:''):before?'本版采用的修改建议':'处理进度')+'</h3>'+
    (fix||before?'<p class="fix">'+esc(fix||before)+'</p>':'')+'<p class="note">'+esc(note)+'</p>'+
    (r.error?'<p class="bad">'+esc(r.error)+'</p>':'')+'</section></div>'+
    '<details class="block" '+(expanded?'open':'')+'><summary>实际生成提示词'+(other?' · 版本对照':'')+'</summary>'+
    [r,other].filter(Boolean).map(x=>'<h3>V'+x.rev+' · '+(x.origin==='recheck'?'原签收图复评':x.origin==='cache'?'校验复用':x.digest?'本机生成':'已拟定')+'</h3><pre>'+esc(x.prompt)+'</pre>').join('')+'</details>'+
    '<section class="block"><h3>同一输入的锚点和表情 <small>点击切换版本链</small></h3><div class="family">'+buttons+'</div>'+
    (family.size===1?'<p class="note">'+(state.paused?'已暂停生成。人工通过的锚点将在恢复后派发表情。':'锚点经人工通过后才会创建 15 个表情任务。')+'</p>':'')+'</section></div>'
  root.scrollTop=quiet?sc:0
  if(quiet)$('versions').scrollLeft=horizontal
  else {
    const sel=$('versions').querySelector('.chosen')
    $('versions').scrollLeft=sel.offsetLeft-$('versions').offsetLeft-90
  }
  if($('compareVersion'))$('compareVersion').onchange=e=>{compare=+e.target.value;drawTrail(true)}
}
$('trail').onclick=e=>{
  const b=e.target.closest('button')
  if(!b)return
  if(b.dataset.job)choose(+b.dataset.job)
  if(b.dataset.pick)navigate('pick-'+b.dataset.pick)
  if(b.dataset.enlarge){$('big').src=b.dataset.enlarge;$('viewer').showModal()}
  if(b.id==='goInbox'){
    const id=focus
    window.history.replaceState(null,'','#inbox')
    switchTo('inbox')
    if(items.some(x=>x.id===id))select(id)
    else refresh().then(()=>{if(items.some(x=>x.id===id))select(id)})
  }
}
initialSummary.then(pollLive)
setInterval(pollLive,2000)
