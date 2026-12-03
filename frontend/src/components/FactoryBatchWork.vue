<template>
  <div>
  <PageSection v-if="!embedded && (!approvals || rows.length)" :title="approvals ? '生产待审批' : title">
    <template #actions><slot name="actions" /></template>
    <form class="filters" @submit.prevent="load">
      <input v-model.trim="search" aria-label="查找任务或批号" placeholder="任务号、产品、工人或原料／成品批号" />
      <select v-if="!approvals" v-model="closed" aria-label="任务状态" @change="load"><option :value="false">进行中</option><option :value="true">已结案</option></select>
      <button>查询</button>
    </form>
    <table><thead><tr><th>任务 / 车间</th><th>产品 / 规格 / 包装</th><th>执行工人</th><th>期望产量</th><th>库管实收</th><th>状态 / 打印</th><th>操作</th></tr></thead>
      <tbody><tr v-for="r in rows" :key="r.id"><td><button class="link" @click="open(r)">{{ r.task_no }}</button><small>{{ r.workshop }}</small></td>
        <td>{{ r.product }}<small>{{ [r.specification,r.packaging].filter(Boolean).join(' · ') }}</small></td><td>{{ r.worker }}</td>
        <td>{{ r.expected }} {{ r.unit }}</td><td>{{ r.produced }} {{ r.unit }}</td><td>{{ label(r.status) }}<small>{{ printLabel(r.print_status) }}</small></td>
        <td><div class="task-actions"><button @click="open(r)">详情</button><button v-if="r.status==='factory_open' && r.rights?.worker" class="primary" @click="beginIssue(r)">申请领料</button><button @click="printTask(r)">打印任务单</button><button @click="queuePrint(r)">自动打印</button><button @click="openRuns(r)">日生产记录</button></div></td></tr></tbody></table>
    <p v-if="!rows.length">当前没有匹配的生产任务。</p>
  </PageSection>
    <ElDialog v-model="visible" :title="task?.task_no + ' · ' + task?.product" width="min(1100px, 94vw)" destroy-on-close>
      <div v-if="d" class="work">
        <p>{{ task.workshop }} · {{ task.worker }} · {{ task.specification }} · {{ task.packaging }} · {{ d.warehouse }}</p>
        <p v-if="d.notes">{{ d.notes }}</p>
        <div class="metrics"><span>期望产量 <b>{{ task.expected }} {{ task.unit }}</b></span><span>累计实收 <b>{{ task.produced }} {{ task.unit }}</b></span><span>{{ label(task.status) }}</span></div>
        <div class="task-actions"><button v-if="active && d.rights.worker" class="primary" @click="beginIssue(task)">申请领料</button><button @click="printTask(task)">打印任务单</button><button @click="openRuns(task)">日生产记录</button></div>
        <h3>领退料与用料核对</h3>
        <table><thead><tr><th>原料</th><th>任务用量范围</th><th>累计核定实发</th><th>累计净实领</th><th>累计实耗</th><th></th></tr></thead><tbody><tr v-for="m in d.materials" :key="m.id">
          <td>{{ m.name }}</td><td>{{ m.limits.join(' ～ ') }} {{ m.unit }}</td><td>{{ m.issued }} {{ m.unit }}</td><td>{{ m.net }} {{ m.unit }}</td><td>{{ m.consumed }} {{ m.unit }}</td>
          <td><button v-if="active && d.rights.worker" @click="start('issue', m)">申请领料</button></td></tr></tbody></table>
        <table v-if="d.tickets.length"><thead><tr><th>单号 / 类型</th><th>原料 / 批号</th><th>申请量 / 库管核定实发或实退</th><th>待耗或可退</th><th>状态 / 凭证</th><th>操作</th></tr></thead>
          <tbody><tr v-for="t in d.tickets" :key="t.id"><td>#{{ t.id }} {{ label(t.kind) }}</td><td>{{ t.material }}<small>{{ t.batch }}</small></td>
            <td>{{ t.requested }} / {{ t.actual }}<small v-if="t.confirmed_by">库管核定人 {{ t.confirmed_by }}</small></td><td>{{ t.available }}</td><td>{{ label(t.status) }} <a v-if="t.attachment_id" :href="fileUrl(t.attachment_id)" target="_blank">单据</a><small>{{ t.note }}</small></td>
            <td><button v-if="t.status==='pending' && d.rights.raw" @click="start('post',t)">{{ t.kind==='issue'?'核定并出库':'核定并退库' }}</button>
            <button v-if="t.applicant===auth.user?.id && ['pending','review'].includes(t.status)" @click="withdraw(t)">撤回</button>
            <template v-if="t.status==='review' && d.rights.supervisor"><button @click="review(t,true)">通过</button><button @click="review(t,false)">驳回</button></template>
            <button v-if="active && d.rights.worker && Number(t.available)>0" @click="start('return',t)">申请退料</button></td></tr></tbody></table>
        <h3>实收、质检与库位</h3>
        <button v-if="active && d.rights.finished && available.length" @click="start('receipt')">登记待检实收</button>
        <table v-if="d.lots.length"><thead><tr><th>批号 / 实收</th><th>状态 / 库位</th><th>质检 / 凭证</th><th>操作</th></tr></thead><tbody>
          <tr v-for="l in d.lots" :key="l.id"><td>{{ l.batch }}<small>{{ l.quantity }} {{ task.unit }}，取样耗用 {{ l.sample }}</small></td>
            <td>{{ label(l.status) }}<small>{{ l.location }}</small></td><td>{{ l.grade || '待检' }} · <a :href="fileUrl(l.attachment_id)" target="_blank">核算单</a><small>{{ l.disposition }}</small></td>
            <td><button @click="start('trace', l)">追溯</button>
              <button v-if="['putaway','isolate'].includes(l.status) && d.rights.finished" @click="start('move',l)">{{ l.status==='putaway'?'正式入库':'转入不合格区' }}</button>
              <button v-if="l.status==='reworking' && d.rights.finished" @click="start('rework',l)">返工实收</button>
              <button v-if="l.status==='isolated' && d.rights.supervisor" @click="start('dispose',l)">不合格处置</button></td></tr></tbody></table>
        <p v-else>尚无实收批次。</p>
        <p v-if="task.close_note">结案说明 · {{ task.close_note }}</p>
        <button v-if="active && d.rights.worker" @click="start('close')">用料核对并结案</button>
        <template v-if="task.status==='factory_review' && d.rights.supervisor"><button @click="start('close')">审核结案</button></template>
      </div>
    </ElDialog>
    <ElDialog v-model="runsVisible" title="日生产记录与成品批次" width="min(1080px, 94vw)" append-to-body>
      <div v-if="d" class="work">
        <p>{{ task.task_no }} · {{ task.product }} · {{ task.packaging }}</p>
        <p v-if="!d.runs?.length">尚未建立日生产记录，首次核对实收时自动建立。</p>
        <section v-for="run in d.runs" :key="run.id" class="daily-run">
          <h3>{{ run.run_no }} · {{ run.production_date }}</h3>
          <p>车间 {{ run.workshop }} · 执行工人 {{ run.worker }}（{{ run.worker_no }}） · 生产负责人 {{ run.responsible }}</p>
          <p>当日首次生产实收 {{ run.received }} {{ run.unit }} · 返工复收 {{ run.rework_received }} {{ run.unit }}</p>
          <h4>实际耗料（依据本日原始成品批次，返工沿用部分不重复计入）</h4>
          <table><thead><tr><th>原料</th><th>原料批号</th><th>领料单</th><th>实际消耗</th></tr></thead><tbody><tr v-for="m in run.inputs" :key="m.ticket_id+'-'+m.batch_no"><td>{{ m.material }}</td><td>{{ m.batch_no }}</td><td>#{{ m.ticket_id }}</td><td>{{ m.consumed }} {{ m.unit }}</td></tr></tbody></table>
          <h4>对应成品批次</h4>
          <table><thead><tr><th>批号</th><th>实收数量</th><th>质检 / 状态</th><th>库位</th><th>核算凭证</th></tr></thead><tbody><tr v-for="l in run.lots" :key="l.id"><td>{{ l.batch_no }}<small>{{ l.rework?'返工复收':'' }} {{ l.received_at }}</small></td><td>{{ l.quantity }} {{ run.unit }}</td><td>{{ l.grade || '待检' }} · {{ label(l.status) }}</td><td>{{ l.location || '未填写' }}</td><td><a :href="fileUrl(l.attachment_id)" target="_blank">核算单</a></td></tr></tbody></table>
        </section>
      </div>
    </ElDialog>
    <ElDialog v-model="editing" :title="action==='post' ? (target.kind==='issue' ? '库管核定数量并出库' : '库管核定退料并入库') : label(action)" width="min(560px, 92vw)" append-to-body destroy-on-close>
      <form v-if="action!=='trace'" class="entry" @submit.prevent="submit">
        <strong>{{ target.material || target.name || target.batch || task.product }}</strong>
        <label v-if="action==='issue'">选择原料<select v-model.number="f.material_id" required><option v-for="m in d.materials" :key="m.id" :value="m.id">{{ m.name }} · {{ m.unit }} · 累计净实领 {{ m.net }}</option></select></label>
        <p v-if="action==='post'" class="posting-notice">申请数量 <strong>{{ target.requested }} {{ postingUnit }}</strong>。请核定本次实际{{ target.kind==='issue'?'发料':'退料' }}数量，确认后系统才按核定量{{ target.kind==='issue'?'扣减':'增加' }}原料库存；数量不同需说明原因。</p>
        <label v-if="['rework','receipt','issue','return','post','move'].includes(action)">{{ action==='post' ? (target.kind==='issue'?'库管核定实发数量':'库管核定实退数量') : '本次数量' }} {{ action==='post'?postingUnit:'' }} {{ ['receipt','move','rework'].includes(action)?task.unit:'' }}
          <input v-model="f.quantity" type="number" step="0.0001" :min="action==='move'?0:0.0001" required /></label>
        <template v-if="['receipt','rework'].includes(action)"><label>再次独立填写实收数量<input v-model="f.confirmation" type="number" step="0.0001" required /></label>
          <label v-if="action==='receipt' && !weightPerUnit(task.unit)">每库存单位净重（公斤）<input v-model="f.kg_per_unit" type="number" min=".0001" step=".0001" required /></label>
          <template v-if="action==='receipt'">
            <label v-if="lotCount>1"><select v-model="f.byLot"><option :value="true">逐批登记实际耗料</option><option :value="false">同一锅混料，按批次实重分摊</option></select></label>
            <fieldset v-for="n in f.byLot ? lotCount : 1" :key="n"><legend>{{ f.byLot ? '第 '+n+' 批用料' : '本次混料总用量' }}</legend>
              <label v-for="t in available" :key="t.id">{{ t.material }} · {{ t.batch }} · 可用 {{ t.available }}
                <input :value="f.usage[n]?.[t.id]" type="number" step="0.0001" min="0" :max="t.available" @input="setUsage(n,t.id,$event.target.value)" /></label>
            </fieldset>
          </template></template>
        <label v-if="action==='post' && target.kind==='issue'">原料实物批号<input v-model.trim="f.batch_no" maxlength="80" required /></label>
        <label v-if="['receipt','move','rework'].includes(action)">{{ action!=='move'?'待检区位置':target.status==='isolate'?'不合格区库位':'正式入库库位' }}<input v-model.trim="f.location" maxlength="120" placeholder="选填，待检实收默认待检区" /></label>
        <label v-if="['receipt','post','rework'].includes(action)">纸质{{ action==='receipt'?'入库核算单':'出入库单' }}照片或扫描件<input type="file" accept=".jpg,.jpeg,.png,.pdf" @change="selectFile" required /></label>
        <label v-if="action==='dispose'">处置方式<select v-model="f.decision"><option value="reinspect">申请复检</option><option value="rework">安排返工</option><option value="scrap">确认报废</option></select></label>
        <label v-if="action==='close' && task.status==='factory_review'">审核结果<select v-model="f.approve"><option :value="true">同意结案</option><option :value="false">退回核对</option></select></label>
        <label v-if="['issue','return','dispose','close','post'].includes(action)">说明<textarea v-model.trim="f.note" :required="action==='dispose' || (action==='post' && Number(f.quantity)!==Number(target.requested))" :placeholder="action==='close'?'请先退回余料。剩余差额按损耗登记，请说明原因。':action==='post'?'实发或实退数量有差异时，请填写原因。':'填写原因或生产说明'" /></label>
        <button class="primary" :disabled="busy">{{ busy?'提交中…':action==='post'?(target.kind==='issue'?'批准核定数量并实际出库':'确认核定数量并退库'):'确认提交' }}</button>
      </form>
      <div v-else><h3>{{ target.batch }}</h3><p>待检位置 {{ target.staging }} → 最近确认库位 {{ target.location }}</p>
        <p v-if="target.status==='stored'">当前在库 {{ target.stock.map(b=>b.warehouse+' '+b.quantity+' '+task.unit).join('，') || '0' }}</p>
        <p v-if="target.parent">返工来源批号 {{ target.parent }}</p>
        <p v-for="s in target.sources" :key="s.ticket">原料 {{ d.materials.find(m=>m.id===s.material)?.name }} · {{ s.batch }} · 用量 {{ s.quantity }} · 领料单 #{{ s.ticket }}<small v-for="pr in s.purchases" :key="pr.receipt">{{ pr.supplier }} · {{ pr.order }} · {{ pr.receipt }}</small></p>
        <p v-for="m in target.movements" :key="m.document+m.quantity">{{ m.document }} · {{ m.customer || '仓库作业' }} · {{ m.quantity }} {{ task.unit }}</p>
        <a v-for="doc in reports" :key="doc.id" :href="fileUrl(doc.id)" target="_blank">{{ doc.original_name }} </a></div>
    </ElDialog>
  </div>
