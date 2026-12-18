// Separate from ordinary sign-off. A choice is always explicit, never preselected.
let pickId=null, pickData=null, pickVersion=null, pickRequest=0, resolving=false, redirectTarget=null
let caseKey='', learningKey=''
let policyKey=''
const ruleDrafts=new Map()
function customEditor(x){
  const chosen=x.choice==='custom'
  const draft=ruleDrafts.get(x.key)
  const text=draft?.text??x.custom??''
  const stale=draft&&draft.revision!==x.revision
  const label=chosen?'更新自定义规则':'采用自定义规则'
  const disabled=!text.trim()||(chosen&&text.trim()===x.custom)
  return '<div class="customRule'+(chosen?' adopted':'')+'">'+
    '<label><b>自定义规则'+(chosen?'　✓ 已选':'')+'</b>'+
    '<textarea rows="2" maxlength="500" data-editor="'+esc(x.key)+'" data-revision="'+x.revision+'" aria-label="'+esc(x.title)+'的自定义规则" placeholder="两个选项都不合适？写下你希望如何判定、哪些情况可以放行。">'+esc(text)+'</textarea></label>'+
    '<div class="ruleActions"><span class="ruleHint">'+(stale?'策略已更新，草稿已保留，请核对后再提交。':chosen?'已用于后续评审，修改后请再次保存。':'仅对本条策略的适用范围生效。')+'</span>'+
    '<small>'+text.length+' / 500</small><button class="primary" data-rule="'+esc(x.key)+'" data-revision="'+x.revision+'" data-choice="custom" '+(disabled?'disabled':'')+'>'+label+'</button></div></div>'
}
$('policyList').addEventListener('input',e=>{
  const input=e.target
  if(!input.matches('textarea[data-editor]'))return
  const x=state.policies.find(row=>row.key===input.dataset.editor)
  if(!x)return
  const box=input.closest('.customRule')
  const text=input.value
  const unchanged=text===(x.custom||'')
  if(unchanged)ruleDrafts.delete(x.key)
  else ruleDrafts.set(x.key,{text,revision:+input.dataset.revision})
  box.querySelector('small').textContent=text.length+' / 500'
  box.querySelector('button').disabled=!text.trim()||(x.choice==='custom'&&text.trim()===x.custom)
  box.querySelector('.ruleHint').textContent=unchanged?(x.choice==='custom'?'当前规则已生效':'仅对本条策略的适用范围生效。'):'草稿未提交，当前评审规则不变。'
})
const countLabel=x=>'Agent 驳回 '+x.failures+' 次'
function checkHistory(r){
  return (r.checks||[]).map(x=>{
    const v=x.previous
    const tag={fail:'驳回',pass:'通过',unsure:'存疑'}[v.verdict]
    return '<details class="checkAudit"><summary>复评前 · '+tag+'　'+(x.completed?'已复评':'等待复评')+'</summary><p>'+esc(v.evidence)+'</p>'+(v.fix?'<p>原建议 · '+esc(v.fix)+'</p>':'')+'</details>'
  }).join('')
}
function policyPreview(x){
  if(x.choice||!x.examples.length)return ''
  const first=x.examples[0]
  function picture(route,label){
    const src='/'+route+'/'+first.id
    return '<button data-zoom="'+src+'"><img loading="lazy" src="'+src+'" alt="'+label+'"><span>'+label+'</span></button>'
  }
  return '<div class="rulePreview">'+picture('source','输入照片')+(first.kind==='neutral'?'':picture('anchor','已通过锚点'))+
    picture('candidate',esc(titleOf(first)))+'</div>'
}
function renderPolicies(){
  const rows=state.policies||[], pending=rows.filter(x=>!x.choice).length
  txt('policyCount',pending?pending+' 待选':rows.length?'已确认':'暂无')
  $('policyLink').hidden=!pending
  txt('policyLink',pending+' 项策略待选 ›')
  const r=state.rechecks
  $('recheckMeter').innerHTML='<b>第 6 次驳回后由 Agent 择优，仍标注未通过</b><small>同一版只计一次。通过后正常验收。</small>'+
    (r?.total?'<div>存量复评　'+r.done+' / '+r.total+'</div><progress value="'+r.done+'" max="'+r.total+'"></progress><small>'+
    (r.active?r.active+' 张复评中 · ':'')+r.passed+' 张转待验收'+(r.blocked?' · '+r.blocked+' 张异常':'')+'</small>':'')
  const key=JSON.stringify(rows)
  if(policyKey===key)return
  policyKey=key
  const focus=document.activeElement
  const editing=focus?.dataset.editor
  const scroll=$('caseMain').scrollTop
  const start=focus?.selectionStart,end=focus?.selectionEnd
  $('policyList').innerHTML='<h1>评审策略选择</h1><p>你可以沿用原规则、采用新规则，或直接写下判定标准。保存后从下一批评审生效，已签收的图片不变。</p>'+
    rows.map(x=>{
      const option=(v,label,text)=>'<button class="ruleOption" data-rule="'+esc(x.key)+'" data-revision="'+x.revision+'" data-choice="'+v+'" aria-pressed="'+(x.choice===v)+'" '+(x.choice===v?'disabled':'')+'><b>'+label+(x.choice===v?'　✓ 已选':'')+'</b><span>'+esc(text)+'</span></button>'
      return '<section class="block"><h3>'+esc(x.title)+' <span class="tag '+(x.choice?'ok':'blue')+'">'+(x.choice?'已确认':'待选择')+'</span></h3><p>'+esc(x.scope==='expressions'?'全部表情':labelOf({kind:x.scope}))+' · '+esc(x.why)+'</p>'+policyPreview(x)+'<div class="rulePair">'+option('old','沿用原规则',x.baseline)+option('new','采用新规则',x.proposal)+'</div>'+
        customEditor(x)+'<div class="ruleSources"><small>'+x.total+' 条相关反馈</small>'+x.examples.map(j=>'<button data-chain="'+j.id+'" title="查看版本链"><img src="/thumb/'+j.id+'" alt="">'+esc(titleOf(j))+' ›</button>').join('')+'</div></section>'
    }).join('')+(rows.length?'':emptyRow('还没有需要选择的策略。'))
  if(editing){
    const input=Array.from($('policyList').querySelectorAll('textarea')).find(t=>t.dataset.editor===editing)
    if(input){
      input.focus({preventScroll:true})
      input.setSelectionRange(start,end)
      $('caseMain').scrollTop=scroll
    }
  }
}
function panelList(){
  if(!state?.panels)return
  txt('caseCount',state.panels.length)
  renderPolicies()
  if(page!=='cases')return
  drawCriteria()
  const cases=state.panels
  const key=JSON.stringify([cases,pickId])
  if(key!==caseKey){
    caseKey=key
    $('caseList').innerHTML=cases.map(x=>'<button class="caseItem '+(pickId===x.id?'chosen':'')+'" data-head="'+x.id+'">'+
      '<img src="/thumb/'+(x.best||x.id)+'" loading="lazy" alt=""><span><b>'+esc(x.pid)+' · '+esc(labelOf(x))+'</b><small>'+countLabel(x)+' · '+x.rev+' 版</small></span></button>').join('')||emptyRow('暂无待复核组')
  }
  if(pickData&&cases.some(x=>x.id===pickId&&x.best&&!pickData.displayedBest)&&!resolving&&!pickVersion)return showCase(pickId)
  const learn=JSON.stringify(state.learning)
  if(learn!==learningKey){
    learningKey=learn
    $('learnCount').textContent=state.learning.length
    $('learnList').innerHTML=state.learning.map(x=>'<section class="block"><h3>'+esc(titleOf(x))+
      ' <span class="tag '+(x.action==='accept'?'ok':'red')+'">'+(x.action==='accept'?'人工选回':x.action==='reject'?'单图退回':'全部退回')+'</span></h3>'+
      '<p>原判断 · '+esc(x.evidence)+'</p>'+(x.direction?'<p>修改方向 · '+esc(x.direction)+'</p>':'')+
      (x.analysis?'<p>复盘 · '+esc(x.analysis)+'</p>':'')+
      '<p class="ruleText">'+(x.lesson?'复盘建议 · '+esc(x.lesson):x.error?'视觉复盘暂未完成，后台会重试。':'正在提炼本次评审规则…')+'</p>'+
      '<button class="openHistory" data-chain="'+x.id+'">查看版本链 ›</button></section>').join('')||emptyRow('复核后，这里会保留原判断、人工意见和后续评审规则。')
  }
  if(pickId&&!cases.some(x=>x.id===pickId)&&!resolving){
    if($('redirect').open)$('redirect').close()
    showCase(null)
    return
  }
  if(!pickId&&cases.length&&location.hash==='#cases'&&!resolving)showCase(cases[0].id)
}
function showCase(id,learn=false,policies=false,criteria=false){
  if(!state?.panels)return
  const item=state.panels.find(x=>x.id===id)||state.panels[0]
  const target=criteria?'criteria':policies?'policies':learn?'learning':item?'pick-'+item.id:'cases'
  window.history.replaceState(null,'','#'+target)
  $('criteriaList').hidden=!criteria
  $('criteriaTab').classList.toggle('chosen',criteria)
  $('policyList').hidden=!policies
  $('policyTab').classList.toggle('chosen',policies)
  $('caseGallery').hidden=criteria||learn||policies
  $('learnList').hidden=!learn
  $('caseFoot').hidden=criteria||learn||policies||!item
  $('learnTab').classList.toggle('chosen',learn)
  $('groupTab').classList.toggle('chosen',!criteria&&!learn&&!policies)
  pickId=criteria||learn||policies?null:item?.id
  pickVersion=pickData=null
  panelList()
  const serial=++pickRequest
  $('caseMain').scrollTop=0
  if(criteria||learn||policies)return
  $('caseGallery').innerHTML=emptyRow(item?'正在读取各版图片…':'没有待复核的图片。同一组累计被 Agent 驳回至少 6 次，且最新版仍被驳回时才进入这里。')
  updatePick()
  if(!item)return
  api('/api/trail/'+item.id).then(d=>{
    if(serial!==pickRequest||page!=='cases')return
    if(!d.audits.some(x=>x.head===item.id&&!x.action))return refresh()
    pickData=d
    pickData.displayedBest=item.best
    const head=d.versions.find(x=>x.id===item.id)
    const best=d.versions.find(x=>x.id===item.best)
    const start=state.batch?d.versions.find(v=>v.origin==='recheck')?.rev:0
    const choices=d.versions.filter(v=>v.digest&&v.verdict&&v.rev>=(start||0))
    const cards=choices.reverse().map(v=>{
      const ai=v.verdict, fix=v.repair?.review?.fix||ai.fix
      const reason=v.reason||ai.evidence
      const verdict=v.id===item.best?'最佳 · 未通过':v.decision==='reject'?'人工退回':ai.verdict==='unsure'?'初审存疑':ai.verdict==='pass'?'初审通过':'评审退回'
      return '<section class="choice" data-ver="'+v.id+'"><div class="cardTop"><b>V'+v.rev+(v.id===head.id?' · 最新':v.origin==='recheck'?' · 原签收图':'')+'</b><span class="tag '+(verdict==='初审通过'?'ok':verdict==='初审存疑'?'blue':'red')+'">'+verdict+'</span></div>'+
        '<button class="cardPic" data-zoom="/candidate/'+v.id+'" aria-label="放大 V'+v.rev+'"><img loading="lazy" src="/candidate/'+v.id+'" alt="候选 V'+v.rev+'"></button>'+
        '<button class="selectVersion" aria-pressed="false" data-select="'+v.id+'">选择 V'+v.rev+'</button>'+
        '<p>'+esc(reason)+'</p>'+(v.reason?'<p class="note">原初审 · '+esc(ai.evidence)+'</p>':'')+
        (v.repair?.review?.lesson?'<p class="note">复核重点 · '+esc(v.repair.review.lesson)+'</p>':'')+
        checkHistory(v)+auditChecks(ai,v.kind)+(fix?'<details><summary>修改建议</summary><p>'+esc(fix.replace(/^REPLACE: /,''))+'</p></details>':'')+'</section>'
    }).join('')
    const ref=(label,path)=>'<button class="caseRef" data-zoom="/'+path+'/'+head.id+'"><img src="/'+path+'/'+head.id+'" alt="'+label+'"><small>'+label+'</small></button>'
    $('caseGallery').innerHTML='<div class="caseIntro"><div>'+ref('原图','source')+(head.parent?ref('锚点','anchor'):'')+'</div><div><h1>'+esc(head.pid)+' · '+esc(labelOf(head))+'</h1>'+
      '<p>'+countLabel(item)+' · '+choices.length+' 版 · 已暂停本组重绘</p>'+
      (best?'<p><a href="/candidate/'+best.id+'" download="'+esc(head.pid+'-'+head.kind+'-v'+best.rev)+'-未通过.png">下载最佳 V'+best.rev+'（未通过）</a> · '+esc(item.evidence)+'</p>':'<p>未通过，等待 Agent 择优</p>')+'<button class="openHistory" data-chain="'+head.id+'">逐版对照与提示词 ›</button></div></div>'+
      '<div class="choices">'+cards+'</div>'
    updatePick()
  }).catch(e=>{if(serial===pickRequest)$('caseGallery').textContent=e.message})
}
function updatePick(){
  const v=pickData?.versions.find(x=>x.id===pickVersion)
  const item=state.panels.find(x=>x.id===pickId)
  $('selectPass').disabled=resolving||!v
  $('noChoice').disabled=resolving||!pickData
  txt('selectPass',v?'通过 V'+v.rev+(v.parent||state.paused?'':' 并生成 15 个表情'):'选中一版后通过')
  txt('pickHint',v?titleOf(v):item?item.pid+' · '+labelOf(item)+'　请选择一版':'')
  for(const b of $('caseGallery').querySelectorAll('[data-select]')){
    const on=Number(b.dataset.select)===pickVersion
    b.setAttribute('aria-pressed',String(on))
    b.closest('.choice').classList.toggle('chosen',on)
    b.textContent=(on?'✓ 已选 V':'选择 V')+pickData.versions.find(x=>x.id===Number(b.dataset.select)).rev
  }
}
$('caseView').onclick=async e=>{
  const b=e.target.closest('button')
  if(!b||resolving)return
  if(b.dataset.head)showCase(+b.dataset.head)
  if(b.dataset.chain)navigate('trail-'+b.dataset.chain)
  if(b.dataset.zoom){$('big').src=b.dataset.zoom;$('viewer').showModal()}
  if(b.dataset.select){
    const id=+b.dataset.select, serial=pickRequest
    try{await b.closest('.choice').querySelector('img').decode()}catch{return toast('图片加载失败，请刷新后重试')}
    if(serial!==pickRequest)return
    pickVersion=pickVersion===id?null:id
    updatePick()
  }
  if(b.id==='criteriaTab')showCase(null,false,false,true)
  if(b.id==='policyTab')showCase(null,false,true)
  if(b.dataset.rule){
    const box=b.closest('section')
    const field=box.querySelector('textarea')
    const choice=b.dataset.choice
    const custom=choice==='custom'?field.value.trim():undefined
    if(choice==='custom'&&!custom)return toast('请输入具体的评审规则')
    b.disabled=true
    field.readOnly=true
    try{
      await api('/api/policy',{key:b.dataset.rule,choice,revision:+b.dataset.revision,custom})
      if(choice==='custom')ruleDrafts.delete(b.dataset.rule)
      toast((choice==='custom'?'自定义规则':'选择')+'已保存，从下一批评审开始使用')
    }catch(e){toast(e.message);b.disabled=false}
    finally{field.readOnly=false}
    await refresh()
  }
  if(b.id==='learnTab')showCase(null,true)
  if(b.id==='groupTab')showCase(pickId)
  if(b.id==='selectPass'&&pickVersion)resolvePanel(pickId,pickData.versions.find(x=>x.id===pickVersion),'accept')
  if(b.id==='noChoice'&&pickData){
    redirectTarget=pickData.versions.find(x=>x.id===pickId)
    txt('directionFor',titleOf(redirectTarget)+' 及此前各版')
    $('direction').value=''
    $('sendDirection').disabled=true
    $('redirect').showModal()
    $('direction').focus()
  }
}
$('direction').oninput=()=>$('sendDirection').disabled=resolving||!$('direction').value.trim()
$('sendDirection').onclick=()=>resolvePanel(redirectTarget.id,redirectTarget,'redirect',$('direction').value.trim())
async function resolvePanel(head,v,action,direction=''){
  if(!v||resolving||head!==pickId)return
  resolving=true
  $('sendDirection').disabled=true
  updatePick()
  try{
    const {paused}=await api('/api/resolve',{head,id:v.id,digest:v.digest,action,direction})
    $('redirect').close()
    if(action==='redirect')toast(state.batch?'已记录修改方向，等待下一轮处理':paused?'已记录修改方向，仅校准评审规则':'已提交修改方向，开始复核并重绘本组')
    else toast(v.parent?'已通过 V'+v.rev:'已通过锚点 V'+v.rev+(paused?'，恢复后再生成表情':'，15 个表情已排队'))
    await refresh()
    if(page==='cases'&&head===pickId)showCase(null)
  }catch(e){toast(e.message);$('redirect').close();await refresh()}
  finally{resolving=false;updatePick();panelList();pollLive()}
}

