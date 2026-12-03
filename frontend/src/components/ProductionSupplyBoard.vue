<template>
  <PageSection title="生产需求统筹" description="勾选兼容需求合并生产，或分配给已有任务。按需求先后顺序分配，数量不足时保留剩余缺口。">
    <template #actions><el-button @click="load">刷新</el-button></template>
    <el-table :data="data.demands" @selection-change="selected=$event">
      <el-table-column type="selection" />
      <el-table-column prop="number" label="需求编号" min-width="170" />
      <el-table-column prop="product" label="产品" />
      <el-table-column prop="specification" label="规格" />
      <el-table-column prop="packaging" label="包装" />
      <el-table-column prop="required" label="需求量" />
      <el-table-column prop="planned" label="已安排供应" />
      <el-table-column prop="received" label="合格入库兑现" />
      <el-table-column prop="pending" label="尚需安排" />
    </el-table>
    <div style="display:flex;gap:12px;margin-top:16px">
      <el-button @click="createVisible=true">合并创建生产任务</el-button>
      <el-select v-model="taskId" placeholder="选择已有任务" filterable>
        <el-option v-for="t in compatibleTasks" :key="t.id" :value="t.id" :label="t.number+' · 预计余量 '+t.free" />
      </el-select>
      <el-button @click="allocate">按剩余缺口分配</el-button>
    </div>
    <el-dialog v-model="createVisible" title="合并生产任务" width="580px">
      <el-form label-width="110px">
        <el-form-item label="选中需求量">{{ selectedTotal }}</el-form-item>
        <el-form-item label="期望产量"><el-input-number v-model="form.planned_quantity" :min=".0001" :precision="4" /></el-form-item>
        <el-form-item label="执行工人"><el-select v-model="form.worker_id"><el-option v-for="u in workers" :key="u.id" :value="u.id" :label="u.full_name+'（编号 '+u.id+'）'" /></el-select></el-form-item>
        <el-form-item label="生产车间"><el-input v-model.trim="form.workshop" /></el-form-item>
        <el-form-item label="目标仓库"><el-select v-model="form.warehouse_id"><el-option v-for="w in warehouses" :key="w.id" :value="w.id" :label="w.name" /></el-select></el-form-item>
        <el-form-item label="生产要求"><el-input v-model="form.notes" type="textarea" /></el-form-item>
      </el-form>
      <template #footer><el-button :loading="busy" @click="create">创建任务</el-button></template>
    </el-dialog>
  </PageSection>
</template>
<script setup>
import {computed,onMounted,reactive,ref,watch} from 'vue'
import ElButton from 'element-plus/es/components/button/index.mjs'
import ElTable,{ElTableColumn} from 'element-plus/es/components/table/index.mjs'
import ElSelect,{ElOption} from 'element-plus/es/components/select/index.mjs'
import ElDialog from 'element-plus/es/components/dialog/index.mjs'
import ElForm,{ElFormItem} from 'element-plus/es/components/form/index.mjs'
import ElInput from 'element-plus/es/components/input/index.mjs'
import ElInputNumber from 'element-plus/es/components/input-number/index.mjs'
import {ElMessage} from 'element-plus/es/components/message/index.mjs'
import PageSection from './PageSection.vue'
import {get,post} from '../api/client'
const emit=defineEmits(["changed"])
const data=ref({demands:[],tasks:[]}),selected=ref([]),taskId=ref(null),createVisible=ref(false),busy=ref(false)
const workers=ref([]),warehouses=ref([])
const form=reactive({planned_quantity:1,worker_id:null,workshop:'',warehouse_id:null,notes:''})
const selectedTotal=computed(()=>Number(selected.value.reduce((sum,d)=>sum+Number(d.pending),0).toFixed(4)))
const compatibleTasks=computed(()=>data.value.tasks.filter(t=>selected.value.length && selected.value.every(d=>d.product_id===t.product_id && (!d.packaging_id || d.packaging_id===t.packaging_id) && (!d.warehouse_id || d.warehouse_id===t.warehouse_id))))
watch(selectedTotal,value=>{
  form.planned_quantity=value
  form.warehouse_id=selected.value.find(d=>d.warehouse_id)?.warehouse_id || null
})
async function load(){data.value=await get('/api/production/supply',{force:true})}
function validate(){
  if(!selected.value.length || selectedTotal.value<=0)throw Error('请勾选有剩余缺口的需求')
  if(!selected.value.every(d=>d.product_id===selected.value[0].product_id))throw Error('请选择相同产品的需求')
  if(new Set(selected.value.map(d=>d.packaging_id).filter(Boolean)).size>1)throw Error('请选择包装一致的需求')
  if(new Set(selected.value.map(d=>d.warehouse_id).filter(Boolean)).size>1)throw Error('请选择履约仓库一致的需求')
}
async function allocate(){
  try{
    validate()
    const task=data.value.tasks.find(t=>t.id===taskId.value)
    if(!task)throw Error('请选择生产任务')
    let remaining=Number(task.free)
    const demands=[...selected.value].sort((a,b)=>a.id-b.id).map(d=>{
      const quantity=Math.min(Number(d.pending),remaining)
      remaining-=quantity
      return {demand_id:d.id,quantity:String(quantity)}
    }).filter(d=>Number(d.quantity)>0)
    if(!demands.length)throw Error('该任务没有未分配余量')
    await post('/api/production/supply/allocate',{task_id:taskId.value,demands})
    await load();emit('changed');ElMessage.success('预计供应已分配')
  }catch(e){ElMessage.error(e.message)}
}
async function create(){
  if(busy.value)return
  try{
    validate()
    if(!form.worker_id || !form.workshop || !form.warehouse_id)throw Error('请填写执行工人、车间和目标仓库')
    busy.value=true
    await post('/api/production/supply/tasks',{...form,product_id:selected.value[0].product_id,packaging_config_id:selected.value.find(d=>d.packaging_id)?.packaging_id,demand_ids:selected.value.map(d=>d.id)})
    createVisible.value=false
    await load();emit('changed');ElMessage.success('合并生产任务已创建')
  }catch(e){ElMessage.error(e.message)}finally{busy.value=false}
}
onMounted(async()=>{
  await load()
  ;[workers.value,warehouses.value]=await Promise.all([get('/api/production/plan-users'),get('/api/master-data/warehouses')])
})
</script>
