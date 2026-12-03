<template>
  <div class="page-stack">
    <el-row :gutter="12" class="summary-row">
      <el-col :span="6"><el-card shadow="hover"><div class="summary-label">生产计划</div><div class="summary-value">{{ rows.length }}</div></el-card></el-col>
      <el-col :span="6"><el-card shadow="hover"><div class="summary-label">日常生产计划</div><div class="summary-value">{{ routinePlanCount }}</div></el-card></el-col>
      <el-col :span="6"><el-card shadow="hover"><div class="summary-label">已转任务</div><div class="summary-value">{{ convertedCount }}</div></el-card></el-col>
      <el-col :span="6"><el-card shadow="hover"><div class="summary-label">待转任务</div><div class="summary-value">{{ pendingConvertCount }}</div></el-card></el-col>
    </el-row>

    <PageSection title="生产计划" description="日常计划按选定工作日生成任务，实际产量由库管称重确认。">
      <template #actions>
        <el-button @click="load">刷新</el-button>
        <el-button v-if="canManage" @click="generateTodayTasks">生成今日日常任务</el-button><el-button v-if="canManage" type="primary" @click="openCreate">新增计划</el-button>
      </template>

      <el-table :data="pagedRows" stripe>
        <el-table-column prop="plan_no" label="计划号" width="150" />
        <el-table-column prop="line_name" label="车间" />
        <el-table-column prop="planned_quantity" label="期望产量" />
        <el-table-column label="计划模式" width="110"><template #default="scope"><el-tag :type="scope.row.plan_mode === 'routine' ? 'success' : 'info'">{{ scope.row.plan_mode === 'routine' ? '日常生产' : '订单生产' }}</el-tag></template></el-table-column>
        <el-table-column prop="product_name" label="产品" min-width="160" />
        <el-table-column label="生产频率" width="160">
          <template #default="scope">{{ scope.row.plan_mode === 'routine' ? weekdayText(scope.row.routine_weekdays) : '单次' }}</template>
        </el-table-column>
        <el-table-column prop="assigned_user_name" label="执行工人" width="120" />
        <el-table-column prop="status_label" label="状态" width="120">
          <template #default="scope"><el-tag :type="statusType(scope.row.status)">{{ scope.row.status_label }}</el-tag></template>
        </el-table-column>
        <el-table-column label="操作" width="240" fixed="right">
          <template #default="scope">
            <el-button v-if="canManage && !scope.row.converted_task_id" size="small" text type="primary" @click="openEdit(scope.row)">编辑</el-button>
            <el-button size="small" text type="info" @click="exportPlan(scope.row)">导出</el-button>
            <el-button v-if="canManage && !scope.row.routine_weekdays?.length && !scope.row.converted_task_id" size="small" text type="success" @click="openConvert(scope.row)">转生产任务</el-button>
            <el-button v-else-if="scope.row.converted_task_id" size="small" text type="primary" @click="goTask(scope.row.converted_task_id)">查看任务</el-button>
          </template>
        </el-table-column>
      </el-table>
      <AppPagination
        v-model:page="pagination.page"
        v-model:page-size="pagination.pageSize"
        :total="total"
        :page-sizes="pageSizes"
      />
    </PageSection>

    <el-dialog v-model="dialogVisible" :title="dialogMode === 'create' ? '新增生产计划' : dialogMode === 'convert' ? '确认生产任务' : '编辑生产计划'" width="980px">
      <el-form :model="form" label-width="100px">
        <el-row :gutter="16">
          <el-col :span="12"><el-form-item v-if="dialogMode !== 'convert'" label="计划模式"><el-radio-group v-model="form.plan_mode"><el-radio-button label="routine">日常生产</el-radio-button><el-radio-button label="order">订单生产</el-radio-button></el-radio-group></el-form-item></el-col>
          <el-col :span="12"><el-form-item label="产品"><el-select v-model="form.product_id" :disabled="dialogMode === 'convert'" filterable style="width: 100%"><el-option v-for="item in products" :key="item.id" :label="[item.name, item.specification, item.unit].filter(Boolean).join(' · ')" :value="item.id" /></el-select></el-form-item></el-col>
          <el-col v-if="form.plan_mode === 'order'" :span="12"><el-form-item label="关联订单"><el-select v-model="form.sales_order_id" :disabled="dialogMode === 'convert'" clearable filterable style="width: 100%"><el-option v-for="item in salesOrders" :key="item.id" :label="item.order_no" :value="item.id" /></el-select></el-form-item></el-col>
          <el-col :span="12"><el-form-item label="包装"><el-select v-model="form.detail_json.packaging_config_id" clearable placeholder="使用产品 BOM 包装"><el-option v-for="item in packages" :key="item.id" :label="item.packaging_name" :value="item.id" /></el-select></el-form-item></el-col>
          <el-col :span="12"><el-form-item label="入库仓库"><el-select v-model="form.detail_json.warehouse_id" clearable placeholder="默认工厂仓"><el-option v-for="warehouse in warehouses" :key="warehouse.id" :value="warehouse.id" :label="warehouse.name" /></el-select></el-form-item></el-col>
          <el-col :span="12"><el-form-item label="期望产量"><el-input-number v-model="form.planned_quantity" :min="0.01" style="width: 100%" /></el-form-item></el-col>
          <el-col v-if="dialogMode !== 'convert' && form.plan_mode === 'routine'" :span="24"><el-form-item label="重复生产"><el-checkbox-group v-model="form.routine_weekdays"><el-checkbox v-for="day in weekdays" :key="day.value" :label="day.value">{{ day.label }}</el-checkbox></el-checkbox-group><div class="toolbar-tip">单次计划可直接转任务。选择工作日后，每个选定日期生成一张任务。</div></el-form-item></el-col>
          <el-col :span="12"><el-form-item label="执行工人"><el-select v-model="form.assigned_user_id" clearable filterable style="width: 100%"><el-option v-for="item in productionUsers" :key="item.id" :label="item.full_name+'（编号 '+item.id+'）'" :value="item.id" /></el-select></el-form-item></el-col>
          <el-col :span="12"><el-form-item label="车间"><el-input v-model="form.line_name" placeholder="例如：1#产线 / 白班" /></el-form-item></el-col>
          <el-col :span="24"><el-form-item label="生产要求"><el-input v-model="form.scheduling_note" type="textarea" :rows="3" /></el-form-item></el-col>
        </el-row>
      </el-form>



      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" @click="submit">{{ dialogMode === 'create' ? '创建' : dialogMode === 'convert' ? '生成任务' : '保存' }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/checkbox/style/css'
