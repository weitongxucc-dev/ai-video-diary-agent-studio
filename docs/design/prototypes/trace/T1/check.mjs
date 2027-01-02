import assert from 'node:assert/strict'
import {stats,project,clusters,states} from './model.mjs'
import {scenes} from './scenes.mjs'
const timed=[{at:0,ms:500,call:'model'},{at:100,ms:300,call:'tool'},{at:620,ms:10},{at:751,ms:0}]
assert.equal(stats(timed).elapsed,751)
assert.equal(stats(timed).cumulative,800)
assert.equal(stats([{at:0,ms:null,call:'tool'}]).cumulative,null)
assert.deepEqual(project(timed,1).map(b=>b.x),[0,100,620,678])
assert.deepEqual(project(timed,3).map(b=>b.y),[500,400,630,751])
assert.ok(project(timed,2).every(b=>b.x===b.y))
assert.equal(project(timed,0).at(-1).y,4)
assert.equal(clusters(project(timed,0),0,4,40).length,2)
assert.ok(scenes.length>=9)
assert.equal(new Set(scenes.flatMap(s=>s.events.map(e=>e.status))).size,states.length)
for(const scene of scenes){
  assert.ok(scene.events[scene.focus])
  for(const [i,e] of scene.events.entries()){
    assert.equal(e.id,i)
    assert.ok(scene.turns[e.turn-1].answers[e.author])
    if(e.parent!=null) assert.ok(e.parent<i && scene.events[e.parent].turn===e.turn)
  }
}
const {elapsed,cumulative}=stats(scenes[0].events)
assert.ok(elapsed<cumulative)
console.log('通过 · 时钟、压缩边界、聚合、步骤及消息归属',scenes.length,'个场景',elapsed,cumulative)