function auditChecks(review,kind){
  const c=review?.checks
  if(!c)return ''
  const label=kind==='crying'?'主泪珠 '+c.count+' · 散滴 '+c.drops:'外围符号 '+(c.count<0?'待核对':c.count)
  const titles={face:'表情与嘴形',symbols:'符号与位置',edges:'贴纸边缘',identity:'人物与穿戴'}
  return '<details class="checkAudit"><summary>逐项评审 · '+label+' · '+esc(review.criteria||'')+'</summary>'+
    Object.entries(titles).map(([key,title])=>'<p><b>'+title+' · '+(c[key].ok?'符合':'待修正')+'</b>　'+esc(c[key].evidence)+'</p>').join('')+'</details>'
}
let criteriaKey='',loadingChecks=false
async function drawCriteria(){
  if(loadingChecks||page!=='cases'||$('criteriaList').hidden)return
  loadingChecks=true
  try{
    const rows=await api('/api/criteria')
    if(page!=='cases'||$('criteriaList').hidden)return
    const key=JSON.stringify([rows,state.anchorsFrozen,state.counts.a_approved])
    if(key===criteriaKey)return
    const old=$('criteriaList').querySelector('details[open]')?.dataset.kind
    const list=Object.entries(rows).sort((a,b)=>b[1].returns-a[1].returns)
    const top=old||list[0][0]
    const note=state.anchorsFrozen?'锚点已停止新增。当前使用 '+(state.counts.a_approved||0)+' 张已签收锚点。':''
    $('criteriaList').innerHTML='<h1>表情评审规则</h1><p>'+note+' 退回后，同类图片立即增加对应部位的检查。改变通过标准的建议仍需在 <a href="#policies">策略选择</a> 中确认。规则冲突时以最新选择为准。</p>'+
      list.map(([kind,r])=>{
        const plan=r.plan
        const picked=plan.active.filter(a=>a.selected)
        const examples=[...new Set(Object.values(r.examples).flat())].sort((a,b)=>b-a).slice(0,5)
        const section=(title,items)=>items.length?'<h3>'+title+'</h3><ul>'+items.map(s=>'<li>'+esc(s)+'</li>').join('')+'</ul>':''
        return '<details class="block" name="focusKind" data-kind="'+kind+'" '+(top===kind?'open':'')+'><summary><b>'+esc(state.labels[kind])+'</b><small>人工退回 '+r.returns+' 次</small></summary><p>'+esc(plan.inspect)+'</p>'+
          section('已确认的规则',picked.map(a=>a.selected))+
          section('根据退回意见重点检查',plan.focus)+
          section('复盘时补充的观察条件',plan.active.filter(a=>!a.selected).map(a=>a.reason||a.relaxed))+
          '<div class="ruleSources"><small>规则版本 '+esc(r.stamp)+'</small>'+examples.map(id=>'<button data-chain="'+id+'">案例 #'+id+' ›</button>').join('')+'</div></details>'
      }).join('')
    criteriaKey=key
  }catch(e){toast(e.message)}
  finally{loadingChecks=false}
}