</template>
<script setup>
import { ref, computed, onMounted } from 'vue'
import ElDialog from 'element-plus/es/components/dialog/index.mjs'
import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import { ElMessageBox } from 'element-plus/es/components/message-box/index.mjs'
import 'element-plus/es/components/message-box/style/css'
import { printOrderPdf } from '../utils/printPdf'
import { get, post, upload } from '../api/client'
import { useAuthStore } from "../stores/auth"
import PageSection from './PageSection.vue'
import { weightPerUnit } from '../utils/productionUnits'
const rows=ref([]), search=ref(''), closed=ref(false), task=ref(null), d=ref(null), visible=ref(false)
const editing=ref(false), action=ref(''), target=ref({}), f=ref({}), file=ref(null), busy=ref(false), reports=ref([])
const props=defineProps({approvals:Boolean,embedded:Boolean,title:{type:String,default:'生产任务'}})
const emit=defineEmits(['changed'])
const runsVisible=ref(false)
const auth=useAuthStore()
const base='/api/production/factory'
const postingUnit=computed(()=>d.value?.materials.find(m=>m.id===target.value.material_id)?.unit || '')
const active=computed(()=>task.value?.status==='factory_open')
const available=computed(()=>d.value?.tickets.filter(t=>Number(t.available)>0) || [])
const lotCount=computed(()=>{
  if(action.value!=='receipt') return 0
  const unit=task.value.unit.toLowerCase().trim()
  const weight=weightPerUnit(unit) || Number(f.value.kg_per_unit)
  if(!(weight>0 && Number(f.value.quantity)>0)) return 0
  const perLot=Math.floor(1000/weight*10000+1e-8)/10000
  const count=Math.ceil(Number(f.value.quantity)/perLot-1e-10)
  return count<=1000 ? count : 0
})
function setUsage(n,id,value){(f.value.usage[n]??={})[id]=value}
const names={factory_open:'生产中',factory_review:'结案待审批',completed:'已结案',issue:'申请领料',return:'申请退料',withdrawn:'已撤回',review:'待主管审批',pending:'待库管核定',posted:'已核定完成',rejected:'已驳回',rework:'返工实收',reworking:'待返工实收',reworked:'已返工转批',testing:'待检',putaway:'合格待上架',isolate:'待隔离',isolated:'已隔离',stored:'已正式入库',scrapped:'已报废',receipt:'待检实收',post:'实际出入库',move:'确认移库',dispose:'不合格处置',close:'结案核对',trace:'批号追溯'}
const label=k=>names[k]||k
const fileUrl=id=>'/api/files/'+id
async function load(){rows.value=await get(base+'?approvals='+props.approvals+'&closed='+closed.value+'&search='+encodeURIComponent(search.value),{force:true})}
async function open(row,show=true){task.value=row; d.value=await get(base+'/'+row.id,{force:true}); if(show)visible.value=true}
async function beginIssue(row){
  try {
    await open(row)
    if(!d.value.rights.worker) throw Error('请由指定工人或任务创建人申请领料')
    if(!d.value.materials.length) throw Error('任务缺少原料明细，请检查任务BOM')
    await start('issue',d.value.materials[0])
  } catch(e){ElMessage.error(e.message)}
}
async function openRuns(row){try{await open(row,false);runsVisible.value=true}catch(e){ElMessage.error(e.message)}}
const printLabel=k=>({not_queued:'未排队',pending:'待自动打印',leased:'设备打印中',submitted:'已提交，待确认出纸',printed:'已打印',manual_printed:'已手动打印',failed:'打印失败'})[k] || k || ''
async function queuePrint(row){
  try {
    if(['printed','manual_printed','submitted'].includes(row.print_status)) await ElMessageBox.confirm('确认需要再次自动打印这张任务单？','重新打印')
    await post('/api/printing/production-tasks/'+row.id+'/queue',{})
    ElMessage.success('已加入自动打印队列，请保持打印客户端运行')
    await load()
  }catch(e){if(e?.message)ElMessage.error(e.message)}
}
async function printTask(row){
  try{
    if(row.print_status==='leased') throw Error('自动打印设备正在处理，请先核对是否已经出纸')
    await printOrderPdf('production-task',row.id)
    await ElMessageBox.confirm('任务单是否已经实际出纸？确认后将结束该单的自动打印排队。','确认打印',{confirmButtonText:'已经出纸',cancelButtonText:'尚未出纸'})
    await post('/api/printing/production-tasks/'+row.id+'/mark-printed',{})
    await load()
  }catch(e){if(e?.message)ElMessage.error(e.message)}
}
async function refresh(){if(props.embedded){const data=await get(base+'/'+task.value.id,{force:true});d.value=data;task.value=data.task;return}await load(); const r=rows.value.find(r=>r.id===task.value.id); if(r) await open(r); else visible.value=false}
async function start(kind,row={}){
  action.value=kind; target.value=row; file.value=null; reports.value=[]
  f.value={quantity:kind==='post'?row.requested:kind==='move'?(Number(row.quantity)-Number(row.sample)).toFixed(4):null,usage:{},byLot:true,decision:'reinspect',approve:true,note:'',material_id:kind==='issue'?row.id:null,location:['receipt','rework'].includes(kind)?'待检区':''}
  editing.value=true
  if(kind==='trace') reports.value=row.reports
}
async function withdraw(row){
  try {await post(base+'/'+task.value.id+'/tickets/'+row.id+'/withdraw',{}); await refresh()}catch(e){ElMessage.error(e.message)}
}
async function review(row,approve){
  try{await post(base+'/'+task.value.id+'/tickets/'+row.id+'/review',{approve});await refresh()}catch(e){ElMessage.error(e.message)}
}
function selectFile(event){
  file.value=event.target.files[0]
  delete f.value.attachment_id
}
async function submit(){
  if(busy.value)return
  busy.value=true
  try{
    const kind=action.value, row=target.value, data={...f.value}
    let path=kind
    if(['receipt','rework'].includes(kind) && Number(data.confirmation)!==Number(data.quantity))throw Error('两次实收数量不同，请核对')
    if(['post','receipt','rework'].includes(kind)){
      if(!file.value)throw Error('请上传纸质单据')
      if(!f.value.attachment_id){
        const form=new FormData()
        form.append('business_type',kind==='post'?'factory_ticket':kind==='rework'?'factory_rework':'factory_receipt')
        form.append('business_id',kind==='receipt'?task.value.id:row.id)
        form.append('attachment_type','纸质单据');form.append('file',file.value)
        f.value.attachment_id=(await upload('/api/files/upload',form)).id
      }
      data.attachment_id=f.value.attachment_id
    }
    if(kind==='receipt'){
      if(!lotCount.value) throw Error('请核对实重和计量单位')
      const line=n=>Object.fromEntries(Object.entries(data.usage[n] || {}).filter(([,v])=>Number(v)>0))
      if(data.byLot) data.lot_inputs=Array.from({length:lotCount.value},(_,i)=>line(i+1))
      else data.inputs=line(1)
      delete data.usage
    }
    if(kind==='rework')path='lots/'+row.id+'/rework-receipt'
    if(kind==='post')path='tickets/'+row.id+'/post'
    if(kind==='issue'||kind==='return'){
      path='materials';data.kind=kind;data.material_id=kind==='issue'?f.value.material_id:row.material_id
      if(kind==='return')data.source_id=row.id
    }
    if(kind==='move'||kind==='dispose'){path='lots/'+row.id+'/'+kind;data.reason=data.note}
    await post(base+'/'+task.value.id+'/'+path,data)
    emit('changed')
    editing.value=false;ElMessage.success('已登记');await refresh()
  }catch(e){ElMessage.error(e.message)}finally{busy.value=false}
}
onMounted(()=>{if(!props.embedded)load()})
async function focus(id){const row=rows.value.find(r=>r.id===id); if(row) await open(row); return Boolean(row)}
async function openOperation(row,execute=false){
  d.value=await get(base+'/'+row.factory_task_id,{force:true})
  task.value=d.value.task; visible.value=true
  if(!execute)return
  if(row.source_type==='factory_ticket')await start('post',d.value.tickets.find(t=>t.id===row.source_id))
  else if(row.source_type==='factory_receipt_ready')await start('receipt')
  else if(row.source_type==='factory_rework')await start('rework',d.value.lots.find(l=>l.id===row.source_id))
  else if(row.source_type==='factory_lot')await start('move',d.value.lots.find(l=>l.id===row.source_id))
  f.value.inventory_request_id=row.id
}
defineExpose({load,focus,openOperation})
</script>
<style scoped>
.posting-notice{background:#edf6ff;padding:12px;border-radius:6px;line-height:1.7;margin:0}
.task-actions{display:flex;gap:6px;flex-wrap:wrap}.daily-run{border:1px solid #dae1e7;padding:14px;margin:14px 0;border-radius:8px}
.filters,.metrics{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:12px 0}.filters input{min-width:250px}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;border-bottom:1px solid #dae1e7;padding:10px 8px}th,.metrics{background:#f1f5f7}small{display:block;color:#586977}button,input,select,textarea{font:inherit;border:1px solid #bac8d4;border-radius:5px;padding:6px 9px;background:white}button{cursor:pointer;color:#175882}.link{border:none;padding:0}.primary{background:#155b7a;color:white}.entry,.entry label{display:grid;gap:8px}.entry{gap:16px}.metrics{padding:12px}.work{overflow:auto}.work h3{margin:20px 0 8px}a{color:#145c85}
</style>

