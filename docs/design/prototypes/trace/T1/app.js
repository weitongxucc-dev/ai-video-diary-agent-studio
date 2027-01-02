// Loaded after model.mjs and scenes.mjs by build.mjs. Only authored fixtures enter markup.
const $=id=>document.getElementById(id)
const paths={
  up:'M6 15l6-6 6 6',down:'M6 9l6 6 6-6',left:'M15 6l-6 6 6 6',right:'M9 6l6 6-6 6',
  plus:'M5 12h14M12 5v14',minus:'M5 12h14',close:'M5 5l14 14M19 5L5 19',
  full:'M4 10V4h6M14 20h6v-6M4 4l6 6M20 20l-6-6',restore:'M4 10h6V4M14 20v-6h6M4 4l6 6M20 20l-6-6',
  history:'M3 5v6h6M3 11a9 9 0 1 1 2 7M12 7v5l4 2',
  copy:'M9 9h11v12H9zM5 16H3V3h12v2',check:'M4 12l5 5L20 6',
  chat:'M4 4h16v13H9l-5 4z',media:'M3 5h18v14H3zM10 9l5 3-5 3z',
  folder:'M3 6h6l3 3h9v11H3z',clock:'M12 3a9 9 0 1 1-.01 0M12 7v5l3 2',
  arrow:'M12 20V4M5 11l7-7 7 7',alert:'M12 7v6M12 17v.2M12 3a9 9 0 1 1-.01 0',
  mic:'M9 6a3 3 0 1 1 6 0v6a3 3 0 1 1-6 0zM5 11a7 7 0 0 0 14 0M12 18v3',
  search:'M10 3a7 7 0 1 1-.01 0M15 15l6 6'
}
const icon=name=>`<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[name]}"/></svg>`
const label=(node,title,name)=>{
  node.title=title
  node.setAttribute('aria-label',title)
  node.innerHTML=icon(name)
}
const options=arr=>arr.map(t=>`<option>${t}</option>`).join('')
const pressed=(node,value)=>node.setAttribute('aria-pressed',value)
const seconds=n=>Number((n/1000).toFixed(3))+' 秒'
const duration=n=>n==null?'待核实':n===0?'瞬时':n<1000?n+' 毫秒':seconds(n)
const clock=n=>new Date(10*3600000+24*60000+n).toISOString().slice(11,23)
const thumb=(shot,alt)=>`<img src="${shot===3?'WIDE_DATA':'CLOSE_DATA'}" alt="${alt}">`
const atStep=e=>`第 ${e.turn} 轮 · 步骤 ${e.id+1}`
const preview=e=>[e.title,states[e.status],duration(e.ms)].join(' · ')
const symbol=e=>`<span class="state ${issue(e)?'error':''}" title="${states[e.status]}" aria-label="${states[e.status]}">${icon(issue(e)?'alert':e.status===0?'clock':'check')}</span>`
const chip=i=>`<span class="chip c${i}">${lanes[i]}</span>`
const show=(id,visible)=>$(id).hidden=!visible
$('tools').innerHTML=icon('plus')+' Auto '+icon('down')+'<span class="grow"></span>'+icon('clock')+' 剪辑助手 '+icon('mic')+'<span class="send">'+icon('arrow')+'</span>'
$('navicons').innerHTML=['plus','search','media','folder','clock'].map(icon).join('')
$('scene').innerHTML=options(scenes.map(s=>s.name))
$('type').innerHTML=options(['全部类型',...types])
$('mode').innerHTML=options(modes)
$('mode').selectedIndex=3
for(const [id,title,key] of [['prev','上一个匹配','up'],['next','下一个匹配','down'],['plus','放大','plus'],['minus','缩小','minus'],['left','向左平移','left'],['right','向右平移','right']]) label($(id),title,key)
$('lanes').innerHTML=lanes.map((name,i)=>`<button class="chip c${i}">${name}</button>`).join('')
let current,selected,events,bars,matched,rows,tab,scopeTurn,view='trace',full=false,open=true
let lane=-1,range=null,start=0,span=1,total=1,folded=false,ratio=55
const closed=new Set(), drafts=new Map()
const selectedEvent=()=>current.events[selected]
const group=n=>'t'+n
const isShort=()=>current.version===null
function messages(){
  $('feed').innerHTML=current.turns.map(({prompt,answers},i)=>{
    const steps=current.events.filter(e=>e.turn===i+1)
    return `<article id="turn${i+1}">
      <div class="message mine" id="user${i+1}"><p>${prompt}</p>${footer(steps[0],true)}</div>
      ${Object.entries(answers).map(([author,answer],j)=>{
        const work=steps.filter(e=>e.author===author && e.type!==0)
        const evidence=work.find(e=>e.compare||e.shot===3)
        return `<div class="message" id="reply${i+1}-${j}">
          ${Object.keys(answers).length>1?`<strong>${author}</strong>`:''}
          ${work.length>1?`<details><summary>查看 ${work.length} 项工作记录</summary>${work.map(e=>`<button data-go="${e.id}">${symbol(e)}${e.title} · ${states[e.status]}</button>`).join('')}</details>`:''}
          <p>${answer}</p>
          ${evidence&&$('access').selectedIndex!==2?`<button data-go="${evidence.id}" class="evidence">${thumb(evidence.shot,'结尾画面')}<span>${evidence.compare?'出箱近景':'整线远景'}<small>第 ${current.version} 版 · 00:12–00:16</small></span>${icon('right')}</button>`:''}
          ${footer(work.at(-1),false)}
        </div>`
      }).join('')}</article>`
  }).join('')
}
function footer(e,mine){
  return `<div class="footer"><button data-copy aria-label="复制${mine?'我的消息':'回答'}" title="复制">${icon('copy')}</button>
  ${mine?'':`<button data-go="${e.id}" aria-label="查看第 ${e.turn} 轮${e.author}轨迹" title="查看轨迹">${icon('history')}</button>`}
  <time>${clock(end(e)).slice(0,5)}</time></div>`
}
$('feed').onclick=async ev=>{
  const button=ev.target.closest('button')
  if(!button) return
  if(button.hasAttribute('data-copy')){
    try{
      await navigator.clipboard.writeText(button.closest('.message').querySelector('p').textContent)
      button.innerHTML=icon('check')
      setTimeout(()=>button.innerHTML=icon('copy'),1500)
    }catch{
      button.textContent='请手动复制'
    }
    return
  }
  const id=Number(button.dataset.go)
  scopeTurn=current.events[id].turn
  $('scope').selectedIndex=1
  view='trace'
  host()
  reset(id)
}
function back(){
  const e=selectedEvent()
  full=false
  if(isShort()) view='other'
  host()
  document.querySelector('.located')?.classList.remove('located')
  const index=Object.keys(current.turns[e.turn-1].answers).indexOf(e.author)
  if(!isShort())$('shell').classList.add('peek')
  const msg=$(e.type===0?'user'+e.turn:'reply'+e.turn+'-'+index)
  msg.classList.add('located')
  msg.tabIndex=-1
  msg.focus({preventScroll:true})
  msg.scrollIntoView({block:'center'})
}
function host(){
  const short=isShort(), trace=view==='trace'
  $('shell').classList.toggle('full',full||short)
  $('shell').classList.remove('peek')
  if(short && $('chat').parentNode!==$('conversation')) $('conversation').append($('chat'))
  if(!short && $('chat').parentNode!==$('shell')) $('shell').insertBefore($('chat'),document.querySelector('main'))
  show('chat',short?!trace:!full)
  show('workspace',trace)
  show('editor',!short&&!trace)
  show('conversation',short&&!trace)
  show('full',!short)
  show('version',!short)
  $('other').textContent=short?'对话':'剪辑'
  pressed($('other'),!trace)
  pressed($('trace'),trace)
  label($('full'),full?'还原':'全宽',full?'restore':'full')
  if(trace && bars) {paintAxis();virtual()}
}
$('dismiss').onclick=()=>{view='trace';host()}
$('full').onclick=()=>{full=!full;host()}
for(const id of ['trace','other']) $(id).onclick=()=>{view=id;host()}
$('playhead').oninput=()=>{$('position').textContent=$('playhead').value+' 秒'}
$('theme').onclick=()=>{
  const dark=document.body.classList.toggle('dark')
  $('theme').textContent=dark?'浅色':'深色'
}
function loadScene(i){
  if(current) drafts.set(current,$('draft').value)
  current=scenes[i]
  $('draft').value=drafts.get(current)??''
  $('scene').selectedIndex=i
  $('scope').selectedIndex=0
  scopeTurn=current.events[current.focus].turn
  $('edition').textContent=isShort()?'对话':'第 4 版'
  $('version').value=current.version
  show('old',current.version===3)
  view='trace'
  bars=null
  messages()
  $('feed').scrollTop=0
  host()
  reset(current.focus)
}
$('scene').onchange=()=>loadScene($('scene').selectedIndex)
let latest=0
$('version').onchange=()=>{
  if(current.version===4) latest=scenes.indexOf(current)
  const draft=$('draft').value
  loadScene($('version').value==='3'?scenes.findIndex(s=>s.version===3):latest)
  $('draft').value=draft
}
$('access').onchange=()=>{
  $('source').close()
  $('source').replaceChildren()
  const position=$('feed').scrollTop
  const expanded=Array.from($('feed').querySelectorAll('details'),item=>item.open)
  messages()
  $('feed').querySelectorAll('details').forEach((item,i)=>item.open=expanded[i])
  $('feed').scrollTop=position
  tab=0
  inspect()
}
function overview(){
  const s=stats(events)
  $('authors').textContent=unique(events.map(e=>e.author)).join(' · ')
  $('count').textContent=events.length+' 步'
  $('stats').innerHTML=[['实际耗时',duration(s.elapsed)],['累计调用耗时',duration(s.cumulative)],['轮次',s.turns],['模型调用',s.models],['工具 / 作业',s.tools]].map(([k,v])=>`<span>${k} <b>${v}</b></span>`).join('')+
  `<button id="problem" ${s.errors?'class="error" title="定位下一项异常"':'disabled'}>异常 <b>${s.errors}</b></button>`
  $('problem').onclick=()=>{
    const problems=events.filter(issue)
    reset((problems.find(e=>e.id>selected)??problems[0]).id)
  }
}
function reset(id){
  lane=-1
  $('search').value=''
  $('type').selectedIndex=0
  closed.clear()
  events=current.events.filter(e=>!$('scope').selectedIndex||e.turn===scopeTurn)
  overview()
  projectAxis()
  update(id)
}
$('scope').onchange=()=>{
  scopeTurn=selectedEvent()?.turn??scopeTurn
  reset(selected??current.events.find(e=>e.turn===scopeTurn).id)
}
$('reset').onclick=()=>reset(selected??events[0].id)
function update(id=selected){
  const query=$('search').value.trim().toLowerCase()
  const type=$('type').selectedIndex-1
  Array.from($('lanes').children).forEach((el,i)=>pressed(el,lane===i))
  matched=bars.filter(({e,x,y})=>
    (lane<0||e.lane===lane)&&(type<0||e.type===type)&&
    (!range||y>=range[0]&&x<=range[1])&&
    [e.title,e.author,states[e.status],types[e.type]].join(' ').toLowerCase().includes(query)
  ).map(b=>b.e).sort((a,b)=>a.id-b.id)
  if(matched.length) select(matched.find(e=>e.id===id)??matched[0])
  else{
    selected=null
    open=false
    draw()
  }
}
$('search').oninput=()=>update()
$('type').onchange=()=>update()
Array.from($('lanes').children).forEach((el,i)=>el.onclick=()=>{lane=lane===i?-1:i;update()})
function move(delta,loop=false){
  const i=matched.indexOf(selectedEvent()),n=matched.length
  if(n) select(matched[loop?(i+delta+n)%n:clamp(i+delta,0,n-1)])
}
$('prev').onclick=()=>move(-1,true)
$('next').onclick=()=>move(1,true)
$('search').onkeydown=ev=>{if(ev.key==='Enter'&&!ev.isComposing)move(ev.shiftKey?-1:1,true)}
function select(e){
  selected=e.id
  open=true
  tab=0
  closed.delete(group(e.turn))
  let parent=e.parent
  while(parent!=null){closed.delete(parent);parent=current.events[parent].parent}
  const bar=bars.find(b=>b.e===e)
  if(bar.y<start||bar.x>start+span) start=clamp((bar.x+bar.y-span)/2,0,total-span)
  draw(true)
  $('detail').scrollTop=0
  $('announce').textContent=atStep(e)+' '+preview(e)
}
function draw(reveal=false){
  $('matches').textContent=matched.length+' 步'
  $('hits').textContent=matched.length?(matched.indexOf(selectedEvent())+1)+'/'+matched.length:'0/0'
  $('prev').disabled=$('next').disabled=matched.length<2
  inspect()
  paintAxis()
  list(reveal)
}
const rowHeight=36
function list(reveal){
  rows=[]
  for(const turn of unique(matched.map(e=>e.turn))){
    const children=matched.filter(e=>e.turn===turn)
    rows.push({turn,group:true,count:children.length})
    if(!closed.has(group(turn))) for(const e of children){
      if(e.parent==null||!closed.has(e.parent)||!matched.includes(current.events[e.parent])) rows.push(e)
    }
  }
  $('rows').style.height=rows.length*rowHeight+'px'
  const index=rows.indexOf(selectedEvent())
  const box=$('list')
  if(reveal&&index>=0){
    const pos=index*rowHeight
    if(pos<box.scrollTop||pos+rowHeight>box.scrollTop+box.clientHeight)
      box.scrollTop=pos-(box.clientHeight-rowHeight)/2
  }
  virtual()
}
function virtual(){
  if(!rows||!$('list').clientHeight)return
  const box=$('list'),first=Math.max(0,Math.floor(box.scrollTop/rowHeight)-4)
  const last=Math.ceil((box.scrollTop+box.clientHeight)/rowHeight)+4
  $('rows').innerHTML=rows.length?rows.slice(first,last).map((e,i)=>{
    const top=(first+i)*rowHeight
    const key=e.group?group(e.turn):e.id
    const toggle=icon(closed.has(key)?'right':'down')
    if(e.group)return `<button class="group" style="top:${top}px" data-group="${key}" aria-expanded="${!closed.has(key)}">${toggle}第 ${e.turn} 轮<span class="cut">${current.turns[e.turn-1].prompt}</span><small>${e.count} 步</small></button>`
    const hasChildren=matched.some(child=>child.parent===e.id)
    return `<div class="row ${e.id===selected?'active':''}" style="top:${top}px">
      ${hasChildren?`<button data-parent="${e.id}" aria-label="切换步骤 ${e.id+1} 的子项" aria-expanded="${!closed.has(key)}">${toggle}</button>`:'<span></span>'}
      <button data-id="${e.id}" title="${preview(e)}" aria-pressed="${selected===e.id}" class="${e.parent!=null?'child':''}">
      <small>${String(e.id+1).padStart(2,'0')}</small>${chip(e.lane)}<span class="cut">${e.title}</span>${symbol(e)}<time>${duration(e.ms)}</time></button></div>`
  }).join(''):'<p>没有符合条件的步骤。可清除筛选查看全部。</p>'
}
$('list').onscroll=virtual
$('list').onclick=ev=>{
  const button=ev.target.closest('button')
  if(!button)return
  const {id,group:key,parent}=button.dataset
  if(id!=null)select(current.events[id])
  else{
    const k=key??Number(parent)
    if(closed.has(k))closed.delete(k)
    else closed.add(k)
    list()
  }
  $('list').focus({preventScroll:true})
}
$('list').onkeydown=ev=>{
  const key=ev.key
  if(!['ArrowDown','ArrowUp','Home','End'].includes(key)||!matched.length)return
  ev.preventDefault()
  if(key==='Home'||key==='End')select(matched.at(key==='Home'?0:-1))
  else move(key==='ArrowDown'?1:-1)
  $('list').focus({preventScroll:true})
}
$('expand').onclick=()=>{closed.clear();list(true)}
$('collapse').onclick=()=>{matched.forEach(e=>{closed.add(group(e.turn));closed.add(e.id)});list()}
function projectAxis(){
  bars=project(events,$('mode').selectedIndex)
  total=Math.max(1,...bars.map(b=>b.y))
  span=total
  start=0
  range=null
}
$('mode').onchange=()=>{projectAxis();update()}
$('fold').onclick=()=>{folded=!folded;paintAxis()}
const positionText=n=>$('mode').selectedIndex===0?'第 '+clamp(Math.floor(n)+1,1,events.length)+' 项':seconds(Math.round(n))
function paintAxis(){
  show('tip',false)
  $('fold').innerHTML=icon(folded?'right':'down')+'时间轴'
  $('fold').setAttribute('aria-expanded',!folded)
  show('timeline',!folded)
  $('scale').textContent=Math.round(100*total/span)+'%'
  $('scale').title='恢复完整时间轴'
  $('rangeText').textContent=range?'选中 '+range.map(positionText).join(' – '):''
  const width=$('track').clientWidth
  if(!width||!bars||folded)return
  $('labels').innerHTML=lanes.map((name,i)=>`<span class="c${i}">${name}</span>`).join('')
  const tracks=lanes.map((_,i)=>{
    const units=clusters(bars.filter(b=>b.e.lane===i),start,span,width)
    let previous
    for(const unit of units){
      if(previous&&previous.right>unit.left){
        previous.level??='upper'
        unit.level=previous.level==='upper'?'lower':'upper'
      }
      previous=unit
    }
    return `<div class="lane c${i}">${units.map(({left,right,items,level=''})=>{
      const on=items.filter(e=>matched.includes(e))
      const active=on.find(e=>e.id===selected)
      const target=active??on[0]??items[0]
      const cluster=items.length>1
      const dot=!cluster&&($('mode').selectedIndex===2||target.ms===0||target.ms==null)
      const name=(cluster?items.length+' 步 · ':'')+preview(target)
      return `<button class="bar ${level} ${dot?'dot':''} ${cluster?'cluster':''} ${items.some(issue)?'error':''}"
        data-ids="${on.map(e=>e.id).join(',')}" aria-label="${name}" aria-pressed="${!!active}" ${on.length?'':'disabled'}
        style="left:${left}px;width:${right-left}px">${cluster&&right-left>18?items.length:''}</button>`
    }).join('')}</div>`
  }).join('')
  const marks=Array.from({length:5},(_,i)=>`<span>${positionText(start+i*span/4)}</span>`).join('')
  $('track').innerHTML=tracks+'<div class="marks">'+marks+'</div><div id="brush" hidden></div>'
  brush(range)
}
function brush(r){
  if(!$('brush'))return
  show('brush',!!r)
  if(r){
    const at=n=>clamp((n-start)/span,0,1)*100
    $('brush').style.left=at(r[0])+'%'
    $('brush').style.width=(at(r[1])-at(r[0]))+'%'
  }
}
function zoom(factor,anchor=.5){
  const next=clamp(span*factor,total/Math.max(4,events.length),total)
  start=clamp(start+(span-next)*anchor,0,total-next)
  span=next
  paintAxis()
}
function pan(amount){
  start=clamp(start+span*amount,0,total-span)
  paintAxis()
}
$('scale').onclick=()=>{range=null;zoom(total/span);update()}
$('plus').onclick=()=>zoom(.65)
$('minus').onclick=()=>zoom(1/.65)
$('left').onclick=()=>pan(-.25)
$('right').onclick=()=>pan(.25)
const track=$('track')
const fraction=ev=>clamp((ev.clientX-track.getBoundingClientRect().left)/track.clientWidth,0,1)
track.onwheel=ev=>{
  ev.preventDefault()
  if(ev.shiftKey||Math.abs(ev.deltaX)>Math.abs(ev.deltaY))pan((ev.deltaX||ev.deltaY)/track.clientWidth)
  else zoom(ev.deltaY>0?1.25:.8,fraction(ev))
}
track.onkeydown=ev=>{
  const keyName={ArrowLeft:'left',ArrowRight:'right','+':'plus','-':'minus',Home:'scale'}[ev.key]
  if(keyName){ev.preventDefault();$(keyName).click();track.focus()}
}
let drag
track.onpointerdown=ev=>{
  if(ev.button!==0)return
  drag={id:ev.pointerId,x:ev.clientX,start,at:start+fraction(ev)*span,pan:ev.shiftKey}
}
track.onpointermove=ev=>{
  if(!drag)return
  const dx=ev.clientX-drag.x
  if(Math.abs(dx)<4&&!drag.moved)return
  if(!drag.moved) track.setPointerCapture(ev.pointerId)
  drag.moved=true
  show('tip',false)
  if(drag.pan){start=clamp(drag.start-dx/track.clientWidth*span,0,total-span);paintAxis()}
  else brush([drag.at,start+fraction(ev)*span].sort((a,b)=>a-b))
}
window.addEventListener('pointerup',ev=>{
  if(!drag)return
  const gesture=drag
  drag=null
  if(gesture.moved&&!gesture.pan){
    range=[gesture.at,start+fraction(ev)*span].sort((a,b)=>a-b)
    update()
  }
})
window.addEventListener('pointercancel',()=>{drag=null;brush(range)})
track.onclick=ev=>{
  const button=ev.target.closest('.bar')
  if(!button||button.disabled)return
  const ids=button.dataset.ids.split(',').map(Number)
  select(current.events[ids[(ids.indexOf(selected)+1)%ids.length]])
  track.focus({preventScroll:true})
}
track.onmouseover=ev=>{
  const button=ev.target.closest('.bar')
  if(!button||drag)return
  $('tip').textContent=button.getAttribute('aria-label')
  show('tip',true)
  $('tip').style.left=clamp(ev.clientX,8,innerWidth-$('tip').offsetWidth-8)+'px'
  $('tip').style.top=button.getBoundingClientRect().top-36+'px'
}
track.onmouseout=()=>show('tip',false)

