(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const all = selector => [...document.querySelectorAll(selector)];
  const {samples, emotions, fields, offline} = JSON.parse($("catalog").textContent);
  $("catalog").remove();
  const statuses={pass:"通过", unsure:"待定", failed:"失败"};
  const keys={"1":"pass","2":"unsure","3":"failed"};
  const icons={pass:"check",unsure:"unsure",failed:"close"};
  const topic = {
    happy:["笑眼或笑嘴异常","闪星形状不对"], crying:["泪柱或散滴异常","泪水盖住镜框"],
    angry:["怒气符号不对","怒视或咬牙异常"], loving:["眨眼不自然","爱心异常"],
    shy:["腮红不自然","表情像难过"], surprised:["嘴形不像惊讶","感叹号残缺"],
    confused:["问号形状不对","嘴角扭曲"], tired:["闭眼出现眼白","Z 字异常"],
    proud:["表情像生气","闪星形状不对"], emotionally_touched:["泪水变成泪痕","缺少温柔笑意"],
    kissing:["嘴唇过大","爱心位置不对"], upset:["眼型或波浪嘴不对","线团太密或像数字"],
    thinking:["视线或手势不对","气泡或黑点异常"], excited:["眼内出现星星","闪星形状不对"],
    frightened:["眉眼或嘴形不对","脸上泪珠异常","两侧放射线异常"]
  };
  const common = ["表情不准确","五官或肢体异常","人物不像原图","服饰配件变化",
    "镜框或镜片异常","符号数量不对","符号过大或遮挡","白边不完整","画面裁切或杂点"];
  const key = (id,emotion) => id + "/" + emotion;
  const incomplete = r => r?.verdict==="failed" && !r.reason_tags && !r.reason_text;
  const byId = new Map(samples.map(s=>[s.id,s]));
  const groups = [...new Set(samples.map(s=>s.task))];
  const folder = n => "任务 " + String(n).padStart(2,"0");
  const prefix="sticker-gated.annotation.v1.";
  const markLog=prefix+"events";
  const position=prefix+"position."+(offline?"file":"local");
  const marks = new Map();
  const cache = new Map();
  let log=[], revision="", group=samples, index=0, cell=0, back=null, busy=false, loaded=false;
  let photo=null, scope=0, importScope=null, timer=0, synced=false;
  let mirror=null, lastWrite="", memoryOnly=false;
  const current = () => group[index];
  const getMark = (p,c) => marks.get(key(p.id,emotions[c][0]));
  const complete = (p,c) => !!getMark(p,c) && !incomplete(getMark(p,c));
  const count = rows => rows.reduce((n,p)=>n+emotions.filter((_,c)=>complete(p,c)).length,0);
  function node(tag,text="",cls=""){
    const n=document.createElement(tag); n.textContent=text; n.className=cls; return n;
  }
  function notice(text) {
    clearTimeout(timer); $("notice").textContent=text; $("notice").hidden=false;
    timer=setTimeout(()=>$("notice").hidden=true,4800);
  }
  function warn(text="") {
    $("warning").textContent=text; $("warning").hidden=!text;
  }
  function storage(text,bad=false) {
    $("storage").textContent=text; $("storage").classList.toggle("bad",bad);
  }
  function activity() {
    if(!offline || mirror) {
      storage("已同步到本机 CSV");
      $("storage").title="每次判定及改判都写入"+(mirror?.name||"成品目录的标注记录.csv");
    } else {
      storage(memoryOnly?"临时记录，请导出 CSV":"已保存到本浏览器",memoryOnly);
      $("storage").title="请导出 CSV 交付或备份标注结果";
    }
    $("sync-file").textContent=mirror?"停止自动写入 CSV":"自动写入新 CSV…";
  }
  // Single-file mode can only write to a file selected explicitly in this tab.
  async function mirrorHistory() {
    const file=await mirror.getFile();
    if(!lastWrite && file.size) throw Error("请新建空白 CSV，已有文件不会被覆盖。");
    if(await file.text()!==lastWrite) throw Error("CSV 已在其他地方修改，请选择新文件。");
    const text=CSV.serialize(fields,log);
    const out=await mirror.createWritable();
    try {
      await out.write(text);
      await out.close();
    } catch (e) {
      await out.abort().catch(()=>{});
      throw e;
    }
    lastWrite=text.slice(1); // File.text() decodes without the UTF-8 BOM.
  }
  $("sync-file").hidden=!offline || typeof window.showSaveFilePicker!=="function";
  $("sync-file").onclick=async ()=>{
    if(mirror) {mirror=null; activity(); return;}
    busy=true; updateControls();
    try {
      mirror=await window.showSaveFilePicker({suggestedName:"贴纸标注历史.csv",
        types:[{description:"标注历史 CSV",accept:{"text/csv":[".csv"]}}]});
      lastWrite="";
      await mirrorHistory();
      warn(); notice("本页每次提交都会写入 "+mirror.name+"，重新打开网页后需再次选择文件。");
    } catch(e) {
      mirror=null;
      if(e.name!=="AbortError") warn("没有启用 CSV 自动写入。"+e.message);
    } finally {
      busy=false; updateControls(); activity();
    }
  };
  function apply(rows) {
    for(const r of rows) {
      if(byId.get(r.id)?.sheet_sha256===r.sheet_sha256) marks.set(key(r.id,r.emotion),r);
    }
  }
  function offlineLog() {
    return JSON.parse(localStorage.getItem(markLog)||"[]");
  }
  async function start(){
    try {
      if (offline) {
        try {
          log=offlineLog().filter(r=>byId.get(r.id)?.sheet_sha256===r.sheet_sha256);
        } catch (e) {
          memoryOnly=true;
          warn("浏览器存储不可用，请在关闭页面前导出 CSV。");
        }
      } else {
        const response=await fetch("/api/marks",{cache:"no-store"});
        if(!response.ok) throw Error("无法读取标注记录，请检查本机服务");
        const state=await response.json();
        revision=state.revision;
        log=CSV.read(state.csv,samples,emotions).rows;
      }
      apply(log); synced=true; activity();
    } catch (e) {
      storage("保存不可用",true);
      warn("读取失败，请检查权限后刷新。"+e.message);
    }
    $("task").add(new Option("全部分组","0"));
    for(const n of groups) $("task").add(new Option(folder(n),String(n)));
    const url=new URL(location.href);
    let saved={};
    try { saved=JSON.parse(localStorage.getItem(position)||"{}"); } catch {}
    const task=Number(url.searchParams.get("task") ?? saved.task);
    changeGroup(groups.includes(task)?task:0, saved);
    if(log.length) back=log.at(-1);
    updateControls();
  }
  function updateControls() {
    for (const b of all("[data-verdict]")) b.disabled=!synced || !loaded || busy;
    for (const id of ["sample","task","imports","submit","exports","reason"]) $(id).disabled=busy||!synced;
    $("previous").disabled=busy||!index;
    $("next").disabled=busy||index===group.length-1;
    $("back").disabled=busy||!back;
    $("missing").disabled=busy;
    $("preview").disabled=$("full").disabled=!loaded;
    for (const el of all("button[data-close]")) el.disabled=busy;
  }
  async function store(rows,source) {
    if (!synced || busy) return false;
    busy=true; updateControls(); storage("保存中…");
    if(!memoryOnly) warn();
    try {
      const when=new Date().toISOString();
      let stamp=when;
      if (!offline) {
        const res=await fetch("/api/marks",{method:"POST",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({revision,rows,source})});
        const result=await res.json();
        if(!res.ok) throw Error(result.error||"写入失败");
        revision=result.revision; stamp=result.marked_at;
      }
      const events=rows.map(r=>({...r,marked_at:stamp,source}));
      if(offline && !memoryOnly) {
        try {
          const prior=offlineLog();
          localStorage.setItem(markLog,JSON.stringify(prior.concat(events)));
        } catch {
          memoryOnly=true;
          warn("浏览器无法保存新记录，请在关闭页面前导出 CSV。");
        }
      }
      log=log.concat(events); apply(events);
      if(mirror) {
        try { await mirrorHistory(); }
        catch(e) {
          mirror=null;
          warn("本条已记录，CSV 自动写入已停止。请重新导出标注历史。"+e.message);
        }
      }
      activity();
      return true;
    } catch(e) {
      const msg="未保存，请重试。"+e.message;
      if ($("failure").open) $("error").textContent=msg;
      else warn(msg);
      storage("未保存",true);
      return false;
    } finally {
      busy=false; updateControls();
    }
  }
  function sheetURL(row){
    if (!cache.has(row.id)) {
      let url=row.sheet;
      if (offline) {
        const bin=atob(url.slice(url.indexOf(",")+1));
        url=URL.createObjectURL(new Blob([Uint8Array.from(bin,ch=>ch.charCodeAt(0))],{type:"image/png"}));
      }
      cache.set(row.id,url);
    }
    return cache.get(row.id);
  }
  // The 4x4 sheet has an 8px inset and a caption below each 512px square.
  const crop = i=>[8+i%4*518,8+Math.floor(i/4)*568];
  function sprite(el,tile) {
    const [left,top]=crop(tile);
    const x=left/(2082-512)*100;
    const y=top/(2282-512)*100;
    el.style.setProperty("--pos",x+"% "+y+"%");
  }
  // Smooth the small previews so thin outlines stay legible at grid scale.
  function thumbnail(el,img,i) {
    const canvas=node("canvas");
    const ctx=canvas.getContext("2d");
    if(!ctx || !el.clientWidth) return;
    const scale=img.naturalWidth/2082;
    const [x,y]=crop(i);
    const size=Math.min(512,Math.round(el.clientWidth*devicePixelRatio*1.5));
    canvas.width=canvas.height=size;
    ctx.imageSmoothingQuality="high";
    ctx.drawImage(img,x*scale,y*scale,512*scale,512*scale,0,0,size,size);
    el.replaceChildren(canvas);
  }
  let sheetImage=null;
  function makeGrid(){
    for (const [i,[code,label]] of [["input","输入照片"],...emotions].entries()) {
      const btn=node("button","",i?"cell":"cell input");
      const tile=node("span","","tile");
      sprite(tile,i);
      btn.append(tile,node("span",label,"caption"));
      if (i===0) {
        btn.onclick=()=>zoom(false);
      } else {
        btn.dataset.emotion=code;
        btn.append(node("span","","dot"),node("span","","badge"));
        btn.onclick=()=>{ if(!busy) go(index,i-1); };
      }
      $("cells").append(btn);
    }
  }
  function showPhoto(row){
    const url=sheetURL(row);
    photo=row.id;
    loaded=false;
    sheetImage=null;
    for(const el of all(".tile canvas")) el.remove();
    const img=new Image();
    const credit=$("credit");
    credit.textContent=row.author?"原图 · "+row.author:"";
    for(const [src,text] of [[row.license,"许可"],[row.original_url,"来源 ↗"]]){
      if(!src || !/^https?:\/\//i.test(src)) continue;
      const link=node("a",text);
      link.href=src; link.rel="noopener noreferrer"; link.target="_blank";
      credit.append("  ·  ",link);
    }
    document.documentElement.style.setProperty("--image","none");
    img.onerror=()=>{
      if(photo===row.id) warn("无法载入 "+row.id+" 的拼图，请刷新页面或检查成品文件。");
    };
    img.onload=()=>{
      if(photo!==row.id) return;
      if(Math.abs(img.naturalWidth/img.naturalHeight-2082/2282)>0.005) return img.onerror();
      document.documentElement.style.setProperty("--image",'url("'+url+'")');
      sheetImage=img;
      all(".cell .tile").forEach((el,i)=>thumbnail(el,img,i));
      loaded=true; updateControls();
    };
    img.src=url;
  }
  function render(){
    const row=current();
    if(row.id!==photo) showPhoto(row);
    const selected=getMark(row,cell);
    const state=selected?.verdict||"";
    const counts={pass:0,unsure:0,failed:0};
    $("sample").value=row.id;
    $("sample").parentNode.dataset.label=row.id;
    $("ordinal").textContent=(index+1)+" / "+group.length;
    $("scope").textContent=scope?"本组进度":"整体进度";
    $("task").parentNode.dataset.label=scope?folder(scope):"全部分组";
    $("task").selectedIndex=scope?groups.indexOf(scope)+1:0;
    for(const el of all(".task-label")) el.textContent=folder(row.task);
    $("number").textContent=String(cell+1).padStart(2,"0");
    $("emotion").textContent=emotions[cell][1];
    $("verdict").textContent=incomplete(selected)?"待补原因":statuses[state]||"待标注";
    $("verdict").className=state;
    const reason=[selected?.reason_tags?.replaceAll("|","、"),selected?.reason_text].filter(Boolean).join(" · ");
    $("reason").hidden=state!=="failed";
    $("reason").textContent=reason?"修改原因 · "+reason:"补充失败原因 ›";
    $("reason").title=reason;
    sprite($("current"),cell+1);
    const bars=[];
    for (const [i,btn] of all(".cell[data-emotion]").entries()) {
      const r=getMark(row,i);
      const value=complete(row,i)?r.verdict:"";
      if(value) counts[value]++;
      bars.push(node("span","",value));
      const label=emotions[i][1]+" · "+(incomplete(r)?"待补原因":statuses[value]||"待标注");
      btn.setAttribute("aria-pressed",String(i===cell));
      btn.setAttribute("aria-label",label); btn.title=label;
      const badge=btn.querySelector(".badge");
      badge.hidden=!r;
      if (r) {
        badge.className="badge "+(value||"failed");
        const icon=icons[value]||"unsure";
        badge.innerHTML='<svg aria-hidden="true"><use href="#i-'+icon+'"/></svg>';
      }
    }
    $("segments").replaceChildren(...bars);
    $("stats").replaceChildren(...Object.entries(counts).map(([k,n])=>node("span",statuses[k]+" "+n,k)));
    $("count").textContent=count([row])+" / 15";
    $("total").max=group.length*15;
    $("total").value=count(group);
    $("done").textContent=$("total").value+" / "+$("total").max;
    $("event-count").textContent=log.length+" 条";
    const unfinished=[...marks.values()].filter(incomplete);
    $("missing").hidden=!unfinished.length;
    $("missing").textContent=unfinished.length+" 项待补原因 ›";
    updateControls();
  }
  function go(i,c){
    index=i; cell=c;
    try {localStorage.setItem(position,JSON.stringify({task:scope,id:current().id,code:emotions[cell][0]}));} catch {}
    render();
    if(document.activeElement.matches(".cell[aria-pressed=false]"))
      $("cells").querySelector("[aria-pressed=true]").focus({preventScroll:true});
  }
  function first(row) {return emotions.findIndex((_,i)=>!complete(row,i));}
  function open(i){ if(i>=0 && i<group.length) go(i,Math.max(0,first(group[i]))); }
  function changeGroup(n,saved={}){
    scope=n;
    group=samples.filter(p=>!n||p.task===n);
    $("sample").replaceChildren(...group.map(p=>new Option(p.id,p.id)));
    const i=group.findIndex(p=>p.id===saved.id), c=emotions.findIndex(([code])=>code===saved.code);
    if(i>=0 && c>=0) go(i,c);
    else open(Math.max(0,group.findIndex(p=>first(p)>=0)));
  }
  function jump(mark){
    const row=byId.get(mark.id);
    changeGroup(scope && row.task!==scope ? row.task:scope,{id:row.id,code:mark.emotion});
  }
  function advance() {
    for (let j=1;j<emotions.length;j++) {
      const c=(cell+j)%emotions.length;
      if(!complete(current(),c)) return go(index,c);
    }
    for (let j=1;j<group.length;j++) {
      const i=(index+j)%group.length;
      if(first(group[i])>=0) return open(i);
    }
    render();
    notice((scope?"本组":"全部")+"表情已标注完毕，可以导出 CSV。");
  }
  async function record(verdict,reason_tags="",reason_text=""){
    const row=current();
    const [emotion,label]=emotions[cell];
    const r={id:row.id,emotion,label,verdict,sheet_sha256:row.sheet_sha256,reason_tags,reason_text};
    if (!await store([r],"manual")) return;
    if($("failure").open) $("failure").close();
    back=r;
    advance();
  }
  function showFailure(){
    const row=current(), r=getMark(row,cell);
    const [code,label]=emotions[cell];
    $("ref-id").textContent=row.id+" · 原图";
    $("ref-name").textContent=label+" · 第 "+(cell+1)+" 格";
    sprite($("ref"),0); sprite($("target"),cell+1);
    const selected=new Set((r?.reason_tags||"").split("|").filter(Boolean));
    $("tags").replaceChildren();
    for(const text of new Set([...topic[code],...common,...selected])) {
      const tag=node("label"), input=node("input");
      input.type="checkbox"; input.name="reason"; input.value=text; input.checked=selected.has(text);
      tag.append(input,document.createTextNode(text)); $("tags").append(tag);
    }
    $("comment").value=r?.reason_text||"";
    $("error").textContent="";
    $("failure").showModal();
    thumbnail($("ref"),sheetImage,0);
    thumbnail($("target"),sheetImage,cell+1);
    $("tags").querySelector("input").focus({preventScroll:true});
  }
  function choose(value){
    if(!loaded||busy||!synced||document.querySelector("dialog[open]")) return;
    if(value==="failed") showFailure();
    else record(value);
  }
  function zoom(full){
    if(!loaded||busy) return;
    $("large-title").textContent=current().id+" · "+(full?"完整拼图":"输入照片 / "+emotions[cell][1]);
    $("sheet").hidden=!full; $("compare").hidden=full;
    if(full) $("sheet").src=sheetURL(current());
    else all("#compare .tile").forEach((n,i)=>sprite(n,i?cell+1:0));
    $("lightbox").showModal();
  }
  $("failForm").onsubmit=e=>{
    e.preventDefault();
    if(busy) return;
    const tags=all("#tags input:checked").map(n=>n.value).join("|");
    const note=$("comment").value.trim();
    if(!tags&&!note){
      $("error").textContent="请至少选择一个原因，或填写补充说明。";
      $("comment").focus(); return;
    }
    record("failed",tags,note);
  };
  $("failForm").oninput=()=>{ $("error").textContent=""; };
  for (const b of all("[data-close]")) b.onclick=()=>{if(!busy)b.closest("dialog").close();};
  $("failure").oncancel=e=>{if(busy)e.preventDefault();};
  $("preview").onclick=()=>zoom(false);
  $("full").onclick=()=>zoom(true);
  $("reason").onclick=()=>choose("failed");
  $("missing").onclick=()=>{const m=[...marks.values()].find(incomplete); if(m) jump(m);};
  $("task").onchange=e=>{e.target.blur(); changeGroup(Number(e.target.value));};
  $("previous").onclick=()=>open(index-1);
  $("next").onclick=()=>open(index+1);
  $("sample").onchange=e=>{e.target.blur(); open(e.target.selectedIndex);};
  $("back").onclick=()=>jump(back);
  for (const b of all("[data-verdict]")) b.onclick=()=>choose(b.dataset.verdict);
  document.addEventListener("keydown",e=>{
    if(e.isComposing || e.repeat || busy) return;
    if($("failure").open) {
      if(e.key==="Enter" && (e.ctrlKey||e.metaKey)){
        e.preventDefault(); $("failForm").requestSubmit();
      }
      return;
    }
    if(e.key==="Escape") closeMenus();
    if(e.ctrlKey||e.altKey||e.metaKey||e.shiftKey||document.querySelector("dialog[open],.menu:not([hidden])")||
      e.target.matches("textarea,input,select,[contenteditable=true]")||!Object.hasOwn(keys,e.key)) return;
    e.preventDefault(); choose(keys[e.key]);
  });
  function closeMenus() {
    for (const b of all("[aria-controls]")) {
      $(b.getAttribute("aria-controls")).hidden=true;
      b.setAttribute("aria-expanded","false");
    }
  }
  for (const btn of all("[aria-controls]")) btn.onclick=()=>{
    const menu=$(btn.getAttribute("aria-controls")), visible=menu.hidden;
    closeMenus(); menu.hidden=!visible; btn.setAttribute("aria-expanded",String(visible));
  };
  document.addEventListener("click",e=>{if(!e.target.closest("[aria-controls]")) closeMenus();});
  function scoped(task){return samples.filter(p=>!task || p.task===task);}
  function download(task,history=false){
    const rows=history?log:scoped(task).flatMap(p=>emotions.map(([emotion,label],i)=>
      getMark(p,i)||{id:p.id,emotion,label,sheet_sha256:p.sheet_sha256}));
    const url=URL.createObjectURL(new Blob([CSV.serialize(fields,rows)],{type:"text/csv;charset=utf-8"}));
    const a=node("a"); a.href=url;
    a.download="portrait-gated-"+(history?"history":task?"task"+String(task).padStart(2,"0"):"all")+".csv";
    a.click(); setTimeout(()=>URL.revokeObjectURL(url),5000);
  }
  $("export-task").onclick=()=>download(current().task);
  $("export-all").onclick=()=>download(0);
  $("export-history").onclick=()=>download(0,true);
  $("import-task").onclick=()=>{importScope=current().task;$("file").click();};
  $("import-all").onclick=()=>{importScope=0;$("file").click();};
  $("file").onchange=async e=>{
    const file=e.target.files[0]; if(!file) return;
    e.target.value="";
    try{
      const parsed=CSV.read(await file.text(),scoped(importScope),emotions);
      const {invalid,blank,mismatch}=parsed;
      const rows=parsed.rows.filter(r=>!incomplete(r)||!getMark(byId.get(r.id),emotions.findIndex(([code])=>code===r.emotion)));
      const skipped=parsed.rows.length-rows.length;
      if(rows.length && !await store(rows,"import")) return;
      if(rows.length) {back=rows.at(-1);render();}
      notice("已导入 "+rows.length+" 项，跳过 "+invalid+" 项无效或范围外、"+mismatch+" 项版本不符、"+blank+" 项空判定"+(skipped?"、"+skipped+" 项缺少原因且已有判定":"")+"。");
    } catch(err) {warn("导入失败，"+err.message);}
  };
  window.addEventListener("storage",e=>{
    if(offline && !memoryOnly && e.key===markLog && !busy) {
      if(mirror) {
        mirror=null; activity();
        warn("其他标签页修改了记录，已停止自动写入。请在一处标注并导出最新历史。");
      }
      log=offlineLog().filter(r=>byId.get(r.id)?.sheet_sha256===r.sheet_sha256);
      marks.clear();apply(log);render();
    }
  });
  makeGrid(); updateControls(); start();
})();
