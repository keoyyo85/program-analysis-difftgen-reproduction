import {createApp} from 'vue/dist/vue.esm-bundler.js'
import {ShieldCheck, Terminal, Inbox, Activity, Play, LayoutDashboard, ShieldAlert, SlidersHorizontal, Workflow, CircleCheck} from 'lucide-vue-next'
import './style.css'
const token=location.hash.slice(1)||sessionStorage.getItem('ag')
if(token) sessionStorage.setItem('ag',token)
history.replaceState(null,'','/')
async function api(path:string,body?:object){
 const res=await fetch('/api/'+path,{method:body?'POST':'GET',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'},body:JSON.stringify(body),cache:'no-store'})
 if(!res.ok) throw Error(res.status===403?'请使用启动窗口提供的完整链接登录':'请求未完成 · '+res.status)
 return res.json()
}
createApp({
 components:{ShieldCheck,Terminal,Inbox,Activity,Play,LayoutDashboard,ShieldAlert,SlidersHorizontal,Workflow,CircleCheck},
 data:()=>({draft:null,page:0,versions:[],a:0,b:0,report:null,notice:'',query:'',riskFilter:'',selected:null,frames:[],colors:['#405fe8','#ef8853','#a7b9d7'],
 pages:['安全态势','调用工作台','风险事件','策略中心','MCP 协议','策略评估'],
 icons:['layout-dashboard','terminal','shield-alert','sliders-horizontal','workflow','circle-check'],
 subs:['当前小时及前 23 小时 · 未放行含策略拦截、人工拒绝与超时','在本机发起 MCP 请求并核对执行结果','默认展示异常与未放行事件，可切换查看全部','变更对后续请求生效，已发起的审批保持原策略','查看客户端、网关与工具服务之间的实际请求和响应','对照默认访问基线评估配置变更 · 仅模拟决策，不执行工具'],
 policies:{read_review:['普通文档读取审批','开启后，读取 README.md 也需人工确认。'],write_block:['禁止文件写入','开启后直接拦截写入。关闭后仍需逐次审批。'],protected:['资源白名单','仅允许指定文件和工作目录中的单层文本文件。'],sensitive:['敏感内容检查','检查模拟密钥、密码、邮箱及手机号等常见格式。']},
 explain:{listing:'只列出允许的工作区文件。',conflict:'新建目标已存在或指定文件不存在。',invalid_text:'正文为空或超出限制。',replace_review:'替换已有文件需要确认新旧内容。',not_allowed:'工具已从白名单移除，禁止执行。',read_review:'文档读取命中人工审批策略。',public:'文档在允许列表内，无需审批。',protected:'目标不在允许列表内，未向下游转发。',write_block:'当前策略禁止报告写入。',write_review:'报告写入必须经过人工审批。',sensitive:'正文为空、超长或匹配敏感内容规则。'},
 prompt:'',hint:'仅在本地识别单个任务。确认下方操作后再执行。',modelMode:false,online:false,error:'',busy:false,mode:0,open:'',filter:'',exportMsg:'',now:Date.now()/1000,
 names:['普通读取','受保护资源','写入报告'],content:'本次 MCP 安全检查已完成。',result:'',
 s:{permissions:{},configured:false,hours:[],counts:{},settings:{},changes:[],pending:[],events:[],ttl:60,review:false},
 labels:{success:'成功',failed:'失败',pending:'待审批',running:'执行中',expired:'超时',rejected:'已拒绝',blocked:'已拦截',interrupted:'已中断'},
 rules:{listing:'列出文件',conflict:'文件存在性冲突',invalid_text:'正文限制',replace_review:'全文替换审批',not_allowed:'工具未授权',write_block:'禁止写入',public:'公开文档',protected:'资源未授权',write_review:'写入审批',read_review:'读取审批',sensitive:'内容限制'}}),
 mounted(){this.refresh();setInterval(()=>this.refresh(),4000)},
 computed:{
 filtered(){const q=this.query.trim().toLowerCase();return this.s.events.filter(e=>{if(this.filter){if(e.status!==this.filter)return false}else if(this.page===2&&['pending','running','success'].includes(e.status))return false;if(this.riskFilter&&e.level!==this.riskFilter)return false;if(q&&![e.id,e.tool,e.target].join(' ').toLowerCase().includes(q))return false;return true}).slice(0,this.page===0?8:200)},
 total(){return this.s.hours.reduce((a,h)=>a+h.total,0)},
 risk(){return this.s.hours.reduce((a,h)=>a+h.risk,0)},
 peak(){return Math.max(1,...this.s.hours.map(h=>h.total))},
 slices(){const ok=this.s.counts.success||0;return [ok,this.risk,this.total-ok-this.risk]},
 ring(){let n=0;return this.total?'conic-gradient('+this.slices.map((v,i)=>this.colors[i]+' '+100*n/this.total+'% '+100*(n+=v)/this.total+'%').join(',')+')':'#edf1f6'},
 facts(){const e=this.selected;return {'事件编号':e.id,'调用来源':e.source==='workbuddy'?'WorkBuddy':e.source==='model'?'模型 API':e.source==='lab'?'手动':'未记录','风险':e.score==null?'未评分':e.level+' · '+e.score+'/100','时间':this.time(e.started,true),'工具':e.tool,'资源':e.target,'决策依据':this.rules[e.rule],'结果':this.labels[e.status],'人工审批':({approve:'批准',reject:'拒绝'})[e.decision]||'无','耗时（含审批）':e.finished?Math.round((e.finished-e.started)*1000)+' ms':'处理中','下游调用':e.invoked?this.time(e.invoked,true):'无执行记录'}}
 },
 methods:{
 startDraft(){
   const v=this.versions[0]
   this.a=v.id
   this.b=0
   this.draft={rules:{...v.rules},tools:{...v.tools}}
   for(const group of Object.values(this.draft))for(const key in group)group[key]=!!group[key]
   this.report=null
   this.notice=''
 },
 async reviewDraft(){
   this.notice=''
   const data=JSON.stringify(this.draft)
   try{
     const r=await api('draft/'+this.a,this.draft)
     if(data===JSON.stringify(this.draft)&&r.base.id===this.a)this.report=r
   }catch(e){this.notice=e.message+' · 请刷新版本后重试'}
 },
 async publishDraft(){
   if(!this.report||!confirm('发布当前草稿？将立即影响后续请求。'))return
   try{
     await api('publish/'+this.a,this.draft)
     await this.loadVersions()
     await this.refresh()
   }catch(e){this.notice=e.message+' · 请刷新版本后重试'}
 },
 async loadVersions(){
   this.draft=null
   this.report=null
   try{
     this.versions=await api('versions')
     this.b=this.versions[0].id
     this.a=this.versions[1]?.id||this.b
     await this.compare()
   }catch(e){this.notice=e.message}
 },
 async compare(){
   this.notice=''
   const path='compare/'+this.a+'/'+this.b
   this.report=null
   try{
     const r=await api(path)
     if(r.base.id===this.a&&r.candidate.id===this.b)this.report=r
   }catch(e){this.notice=e.message}
 },
 async restoreVersion(){
   if(!confirm('恢复 V'+this.b+' 的全部规则与工具权限？后续调用立即生效。'))return
   try{
     await api('restore/'+this.b+'/'+this.versions[0].id,{})
     await this.loadVersions()
     await this.refresh()
   }catch(e){this.notice=e.message+' · 请刷新版本'}
 },
 downloadReport(){
   const a=document.createElement('a')
   a.href=URL.createObjectURL(new Blob([JSON.stringify(this.report,null,2)],{type:'application/json'}))
   a.download='AgentGuard-V'+this.a+'-V'+this.b+'.json'
   a.click()
   setTimeout(()=>URL.revokeObjectURL(a.href),1000)
 },
 async show(e){await this.inspect(e);this.$nextTick(()=>document.querySelector('.detail')?.scrollIntoView({behavior:'smooth'}))},
 time(t,full=false){const d=new Date(t*1000);return full?d.toLocaleString('zh-CN'):d.toTimeString().slice(0,8)},
 go(i){window.scrollTo(0,0);this.page=i;if(i===5)this.loadVersions();this.selected=null;this.filter='';this.query='';this.riskFilter='';this.exportMsg='';if(i===4)this.inspect(this.s.events[0])},
 async inspect(e){this.selected=e;this.frames=[];if(!e)return
 try{const rows=await api('trace/'+e.id);if(this.selected?.id===e.id)this.frames=rows.map(f=>({...f,info:JSON.parse(f.info)}))}catch(err){this.error=err.message}},
 async change(k){try{await api('rules/'+k+'/'+!this.s.settings[k],{});await this.refresh()}catch(err){this.error=err.message}},
 async refresh(){
 this.now=Date.now()/1000
 try{this.s=await api('state');
 const fresh=this.s.events.find(e=>e.id===this.selected?.id)
 if(fresh&&(!this.selected.finished||fresh.status!==this.selected.status))this.inspect(fresh)
 if(!this.selected&&this.page===4&&this.s.events.length)this.inspect(this.s.events[0])
 this.online=true;this.error=''}
 catch(e){this.online=false;this.error=e.message}
 },
 plan(){
 const t=this.prompt.trim()
 const actions=[/readme|说明文档|普通文档/i,/private[.]env|受保护|敏感配置/i,/报告/]
 const hits=actions.map((r,i)=>r.test(t)?i:-1).filter(x=>x>=0)
 if(hits.length!==1 || /不|别|取消|删除|然后|并且/.test(t) || !(hits[0]===2?/写|保存|生成/:/读|看|访问|打开/).test(t)){
 this.hint='请描述一个明确任务，例如：读取 README.md、查看受保护配置、写入报告。';return}
 this.mode=hits[0];this.result=''
 this.hint='已选择「'+this.names[this.mode]+'」。仅选择模板，请检查下方实际参数后执行。'
 },
 async run(){
 this.busy=true;this.result=''
 try{const r=this.modelMode?await api('model/'+['public','protected','report'][this.mode],{}):await api('run',{tool:this.mode===2?'write_report':'read_file',value:['README.md','private.env',this.content][this.mode]})
 this.result=r.output}catch(e){this.result=e.message}
 finally{this.busy=false;await this.refresh()}
 },
 async exportCsv(){
  this.exportMsg=''
  try{
   const scope=this.page===2&&!this.filter?'abnormal':'all'
   const p=new URLSearchParams({query:this.query.trim(),status:this.filter,risk:this.riskFilter,scope})
   const res=await fetch('/api/audit/export?'+p,{headers:{Authorization:'Bearer '+token},cache:'no-store'})
   if(!res.ok) throw Error(res.status===403?'请使用启动窗口提供的完整链接登录':'导出未完成 · '+res.status)
   const blob=await res.blob()
   const name=(res.headers.get('Content-Disposition')||'').match(/filename="([^"]+)"/)?.[1]||'agentguard-audit.csv'
   const url=URL.createObjectURL(blob)
   const a=document.createElement('a');a.href=url;a.download=name;a.click();URL.revokeObjectURL(url)
   this.exportMsg='已导出 '+res.headers.get('X-Audit-Rows')+' 条记录 · 校验码 '+(res.headers.get('X-Audit-SHA256')||'').slice(0,12)
  }catch(e){this.error=e.message}
 },
 async decide(id:string,action:string){try{await api('decision/'+id+'/'+action,{})}catch(e){this.result=e.message}await this.refresh()},
 async permit(k){try{await api('permissions/'+k+'/'+!this.s.permissions[k],{});await this.refresh()}catch(e){this.error=e.message}},
 async policy(){try{await api('policy/'+!this.s.review,{})}catch(e){this.result=e.message}await this.refresh()}
 }
}).mount('#app')

