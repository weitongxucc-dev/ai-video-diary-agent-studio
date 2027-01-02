// All content is fictional, public business copy. No raw requests are stored.
export const scenes=[]
const lead='剪辑助手', reviewer='审片助手'
const turn=(prompt,answer,review)=>({prompt,answers:{[lead]:answer,...(review?{[reviewer]:review}:{})}})
const event=(title,type,lane,at,ms,extra={})=>({
  title,type,lane,at,ms,turn:1,author:lead,status:3,
  call:[null,'tool','model','tool',null,'tool','job'][type],...extra
})
function scene(name,focus,turns,events,version=4){
  scenes.push({name,focus,turns,version,events:events.map((e,id)=>({...e,id}))})
}
const input=(at=0,n=1)=>event('收到本轮要求',0,0,at,0,{turn:n})
const manual=event('核对封箱机操作手册',1,1,1250,2150,{
  parent:1,source:'手册',detail:'手册第 12 页说明了出箱顺序。另一本手册型号不同，未采用。'})
const footage=event('找到出箱近景',1,1,2000,2400,{
  parent:1,source:'原片',shot:2,detail:'出口和箱体同时入画，能看清整个出箱动作。'})
const edit=event('把结尾换成出箱近景',3,2,5200,2600,{
  status:2,compare:true,source:'版本',detail:'替换最后 4 秒的画面。沿用手调的原声音量，字幕位置未变。'})
const plan=event('确认换镜范围',2,0,300,1700,{
  detail:'只换结尾画面，保留原声和字幕。',measured:'输入 860 字，输出 42 字',estimate:'约 0.02 元'})
const decision=event('确认采用近景',4,0,4650,0,{status:1,object:'结尾 12–16 秒',scope:'只替换画面',choice:'已同意换镜',receipt:'已记录同意，执行另见换镜步骤。'})
scene('多步并发',5,[
  turn('结尾换成出箱近景，保留我调过的音量。','结尾 4 秒已换成出箱近景。原声音量和字幕位置都保留了，已存为第 4 版。'),
  turn('再帮我看看字幕会不会挡住箱子。','逐帧看过了。最后一句字幕在箱体下方，没有遮住出箱动作。')
],[
  input(),plan,manual,footage,decision,edit,
  event('对齐结尾字幕',3,2,6200,1300,{parent:5,detail:'保留原字幕的起止时间与下沿位置。'}),
  event('回读第 4 版画面',5,3,7850,1050,{object:'第 4 版结尾',receipt:'已核对近景与音量设置。'}),
  input(9700,2),
  event('确认字幕检查范围',2,0,9910,1350,{turn:2,detail:'检查结尾 4 秒字幕与箱体的位置。'}),
  event('提取结尾关键帧',1,1,10200,1430,{turn:2,source:'原片',shot:2,detail:'提取出箱动作起止帧。'}),
  event('检查字幕遮挡',5,3,11650,1260,{turn:2,object:'结尾字幕',receipt:'字幕在箱体下方，未发现遮挡。'})
])
scene('短回答',1,[turn('这段片子一共多长？','一共 16 秒。')],[input(),event('确认片长',2,0,180,660,{detail:'一共 16 秒。'})],null)
scene('工具失败',3,[turn('给片尾换个近景，别动声音。','原片暂时读不到，剪辑没有改变。请接回素材盘，再从这条消息核对原片。')],[
  input(),plan,manual,event('读取出箱近景失败',3,2,3500,1750,{status:5,source:'离线',detail:'素材盘已断开，换镜未执行。请接回原素材盘，核对原片后再决定是否继续。'})
])
scene('审批等待',2,[turn('把第 4 版交给客户。','还没有发出。请在原对话核对接收方和交付范围后再决定。')],[
  input(),event('核对交付范围',2,0,150,1200,{detail:'只包含审阅片，不含制作素材。'}),
  event('申请发送审阅片',4,3,1500,0,{status:0,object:'第 4 版审阅片',scope:'仅本次发送给客户',choice:'等待确认',receipt:'尚未发送，回到对话核对收件人。'})
])
scene('留黑已接受',3,[turn('片尾留黑是我特意做的，按这个版本导出。','已保留片尾的半秒黑场。第 4 版已导出并核对，留黑仍记为人工接受。')],[
  input(),event('检查片尾黑场',5,3,200,1600,{object:'片尾 15.5–16 秒',receipt:'检出 0.5 秒黑场，需人工判断。'}),
  event('接受片尾留黑',4,0,2450,0,{status:1,object:'片尾 0.5 秒黑场',choice:'接受留黑，仅本版有效',scope:'第 4 版',receipt:'留黑记录已保留。'}),
  event('导出并核对审阅片',6,3,2950,5050,{object:'第 4 版审阅片',scope:'仅保存至本机',choice:'人工接受片尾留黑',receipt:'已回读画面和声音，全长 16 秒。片尾有 0.5 秒黑场。'})
])
scene('取消与中断恢复',2,[turn('停下配音，看看刚才的导出有没有完成。','配音已停止，之前保存的字幕还在。导出中断后未收到回执，正在查原记录，请勿重复导出。')],[
  input(),event('取消配音，保留字幕',3,2,250,1350,{status:4,detail:'已收到停止回执。字幕已保存，剩余配音未制作。'}),
  event('导出时连接中断',6,3,500,2350,{status:6,object:'第 4 版',receipt:'尚不确定是否写入文件。请核对原导出记录，避免重复提交。'}),
  event('恢复连接，核对原记录',5,3,4100,null,{status:7,object:'原导出记录',receipt:'还没有足够证据确认文件可用。未重新提交。'})
])
scene('旧版回查',2,[turn('结尾想换个角度，先别动原片。','第 3 版结尾是整线远景。建议试试出箱近景，原片还没改。')],[
  input(),event('核对原版选区',2,0,200,1320,{detail:'仅查看第 3 版，不改动剪辑。'}),
  event('查看整线远景',1,1,1590,1640,{source:'原片',shot:3,detail:'第 3 版结尾保留了整线远景。'}),
  event('其他型号资料不可用',1,1,3340,510,{source:'受限',detail:'没有查看权限，未用于本次建议。'})
],3)
scene('多助手协作',3,[turn('核对手册和片尾镜头，分开告诉我结果。','近景能看清整个出箱动作。','手册的出箱顺序与画面一致。')],[
  input(),event('说明近景用途',2,0,300,2000,{detail:'近景能看清整个出箱动作。'}),
  {...manual,parent:null,author:reviewer},
  event('复核出箱顺序',5,3,3500,1560,{author:reviewer,object:'手册与出箱镜头',receipt:'顺序一致。'})
])
scene('超长轨迹',0,[turn('逐帧检查结尾有没有字幕遮挡。','检查了结尾 120 帧，未发现字幕遮挡。')],[
  input(),...Array.from({length:120},(_,i)=>event('核对第 '+(i+1)+' 帧字幕',5,3,200+i*45,85,{
    object:'结尾第 '+(i+1)+' 帧',receipt:'未发现字幕遮挡。'
  }))
])