import 'element-plus/es/components/card/style/css'
import 'element-plus/es/components/col/style/css'
import 'element-plus/es/components/dialog/style/css'
import 'element-plus/es/components/form/style/css'
import 'element-plus/es/components/input/style/css'
import 'element-plus/es/components/input-number/style/css'
import 'element-plus/es/components/message/style/css'
import 'element-plus/es/components/row/style/css'
import 'element-plus/es/components/radio/style/css'
import 'element-plus/es/components/select/style/css'
import 'element-plus/es/components/table/style/css'
import 'element-plus/es/components/tag/style/css'

import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import ElButton from 'element-plus/es/components/button/index.mjs'
import ElCheckbox, { ElCheckboxGroup } from 'element-plus/es/components/checkbox/index.mjs'
import ElCard from 'element-plus/es/components/card/index.mjs'
import ElCol from 'element-plus/es/components/col/index.mjs'
import ElDialog from 'element-plus/es/components/dialog/index.mjs'
import ElForm, { ElFormItem } from 'element-plus/es/components/form/index.mjs'
import ElInput from 'element-plus/es/components/input/index.mjs'
import ElInputNumber from 'element-plus/es/components/input-number/index.mjs'
import ElRow from 'element-plus/es/components/row/index.mjs'
import { ElRadioButton, ElRadioGroup } from 'element-plus/es/components/radio/index.mjs'
import ElSelect, { ElOption } from 'element-plus/es/components/select/index.mjs'
import ElTable, { ElTableColumn } from 'element-plus/es/components/table/index.mjs'
import ElTag from 'element-plus/es/components/tag/index.mjs'

import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'

import { get, post, put } from '../../api/client'
import AppPagination from '../../components/AppPagination.vue'
import PageSection from '../../components/PageSection.vue'
import { useLocalPagination } from '../../composables/useLocalPagination'
import { useAuthStore } from '../../stores/auth'
import { statusType } from '../../utils/format'

const router = useRouter()
const auth = useAuthStore()
const canManage = computed(() => ['production', 'system_admin'].includes(auth.user?.role_code))
const rows = ref([])
const products = ref([])
const packages = ref([])
const warehouses = ref([])
const salesOrders = ref([])
const productionUsers = ref([])
const dialogVisible = ref(false)
const dialogMode = ref('create')
const editingId = ref(null)

const { pagination, total, pageSizes, pagedItems: pagedRows } = useLocalPagination(rows)

const pendingConvertCount = computed(() => rows.value.filter(item => !item.converted_task_id && !item.routine_weekdays?.length).length)
const convertedCount = computed(() => rows.value.filter((item) => !!item.converted_task_id).length)
const routinePlanCount = computed(() => rows.value.filter((item) => item.plan_mode === 'routine').length)
const weekdays = [{ value: 0, label: '周一' }, { value: 1, label: '周二' }, { value: 2, label: '周三' }, { value: 3, label: '周四' }, { value: 4, label: '周五' }, { value: 5, label: '周六' }, { value: 6, label: '周日' }]

const form = reactive({
  plan_name: '',
  plan_mode: 'routine',
  routine_weekdays: [],
  period_type: 'custom',
  period_start: '',
  period_end: '',
  product_id: null,
  sales_order_id: null,
  assigned_user_id: null,
  planned_quantity: 1,
  scheduled_start_at: '',
  scheduled_end_at: '',
  priority: 'normal',
  line_name: '',
  scheduling_note: '',
  detail_json: {},
  status: 'planned'
})