function factsFor(e){
  const facts=[
    [['提交内容','本轮要求'],['所属版本',current.version?'第 '+current.version+' 版':null]],
    [['资料',e.source],['型号',e.source==='手册'?'封箱机 · 标准型':null],['页码',e.source==='手册'?'第 12 页':null],['区间',e.shot!=null?clip(e):null]],
    [['负责',e.author],['用量',e.measured],['预计费用',e.estimate]],
    [['对象',e.compare?'结尾画面':null],['范围',e.compare?'12–16 秒':null],['版本',e.compare?'第 3 版 → 第 4 版':null],['保留',e.compare?'手调音量 · −3 分贝':null]],
    [['对象',e.object],['权限',e.scope],['决定',e.choice]]
  ]
  return [...facts[Math.min(e.type,4)],['负责助手',e.type===2?null:e.author]].filter(([,v])=>v!=null).slice(0,4)
}
const clip=e=>e.shot===3?'00:12–00:16':'00:08–00:12'
function sourceView(e){
  if(e.source==='离线')return '素材盘已断开，暂时无法查看。'
  if(e.source==='受限'||$('access').selectedIndex===2)return '当前无权查看原文或画面。请联系资料负责人核对权限。'
  if(!e.source)return '本步没有可单独查看的来源。'
  return `<button id="openSource">${e.source==='手册'?'操作手册 · 第 12 页':e.source==='版本'?'第 3 版 · 原结尾':'原片 · '+clip(e)} ${icon('right')}</button>`
}
function panes(e){
  const tech=$('access').selectedIndex===1
  const message=current.turns[e.turn-1]
  const from=()=>sourceView(e)
  const compare=e.compare&&$('access').selectedIndex!==2?`<div class="compare"><figure>${thumb(3,'原镜头')}<figcaption>修改前 · 整线远景</figcaption></figure><figure>${thumb(2,'新镜头')}<figcaption>修改后 · 出箱近景</figcaption></figure></div>`:''
  switch(e.type){
    case 0:return [['内容',message.prompt],['来源与引用','本轮对话 · '+(current.version?'封箱机工作流程':'咨询')]]
    case 1:return [['来源与原文',from()+'<p>'+e.detail+'</p>'],['内容',e.detail]]
    case 2:return [['公开回复',e.detail],['用量与费用',`<p>实测 · ${e.measured??'暂缺'}</p><p>估算 · ${e.estimate??'暂无估算'}</p><p>待核对 · 实际费用</p>`],
      ['依据与来源',message.prompt],tech&&['请求内容','技术详情 · 已脱敏。仅提供本轮要求的类别和轮次。第 '+e.turn+' 轮，画面咨询或处理。']].filter(Boolean)
    case 3:return [['业务结果与前后对比',compare+'<p>'+e.detail+'</p>'],['来源与版本',from()],
      tech&&['脱敏参数','技术详情 · 已脱敏。'+(e.compare?'起点 12 秒，终点 16 秒，保留原声。':'无可公开的额外参数。')]].filter(Boolean)
    default:return [['审批对象',e.object??'无单独审批对象'],['权限范围',e.scope??'未记录单独授权范围'],['人工决定',e.choice??'没有已确认的人工决定'],['执行回执',e.receipt??'待核实']]
  }
}
function inspect(){
  const e=selectedEvent()
  $('body').classList.toggle('alone',!open)
  show('detail',open)
  show('split',open)
  if(!open){$('detail').replaceChildren();return}
  const choices=panes(e)
  const active=tab?tab-1:(e.type>=5?3:0)
  $('detail').innerHTML=`<div class="line"><span class="muted">${atStep(e)}</span><span class="grow"></span>
    <button id="earlier" aria-label="上一步" title="上一步">${icon('up')}</button><button id="later" aria-label="下一步" title="下一步">${icon('down')}</button>
    <button id="close" aria-label="关闭详情" title="关闭详情">${icon('close')}</button></div>
    <h2>${e.title}</h2>
    <div class="meta line"><span class="${issue(e)?'error':'ok'}">${symbol(e)}${states[e.status]}</span><time>${duration(e.ms)}</time><time>${clock(e.at)}</time></div>
    <dl>${factsFor(e).map(([k,v])=>`<div><dt>${k}</dt><dd>${v}</dd></div>`).join('')}</dl>
    <div id="tabs">${choices.map(([name],i)=>`<button aria-pressed="${active===i}">${name}</button>`).join('')}</div>
    <div id="pane">${choices[active][1]}</div>
    <button id="back">${icon('chat')}在对话中查看</button>`
  $('back').onclick=back
  $('earlier').disabled=e===matched[0]
  $('later').disabled=e===matched.at(-1)
  $('earlier').onclick=()=>move(-1)
  $('later').onclick=()=>move(1)
  $('close').onclick=closeDetail
  Array.from($('tabs').children).forEach((el,i)=>el.onclick=()=>{
    tab=i+1
    inspect()
    $('tabs').children[i].focus({preventScroll:true})
  })
  if($('openSource'))$('openSource').onclick=()=>{
    if($('access').selectedIndex===2)return
    const page=e.source==='手册'
    $('source').innerHTML=`<h2>${$('openSource').textContent}</h2>${page?'<p>封箱机操作手册 · 第二版</p><p><mark>纸箱通过封箱机头后，沿输送线送出。</mark></p>':thumb(e.shot??3,'来源画面')}<form method="dialog"><button>返回步骤</button></form>`
    $('source').showModal()
  }
}
function closeDetail(){
  open=false
  inspect()
  $('list').focus()
}
$('source').onclose=()=>$('source').replaceChildren()
document.addEventListener('keydown',ev=>{
  if(ev.key!=='Escape'||$('source').open)return
  if($('shell').classList.contains('peek'))$('shell').classList.remove('peek')
  else if(full){full=false;host()}
  else if(view==='trace'&&open)closeDetail()
})
function resize(value){
  const box=$('body')
  const min=Math.max(32,32000/Math.max(680,box.clientWidth))
  const max=Math.min(72,100-30000/Math.max(680,box.clientWidth))
  ratio=clamp(value,min,max)
  box.style.setProperty('--ratio',ratio+'%')
  for(const [key,v] of Object.entries({min,max,now:ratio}))$('split').setAttribute('aria-value'+key,Math.round(v))
}
$('split').onpointerdown=ev=>{
  $('split').setPointerCapture(ev.pointerId)
  $('split').focus()
}
$('split').onpointermove=ev=>{
  if($('split').hasPointerCapture(ev.pointerId))resize(100*(ev.clientX-$('body').getBoundingClientRect().left)/$('body').clientWidth)
}
$('split').onkeydown=ev=>{
  const value={ArrowLeft:ratio-2,ArrowRight:ratio+2,Home:0,End:100}[ev.key]
  if(value!=null){ev.preventDefault();resize(value)}
}
$('split').ondblclick=()=>resize(55)
new ResizeObserver(()=>{
  if(!$('workspace').clientWidth)return
  resize(ratio)
  paintAxis()
  virtual()
}).observe($('workspace'))
new ResizeObserver(virtual).observe($('list'))
loadScene(0)
