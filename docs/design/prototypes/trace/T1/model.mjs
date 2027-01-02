export const lanes = ['理解','检索','剪辑与合成','核验与导出']
export const types = ['输入','检索','模型规划','剪辑','审批','质检','导出']
export const states = ['已申请','已批准','已执行','已完成','部分完成','执行失败','结果未知','待核实']
export const modes = ['记录顺序','压缩空闲','记录时间','实际耗时']
export const issue = e => e.status >= 4
export const end = e => e.at + (e.ms ?? 0)
export const unique = array => [...new Set(array)]
export const clamp = (value,min,max) => Math.min(max,Math.max(value,min))
export function stats(events) {
  const calls = events.filter(e=>e.call)
  const extent = Math.max(...events.map(end)) - Math.min(...events.map(e=>e.at))
  return {
    elapsed:events.some(e=>e.ms == null) ? null : extent,
    cumulative:calls.some(e=>e.ms == null) ? null : calls.reduce((sum,e)=>sum+e.ms,0),
    turns:unique(events.map(e=>e.turn)).length,
    models:calls.filter(e=>e.call==='model').length,
    tools:calls.filter(e=>e.call!=='model').length,
    errors:events.filter(issue).length
  }
}
// Display coordinates never feed the clocks or billing.
export function project(events,mode) {
  if (mode===0) return events.map((e,i)=>({e,x:i,y:i+1}))
  const ordered = [...events].sort((a,b)=>a.at-b.at)
  let covered = ordered[0].at, offset = covered
  return ordered.map(e=>{
    const gap=e.at-covered
    if(mode===1 && gap>120) offset+=gap-48
    covered=Math.max(covered,end(e))
    return {e,x:e.at-offset,y:(mode===2?e.at:end(e))-offset}
  })
}
export function clusters(bars,start,span,width) {
  const units=[]
  const visible=bars.filter(b=>b.y>=start&&b.x<=start+span)
  const dense=visible.length>Math.max(10,width/18)
  const step=dense?Math.max(48,width/15):14
  for(const bar of visible) {
    const px=t=>clamp((t-start)/span,0,1)*width
    const left=Math.min(px(bar.x),width-12)
    const right=Math.max(left+12,px(bar.y))
    const last=units.at(-1)
    if(last && left-last.left<step) {
      last.items.push(bar.e)
      last.right=Math.max(last.right,right)
    } else units.push({left,right,items:[bar.e]})
  }
  if(dense) for(let i=1;i<units.length;i++){
    const prev=units[i-1]
    prev.right=Math.min(prev.right,units[i].left-5)
  }
  return units
}
