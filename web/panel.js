// Separate from ordinary sign-off. A choice is always explicit, never preselected.
let pickId=null, pickData=null, pickVersion=null, pickRequest=0, resolving=false, redirectTarget=null
let caseKey='', learningKey=''
const triggers={unsure:'初审存疑',limit:'多轮未定',repeat:'修改建议重复'}
function panelList(){
  if(!state?.panels)return
  txt('caseCount',state.panels.length)
  if(page!=='cases')return
  const cases=state.panels
  const key=JSON.stringify([cases,pickId])
  if(key!==caseKey){
    caseKey=key
    $('caseList').innerHTML=cases.map(x=>'<button class="caseItem '+(pickId===x.id?'chosen':'')+'" data-head="'+x.id+'">'+
      '<img src="/thumb/'+x.id+'" loading="lazy" alt=""><span><b>'+esc(x.pid)+' · '+esc(labelOf(x))+'</b><small>'+triggers[x.cause]+' · '+x.rev+' 版</small></span></button>').join('')||emptyRow('暂无待复核组')
  }
  const learn=JSON.stringify(state.learning)
  if(learn!==learningKey){
    learningKey=learn
    $('learnCount').textContent=state.learning.length
    $('learnList').innerHTML=state.learning.map(x=>'<section class="block"><h3>'+esc(titleOf(x))+
      ' <span class="tag '+(x.action==='accept'?'ok':'red')+'">'+(x.action==='accept'?'人工选回':x.action==='reject'?'单图退回':'全部退回')+'</span></h3>'+
      '<p>原判断 · '+esc(x.evidence)+'</p>'+(x.direction?'<p>修改方向 · '+esc(x.direction)+'</p>':'')+
      (x.analysis?'<p>复盘 · '+esc(x.analysis)+'</p>':'')+
      '<p class="ruleText">'+(x.lesson?'后续评审 · '+esc(x.lesson):x.error?'视觉复盘暂未完成，后台会重试。':'正在提炼本次评审规则…')+'</p>'+
      '<button class="openHistory" data-chain="'+x.id+'">查看版本链 ›</button></section>').join('')||emptyRow('复核后，这里会保留原判断、人工意见和后续评审规则。')
  }
  if(pickId&&!cases.some(x=>x.id===pickId)&&!resolving){
    if($('redirect').open)$('redirect').close()
    showCase(null)
    return
  }
  if(!pickId&&cases.length&&location.hash==='#cases'&&!resolving)showCase(cases[0].id)
}
function showCase(id,learn=false){
  if(!state?.panels)return
  const item=state.panels.find(x=>x.id===id)||state.panels[0]
  const target=learn?'learning':item?'pick-'+item.id:'cases'
  window.history.replaceState(null,'','#'+target)
  $('caseGallery').hidden=learn
  $('learnList').hidden=!learn
  $('caseFoot').hidden=learn||!item
  $('learnTab').classList.toggle('chosen',learn)
  $('groupTab').classList.toggle('chosen',!learn)
  pickId=learn?null:item?.id
  pickVersion=pickData=null
  panelList()
  const serial=++pickRequest
  $('caseMain').scrollTop=0
  if(learn)return
  $('caseGallery').innerHTML=emptyRow(item?'正在读取各版图片…':'没有待复核的图片。存疑或生成满三版的任务会自动出现在这里。')
  updatePick()
  if(!item)return
  api('/api/trail/'+item.id).then(d=>{
    if(serial!==pickRequest||page!=='cases')return
    if(!d.audits.some(x=>x.head===item.id&&!x.action))return refresh()
    pickData=d
    const head=d.versions.find(x=>x.id===item.id)
    const cards=d.versions.filter(v=>v.digest&&v.verdict).reverse().map(v=>{
      const ai=v.verdict, fix=v.repair?.review?.fix||ai.fix
      const reason=v.reason||ai.evidence
      const verdict=v.decision==='reject'?'人工退回':ai.verdict==='unsure'?'初审存疑':ai.verdict==='pass'?'初审通过':'评审退回'
      return '<section class="choice" data-ver="'+v.id+'"><div class="cardTop"><b>V'+v.rev+(v.id===head.id?' · 最新':'')+'</b><span class="tag '+(verdict==='初审通过'?'ok':verdict==='初审存疑'?'blue':'red')+'">'+verdict+'</span></div>'+
        '<button class="cardPic" data-zoom="/candidate/'+v.id+'" aria-label="放大 V'+v.rev+'"><img loading="lazy" src="/candidate/'+v.id+'" alt="候选 V'+v.rev+'"></button>'+
        '<button class="selectVersion" aria-pressed="false" data-select="'+v.id+'">选择 V'+v.rev+'</button>'+
        '<p>'+esc(reason)+'</p>'+(v.reason?'<p class="note">原初审 · '+esc(ai.evidence)+'</p>':'')+
        (v.repair?.review?.lesson?'<p class="note">复核重点 · '+esc(v.repair.review.lesson)+'</p>':'')+
        (fix?'<details><summary>修改建议</summary><p>'+esc(fix.replace(/^REPLACE: /,''))+'</p></details>':'')+'</section>'
    }).join('')
    const ref=(label,path)=>'<button class="caseRef" data-zoom="/'+path+'/'+head.id+'"><img src="/'+path+'/'+head.id+'" alt="'+label+'"><small>'+label+'</small></button>'
    $('caseGallery').innerHTML='<div class="caseIntro"><div>'+ref('原图','source')+(head.parent?ref('锚点','anchor'):'')+'</div><div><h1>'+esc(head.pid)+' · '+esc(labelOf(head))+'</h1>'+
      '<p>'+triggers[item.cause]+' · '+head.rev+' 版 · 已暂停本组重绘</p><button class="openHistory" data-chain="'+head.id+'">逐版对照与提示词 ›</button></div></div>'+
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
    if(action==='redirect')toast(paused?'已记录修改方向，仅校准评审规则':'已提交修改方向，开始复核并重绘本组')
    else toast(v.parent?'已通过 V'+v.rev:'已通过锚点 V'+v.rev+(paused?'，恢复后再生成表情':'，15 个表情已排队'))
    await refresh()
    if(page==='cases'&&head===pickId)showCase(null)
  }catch(e){toast(e.message);$('redirect').close();await refresh()}
  finally{resolving=false;updatePick();panelList();pollLive()}
}