function weekdayText(values) { const picked = new Set(values || []); return weekdays.filter((day) => picked.has(day.value)).map((day) => day.label).join('、') || '单次' }

function resetForm() {
  editingId.value = null
  Object.assign(form, {
    plan_name: '',
    plan_mode: 'routine',
    routine_weekdays: [],
    period_type: 'custom',
    period_start: '',
    period_end: '',
    product_id: null,
    sales_order_id: null,
    assigned_user_id: null,
    planned_quantity: 1,
    scheduled_start_at: '',
    scheduled_end_at: '',
    priority: 'normal',
    line_name: '',
    scheduling_note: '',
    detail_json: {},
    status: 'planned'
  })
}

function openCreate() {
  dialogMode.value = 'create'
  resetForm()
  dialogVisible.value = true
}

function openEdit(row) {
  dialogMode.value = 'edit'
  editingId.value = row.id
  Object.assign(form, {
    plan_name: row.plan_name || '',
    plan_mode: row.plan_mode || 'order',
    routine_weekdays: row.routine_weekdays || [],
    period_type: row.period_type || 'custom',
    period_start: row.period_start || '',
    period_end: row.period_end || '',
    product_id: row.product_id,
    sales_order_id: row.sales_order_id,
    assigned_user_id: row.assigned_user_id,
    planned_quantity: row.planned_quantity || 1,
    scheduled_start_at: row.scheduled_start_at || '',
    scheduled_end_at: row.scheduled_end_at || '',
    priority: row.priority || 'normal',
    line_name: row.line_name || '',
    scheduling_note: row.scheduling_note || '',
    detail_json: {
      ...row.detail_json,
      arrangement: row.detail_json?.arrangement || '',
      shift: row.detail_json?.shift || '',
      target_note: row.detail_json?.target_note || ''
    },
    status: row.status || 'planned'
  })
  dialogVisible.value = true
}

function openConvert(row) { openEdit(row); dialogMode.value = "convert" }

async function submit() {
  if (!form.product_id) return ElMessage.warning("请选择产品")
  const needsSettings = dialogMode.value === "convert" || (form.plan_mode === "routine" && form.routine_weekdays.length)
  if (needsSettings && (!form.assigned_user_id || !form.line_name?.trim() || !(form.planned_quantity > 0))) return ElMessage.warning("请填写产品、期望产量、车间和执行工人")
  if (dialogMode.value === "convert") return convertToTask()
  const payload = {
    ...form,
    routine_weekdays: form.plan_mode === "routine" ? form.routine_weekdays : [],
    sales_order_id: form.plan_mode === "order" ? form.sales_order_id : null,
    detail_json: { ...form.detail_json }
  }
  if (dialogMode.value === 'create') {
    await post('/api/production/plans', payload)
    ElMessage.success('生产计划已创建')
  } else {
    await put(`/api/production/plans/${editingId.value}`, payload)
    ElMessage.success('生产计划已更新')
  }
  dialogVisible.value = false
  await load()
}

function exportPlan(row) {
  window.open(`/api/production/plans/${row.id}/export`, '_blank')
}

async function convertToTask() {
  try {
    await post(`/api/production/plans/${editingId.value}/convert-task`, {worker_id:form.assigned_user_id, workshop:form.line_name, planned_quantity:form.planned_quantity, packaging_config_id:form.detail_json.packaging_config_id || null, notes:form.scheduling_note})
    dialogVisible.value = false
    ElMessage.success('生产计划已转为生产任务')
    await load()
  } catch (error) {
    ElMessage.error(error?.message || '转生产任务失败')
  }
}

async function generateTodayTasks() { try { const result = await post('/api/production/plans/generate-routine-tasks', {}); ElMessage.success(result.created_count ? `已生成 ${result.created_count} 张日常生产任务` : '今天没有待生成的日常生产任务'); await load() } catch (error) { ElMessage.error(error?.message || '生成日常生产任务失败') } }

function goTask(taskId) {
  router.push({ path: '/production/tasks', query: { focusId: String(taskId) } })
}

async function load() {
  rows.value = await get('/api/production/plans')
}

onMounted(async () => {
  warehouses.value = await get("/api/master-data/warehouses")
  packages.value = await get("/api/master-data/packaging-configs?entity_type=global&active_only=true")
  const [planRows, productRows, orderRows, userRows] = await Promise.all([
    get('/api/production/plans'),
    get('/api/master-data/products'),
    get('/api/sales/orders'),
    get('/api/production/plan-users')
  ])
  rows.value = planRows
  products.value = productRows
  salesOrders.value = orderRows
  productionUsers.value = userRows
})
</script>

<style scoped>
.page-stack { display: flex; flex-direction: column; gap: 16px; }
.summary-row { margin-bottom: 0; }
.summary-label { color: #909399; margin-bottom: 8px; }
.summary-value { font-size: 28px; font-weight: 700; color: #0f5c90; }
.detail-toolbar { margin-bottom: 12px; font-weight: 600; }
</style>
