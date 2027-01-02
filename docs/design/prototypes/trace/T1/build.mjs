import {readFileSync,writeFileSync} from 'node:fs'
import {fileURLToPath} from 'node:url'
import assert from 'node:assert/strict'
process.chdir(fileURLToPath(new URL('.',import.meta.url)))
const read=name=>readFileSync(name,'utf8')
const asset=name=>'data:image/'+(name.endsWith('.png')?'png':'jpeg')+';base64,'+readFileSync('../../agent-chat/A6/assets/'+name).toString('base64')
const js=['model.mjs','scenes.mjs','app.js'].map(file=>read(file).replace(/^export /gm,'')).join('\n')
const html=read('template.html').replace('/*STYLE*/',()=>read('style.css'))
  .replace('/*SCRIPT*/',()=>"'use strict';\n"+js)
  .replaceAll('ICON_DATA',asset('icon.png')).replaceAll('CLOSE_DATA',asset('2.jpg')).replaceAll('WIDE_DATA',asset('3.jpg'))
const file='曜核-轨迹-T1.html'
assert.doesNotMatch(html,/https?:\/\/|\/Users\/|\/Volumes\/|Bearer |sk-[\w-]{16}|BEGIN PRIVATE KEY|child_process|fetch\(|XMLHttpRequest|WebSocket/)
assert.match(html,/default-src 'none'/)
if(process.argv.includes('--check')) assert.equal(read(file)===html,true,'单文件与源码不同步')
else writeFileSync(file,html)
console.log('离线单文件',file,Buffer.byteLength(html),'字节')
