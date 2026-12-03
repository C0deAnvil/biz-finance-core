<template>
  <div class="page-stack">
    <FactoryBatchWork ref="factoryOperations" embedded @changed="load" />
    <InventoryQueuesView ref="salesOperations" embedded @changed="load" />
    <div v-if="pendingOperationCount" class="inventory-inbox-notice" role="status"><span>有 {{ pendingOperationCount }} 项库存作业待处理（含待审批）</span><el-button type="primary" @click="inventoryInboxAnchor?.scrollIntoView({behavior:'smooth',block:'start'})">去处理库存作业</el-button></div>
    <el-row :gutter="12" class="summary-row">
      <el-col :span="6"><el-card shadow="hover"><div class="summary-label">本页库存条目</div><div class="summary-value">{{ filteredRows.length }}</div></el-card></el-col>
      <el-col :span="6"><el-card shadow="hover"><div class="summary-label">本页库存金额</div><div class="summary-value">{{ formatNumber(summary.inventoryAmount) }}</div></el-card></el-col>
      <el-col :span="6"><el-card shadow="hover"><div class="summary-label">本页低于安全库存</div><div class="summary-value text-danger">{{ summary.belowSafety }}</div></el-card></el-col>
      <el-col :span="6"><el-card shadow="hover"><div class="summary-label">本页可置货量</div><div class="summary-value">{{ formatNumber(summary.availableQuantity) }}</div></el-card></el-col>
    </el-row>

    <PageSection title="库存状态" description="点击每行最左侧的“库存详情”，查看在库批号、数量、库位及质检档案。">
      <template #actions>
        <el-select v-model="filters.warehouseId" clearable placeholder="仓库" class="w-180">
          <el-option v-for="item in warehouses" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
        <el-select v-model="filters.itemType" clearable placeholder="类型" class="w-140">
          <el-option label="产品" value="product" />
          <el-option label="原料" value="material" />
          <el-option label="包装" value="packaging" />
        </el-select>
        <el-input v-model="filters.keyword" clearable placeholder="搜索编码 / 名称" class="w-240" />
        <el-switch v-model="filters.alertOnly" inline-prompt active-text="仅预警" inactive-text="全部" />
        <el-button @click="load">刷新</el-button>
        <el-button v-if="canManualOperate" type="primary" plain @click="openManualDialog('inbound')">手工入库</el-button>
        <el-button v-if="canManualOperate" type="warning" plain @click="openManualDialog('outbound')">手工出库</el-button>
        <el-button @click="exportTable">导出</el-button>
      </template>

      <div class="inventory-table-scroll inventory-status-table-scroll">
      <el-table class="inventory-status-table" :data="pagedRows" stripe :fit="false" :row-class-name="stockRowClassName" scrollbar-always-on>
        <el-table-column label="库存详情" width="125" fixed="left" align="center">
          <template #default="scope">
            <el-button v-if="scope.row.id > 0" size="small" type="primary" @click="openBatches(scope.row)">库存详情</el-button>
            <span v-else class="text-muted">暂无库存记录</span>
          </template>
        </el-table-column>
        <el-table-column prop="warehouse_name" label="仓库" width="180" />
        <el-table-column label="类型" width="100">
          <template #default="scope">
            <el-tag :type="scope.row.item_type === 'product' ? 'success' : scope.row.item_type === 'material' ? 'warning' : 'info'">{{ itemTypeLabel(scope.row.item_type) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="item_code" label="编码" width="150" />
        <el-table-column prop="item_name" label="名称" min-width="180" />
        <el-table-column prop="quantity" label="实有库存" width="110">
          <template #header>
            <el-tooltip content="仓库里实际存在的数量" placement="top"><span>实有库存</span></el-tooltip>
          </template>
          <template #default="scope">{{ formatNumber(scope.row.quantity) }}</template>
        </el-table-column>
        <el-table-column prop="reserved_quantity" label="已占用" width="110">
          <template #header>
            <el-tooltip content="成品显示客户订单锁定量；原料还包含未转任务生产需求和生产任务尚未领出的实际申请量" placement="top"><span>已占用</span></el-tooltip>
          </template>
          <template #default="scope">
            <el-tooltip v-if="Number(scope.row.production_reserved_quantity || 0) > 0" placement="top">
              <template #content>
                仓库硬占用 {{ formatNumber(scope.row.warehouse_reserved_quantity) }}；生产计划占用 {{ formatNumber(scope.row.production_reserved_quantity) }}
              </template>
              <span>{{ formatNumber(scope.row.reserved_quantity) }}</span>
            </el-tooltip>
            <span v-else>{{ formatNumber(scope.row.reserved_quantity) }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="available_quantity" label="可置货量" width="110">
          <template #header>
            <el-tooltip content="实有 − 已占用。决定现在能不能给订单置货、能不能发货" placement="top"><span>可置货量</span></el-tooltip>
          </template>
          <template #default="scope">
            <span v-if="scope.row.available_quantity === undefined || scope.row.available_quantity === null" class="text-muted">-</span>
            <span v-else>{{ formatNumber(scope.row.available_quantity) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="在途" width="100">
          <template #header>
            <el-tooltip content="采购在途 + 销售退货在途，尚未入库的数量" placement="top"><span>在途</span></el-tooltip>
          </template>
          <template #default="scope">{{ formatNumber(Number(scope.row.in_transit || 0) + Number(scope.row.purchase_in_transit || 0)) }}</template>
        </el-table-column>
        <el-table-column label="在产预计 / 已分配" width="160"><template #default="scope">{{ formatNumber(scope.row.production_in_transit || 0) }} / {{ formatNumber(scope.row.production_allocated || 0) }}</template></el-table-column>
        <el-table-column prop="expected_available_quantity" label="补货可用量" width="120">
          <template #header>
            <el-tooltip content="实有 − 实物占用 + 在途 + 未分配的在产预计量，用于补货判断。" placement="top"><span>补货可用量</span></el-tooltip>
          </template>
          <template #default="scope">
            <!-- 原先写 expected_available_quantity ?? available_quantity:两者口径不同
                 (前者含在途、后者不含),兜底会在不提示的情况下换一套算法。
                 字段缺失时显示 - ,不做跨口径回退。 -->
            <span v-if="scope.row.expected_available_quantity === undefined || scope.row.expected_available_quantity === null" class="text-muted">-</span>
            <span v-else>{{ formatNumber(scope.row.expected_available_quantity) }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="safety_stock_qty" label="安全库存" width="120"><template #default="scope">{{ formatNumber(scope.row.safety_stock_qty) }}</template></el-table-column>
        <el-table-column prop="avg_unit_cost" label="移动均价" width="120"><template #default="scope">{{ formatUnitCost(scope.row.avg_unit_cost) }}</template></el-table-column>
        <el-table-column prop="inventory_amount" label="库存金额" width="120"><template #default="scope">{{ formatNumber(scope.row.inventory_amount) }}</template></el-table-column>
        <el-table-column label="成本状态" width="220">
          <template #default="scope"><el-tag :type="scope.row.cost_status === 'actual' ? 'success' : scope.row.cost_status === 'estimated' ? 'warning' : 'danger'">{{ costStatusLabel(scope.row.cost_status) }}</el-tag><el-tag v-if="scope.row.opening_cost_pending" type="info" class="ml-4">待首采重估</el-tag></template>
        </el-table-column>
        <el-table-column label="预警" width="100">
          <template #default="scope">
            <el-tag v-if="scope.row.below_safety_stock" type="danger">低库存</el-tag>
            <el-tag v-else type="success">正常</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="updated_at" label="更新时间" min-width="170"><template #default="scope">{{ formatDateTime(scope.row.updated_at) }}</template></el-table-column>
        <el-table-column label="其他操作" width="270" fixed="right">
          <template #default="scope">
            <el-button size="small" text type="primary" @click="openTransactions(scope.row)">查看流水</el-button>
            <el-button v-if="canAuditReservations && scope.row.id > 0 && scope.row.item_type === 'product'" size="small" text type="primary" @click="openReservations(scope.row)">占货明细</el-button>
            <el-button v-if="canAdjustCost && scope.row.id > 0" size="small" text type="warning" @click="openCostAdjustment(scope.row)">成本调整</el-button>
          </template>
        </el-table-column>
      </el-table>
      </div>
      <AppPagination
        v-model:page="pagination.page"
        v-model:page-size="pagination.pageSize"
        :total="total"
        :page-sizes="pageSizes"
        @change="handleStockPaginationChange"
      />
    </PageSection>

    <PageSection v-if="auth.isRole('inventory')" title="供应商样品待接收" description="库管负责实收、编码、贴标和初筛；初筛合格后流转质检，初筛不合格可填写原因直接结案。样品不计入正常库存。">
      <el-table :data="pendingSamples" stripe>
        <el-table-column prop="sample_no" label="样品单号" width="155" />
        <el-table-column prop="supplier_name" label="供应商" min-width="160" />
        <el-table-column prop="item_name" label="产品/原料" min-width="160" />
        <el-table-column prop="warehouse_name" label="接收仓库" width="130" />
        <el-table-column prop="batch_no" label="批次" width="145" />
        <el-table-column label="数量" width="120"><template #default="scope">{{ formatNumber(scope.row.quantity) }} {{ scope.row.unit }}</template></el-table-column>
        <el-table-column prop="remark" label="送样说明" min-width="180" show-overflow-tooltip />
        <el-table-column prop="requested_by_name" label="登记人" width="110" />
        <el-table-column label="操作" width="120" fixed="right">
          <template #default="scope"><el-button size="small" type="primary" @click="openReceiveSample(scope.row)">确认收样</el-button></template>
        </el-table-column>
      </el-table>
    </PageSection>

    <el-dialog v-model="reservationsVisible" title="产品占货核对" width="960px">
      <template v-if="reservationDetail">
        <p>库存记录占用 {{ reservationDetail.stock_reserved }} · 有效销售单占用 {{ reservationDetail.expected_reserved }} · 差额 {{ reservationDetail.difference }}</p>
        <el-alert type="info" :closable="false" title="批次锁定包含在订单产品占用中。更换批次保留订单占用；释放本单剩余占货会释放产品、包装和批次。" />
        <el-table :data="reservationDetail.orders">
          <el-table-column prop="order_no" label="销售单号" min-width="170" />
          <el-table-column prop="status" label="状态"><template #default="scope">{{ reservationStatus(scope.row.status) }}</template></el-table-column>
          <el-table-column prop="reserved" label="记录占用" />
          <el-table-column prop="effective" label="有效占用" />
          <el-table-column prop="batch_held" label="其中批次锁定" />
          <el-table-column prop="shipped" label="已发货" />
        </el-table>
        <el-input v-model.trim="reservationReason" type="textarea" placeholder="如需核对修正历史遗留占货，请填写核对原因。系统将保留操作记录。" />
      </template>
      <template #footer><el-button @click="reservationsVisible=false">关闭</el-button><el-button :loading="reservationBusy" :disabled="reservationReason.length < 3" @click="reconcileReservations">按有效单据核对占货</el-button></template>
    </el-dialog>
    <el-dialog v-model="batchesVisible" title="库存详情与批次" width="min(1300px, 96vw)">
      <template v-if="batchDetail">
        <p>{{ batchDetail.product }} · 计量单位 {{ batchDetail.unit }}</p>
        <el-input v-model="batchSearch" clearable placeholder="搜索批号、包装、等级、工人或库位" /><el-switch v-model="batchIncludeEmpty" active-text="显示已出完批次" @change="reloadBatches" />
        <el-alert v-if="Number(batchDetail.batch_difference) < 0" type="error" :closable="false" title="历史批次合计超过实有库存，请核对历史出入库和盘点记录。" />
        <p>正式入库总量 {{ batchDetail.quantity }} · 已占用 {{ batchDetail.reserved }} · 历史未分批数量 {{ batchDetail.unbatched_quantity }}</p>
        <el-table :data="filteredBatches">
          <el-table-column prop="batch_no" label="批号" min-width="180" />
          <el-table-column prop="grade" label="质量等级" />
          <el-table-column prop="quantity" label="在库数量" />
          <el-table-column prop="reserved" label="批次锁定" />
          <el-table-column prop="available" label="批次可用" />
          <el-table-column prop="packaging" label="包装" min-width="140" />
          <el-table-column prop="specification" label="规格" min-width="140" />
          <el-table-column prop="production_date" label="生产日期" width="115" />
          <el-table-column label="生产人" min-width="130"><template #default="scope">{{ scope.row.worker || '未记录' }}（{{ scope.row.worker_no || '未记录' }}）</template></el-table-column>
          <el-table-column label="核对入库时间" min-width="165"><template #default="scope">{{ formatDateTime(scope.row.received_at) }}</template></el-table-column>
          <el-table-column prop="location" label="存放位置" min-width="130" />
          <el-table-column label="操作" fixed="right" width="145"><template #default="scope"><el-button text type="primary" @click="openBatchRecord(scope.row)">档案</el-button><el-button v-if="canConfirmProduction" text @click="editBatchLocation(scope.row)">库位</el-button></template></el-table-column>
        </el-table>
        <template v-if="batchDetail.staging?.length">
          <p>待检、待上架及隔离中的生产批次</p>
          <el-table :data="batchDetail.staging">
            <el-table-column prop="batch_no" label="批号" min-width="180" />
            <el-table-column prop="status" label="状态" />
            <el-table-column prop="grade" label="等级" />
            <el-table-column prop="quantity" label="实存数量" />
            <el-table-column prop="location" label="位置" />
            <el-table-column label="操作"><template #default="scope"><el-button text type="primary" @click="openBatchRecord(scope.row)">档案与质检</el-button></template></el-table-column>
          </el-table>
        </template>
      </template>
    </el-dialog>
    <el-dialog v-model="batchRecordVisible" title="批次档案与流转记录" width="min(980px, 94vw)" append-to-body>
      <template v-if="batchRecord">
        <el-alert v-if="batchRecord.assumed" type="warning" :closable="false" :title="batchRecord.source" />
        <el-alert v-if="batchRecord.unit_weight_unknown" type="info" :closable="false" title="原计量单位未注明重量，本批按库存结余登记，未按吨拆分。" />
        <p v-if="batchRecord.run_no">日生产记录 {{ batchRecord.run_no }}</p>
        <p><strong>{{ batchRecord.batch_no }}</strong> · {{ batchRecord.product }} · {{ batchRecord.status }}</p>
        <p>规格 {{ batchRecord.specification || '未记录' }} · 包装 {{ batchRecord.packaging }} · 等级 {{ batchRecord.grade }}</p>
        <p>生产日期 {{ batchRecord.production_date || '未记录' }} · 生产人 {{ batchRecord.worker || '未记录' }} · 编号 {{ batchRecord.worker_no || '未记录' }}</p>
        <p>核对入库 {{ formatDateTime(batchRecord.received_at) }} · 正式入库 {{ formatDateTime(batchRecord.putaway_at) }}</p>
        <p>在库 {{ batchRecord.quantity }} {{ batchRecord.unit }} · 库位 {{ batchRecord.location || '未填写' }} · 最近出库 {{ formatDateTime(batchRecord.last_outbound_at) }}</p>
        <p v-if="batchRecord.receipt_attachment_id"><a :href="'/api/files/'+batchRecord.receipt_attachment_id" target="_blank">查看纸质入库核算单</a></p>
        <p>质检任务 {{ batchRecord.quality_no || '无历史质检记录' }}</p>
        <el-table :data="batchRecord.inspections"><el-table-column prop="grade" label="等级" /><el-table-column prop="result" label="检测结果" /><el-table-column prop="summary" label="检测说明" /><el-table-column label="检测时间"><template #default="scope">{{ formatDateTime(scope.row.inspected_at) }}</template></el-table-column></el-table>
        <p><a v-for="doc in batchRecord.reports" :key="doc.id" :href="'/api/files/'+doc.id" target="_blank" style="margin-right:12px">{{ doc.name }}</a></p>
        <el-table :data="batchRecord.movements"><el-table-column prop="document" label="流水单号" min-width="175" /><el-table-column label="业务类型"><template #default="scope">{{ transactionTypeLabel(scope.row.type) }}</template></el-table-column><el-table-column prop="quantity" label="数量" /><el-table-column label="时间"><template #default="scope">{{ formatDateTime(scope.row.created_at) }}</template></el-table-column></el-table>
      </template>
    </el-dialog>
    <el-dialog v-model="sampleReceiveVisible" title="供应商样品接收与初筛" width="620px">
      <p v-if="activeSample">{{ activeSample.supplier_name }} · {{ activeSample.item_name }} · {{ activeSample.warehouse_name }}</p>
      <el-form :model="sampleReceiveForm" label-width="105px">
        <el-form-item label="实收数量" required><el-input-number v-model="sampleReceiveForm.received_quantity" :min="0.0001" :precision="4" style="width: 100%" /></el-form-item>
        <el-form-item label="实收批次"><el-input v-model="sampleReceiveForm.batch_no" /></el-form-item>
        <el-form-item label="存放位置"><el-input v-model="sampleReceiveForm.storage_location" placeholder="如：样品柜 A1" /></el-form-item>
        <el-form-item label="样品标签码" required><el-input v-model="sampleReceiveForm.label_code" placeholder="用于样品瓶/样品袋编码和贴标" /></el-form-item>
        <el-form-item label="已编码贴标" required>
          <el-switch v-model="sampleReceiveForm.label_applied" active-text="已完成" inactive-text="未完成" />
        </el-form-item>
        <el-form-item label="初筛结论" required>
          <el-select v-model="sampleReceiveForm.preliminary_result" style="width: 100%">
            <el-option label="初筛合格，送质检" value="passed" />
            <el-option label="初筛不合格，直接结案" value="rejected" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="sampleReceiveForm.preliminary_result === 'rejected'" label="不合格原因" required>
          <el-input v-model="sampleReceiveForm.preliminary_reason" type="textarea" :rows="3" placeholder="请说明包装破损、污染、标识不符、数量异常等初筛不合格原因" />
        </el-form-item>
        <el-form-item label="收样备注"><el-input v-model="sampleReceiveForm.receipt_remark" type="textarea" :rows="2" /></el-form-item>
      </el-form>
      <p>{{ sampleReceiveForm.preliminary_result === 'passed' ? '确认后生成目标仓库质检任务。' : '确认后直接判定样品不合格，不再生成质检任务。' }}样品不增加可用库存，也不生成常规入库流水。</p>
      <template #footer><el-button @click="sampleReceiveVisible = false">取消</el-button><el-button type="primary" :loading="sampleReceiveSubmitting" @click="receiveSample">确认接收与初筛</el-button></template>
    </el-dialog>

    <div ref="inventoryInboxAnchor">
    <PageSection title="库存作业请求" description="统一处理生产领退料、待检实收、合格入库、隔离移库、采购、销售发货和退货。待处理事项优先显示，执行时核对实际批号及凭证。">
      <template #actions><el-tag type="warning">待处理 {{ pendingOperationCount }}</el-tag><el-select v-model="operationStatusFilter" style="width:150px"><el-option label="待处理" value="pending" /><el-option label="已完成" value="completed" /><el-option label="全部记录" value="all" /></el-select><el-input v-model="operationSearch" clearable placeholder="搜索作业号 / 来源单号 / 产品 / 批号" style="width:300px" /><el-button @click="load">刷新作业</el-button></template>
      <div class="inventory-table-scroll inventory-operation-table-scroll">
      <el-table class="inventory-operation-table" :data="filteredOperationRequests" stripe :fit="false" scrollbar-always-on>
        <el-table-column label="操作" width="260" fixed="left">
          <template #default="scope">
            <el-button size="small" text type="primary" @click="openOperationRequest(scope.row)">详情</el-button>
            <el-button v-if="canApproveInventoryOperation(scope.row)" size="small" text type="warning" @click="openOperationRequest(scope.row, true)">{{ approvalActionLabel }}</el-button>
            <el-button v-if="canExecuteInventoryOperation(scope.row)" size="small" text type="success" @click="openOperationRequest(scope.row, true)">{{ scope.row.request_category==='factory_material_issue' ? '核定并出库' : scope.row.request_category==='factory_material_return' ? '核定并退库' : '执行' }}</el-button>
            <el-button v-if="canRejectOperation(scope.row)" size="small" text type="danger" @click="openRejectDialog(scope.row)">拒绝</el-button>
          </template>
        </el-table-column>
        <el-table-column prop="request_no" label="作业号" width="160" />
        <el-table-column prop="operation_type" label="类型" width="90">
          <template #default="scope">{{ scope.row.request_category==='factory_isolate' ? '隔离移位' : ['factory_receipt','factory_rework_receipt'].includes(scope.row.request_category) ? '待检实收' : scope.row.operation_type === 'inbound' ? '入库' : '出库' }}</template>
        </el-table-column>
        <el-table-column prop="request_category_label" label="来源类别" width="190" />
        <el-table-column prop="source_no" label="来源单号" width="160"><template #default="scope">{{ scope.row.source_no || '-' }}</template></el-table-column>
        <el-table-column label="货品信息" min-width="260">
          <template #default="scope">
            <template v-if="scope.row.item_lines?.length">
              <div v-for="(item, index) in scope.row.item_lines" :key="index" class="operation-item-line">
                <span class="operation-item-type">{{ item.item_type_label }}：</span>{{ item.item_name }}
              </div>
            </template>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column label="批号" min-width="220"><template #default="scope"><div v-for="(item,index) in scope.row.item_lines || []" :key="index" class="operation-item-line">{{ item.batch_no || (scope.row.status==='completed'?'历史未记录':scope.row.request_category==='factory_receipt'?'实收时自动生成':'核对时确认') }}</div></template></el-table-column>
        <el-table-column label="数量" width="130" align="right">
          <template #default="scope">
            <template v-if="scope.row.item_lines?.length">
              <div v-for="(item, index) in scope.row.item_lines" :key="index" class="operation-item-line">{{ item.quantity_pending ? '待实重核算' : formatNumber(item.quantity)+' '+(item.unit || '') }}</div>
            </template>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column prop="status_label" label="状态" width="160">
          <template #default="scope"><el-tag :type="scope.row.status === 'completed' ? 'success' : 'warning'">{{ operationStatusText(scope.row) }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="remark" label="备注" min-width="240" show-overflow-tooltip><template #default="scope">{{ scope.row.remark || '-' }}</template></el-table-column>
        <el-table-column prop="created_at" label="创建时间" width="180"><template #default="scope">{{ formatDateTime(scope.row.created_at) }}</template></el-table-column>
      </el-table>
      </div>
    </PageSection>

    </div>
    <PageSection class="transaction-section" title="库存出入库记录" description="按仓库权限展示正式库存流水及逐批数量。待检实收和隔离移位记录可在库存作业请求的“已完成”中查看。">
      <template #actions>
        <el-select v-model="transactionFilters.warehouseId" clearable placeholder="仓库" class="w-180">
          <el-option v-for="item in warehouses" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
        <el-select v-model="transactionFilters.direction" clearable placeholder="出入库方向" class="w-140">
          <el-option label="入库" value="inbound" />
          <el-option label="出库" value="outbound" />
        </el-select>
        <el-select v-model="transactionFilters.itemType" clearable placeholder="物料类型" class="w-140">
          <el-option label="产品" value="product" />
          <el-option label="原料" value="material" />
          <el-option label="包装" value="packaging" />
        </el-select>
        <el-date-picker v-model="transactionFilters.dateRange" type="daterange" value-format="YYYY-MM-DD" range-separator="至" start-placeholder="开始日期" end-placeholder="结束日期" class="transaction-date-range" />
        <el-input v-model="transactionFilters.keyword" clearable placeholder="搜索批号 / 流水号 / 货品 / 来源单号" class="w-280" @keyup.enter="searchTransactions" />
        <el-button type="primary" @click="searchTransactions">搜索</el-button>
        <el-button @click="resetTransactionFilters">重置</el-button>
        <el-button @click="exportTransactionLedger">导出</el-button>
      </template>

      <div class="inventory-table-scroll inventory-transaction-table-scroll">
        <el-table class="inventory-transaction-table" :data="transactionLedgerRows" stripe :fit="false">
          <el-table-column prop="transaction_no" label="流水号" width="160" />
          <el-table-column prop="created_at" label="出入库时间" width="180"><template #default="scope">{{ formatDateTime(scope.row.created_at) }}</template></el-table-column>
          <el-table-column prop="direction" label="方向" width="90">
            <template #default="scope"><el-tag :type="scope.row.direction === 'inbound' ? 'success' : 'warning'">{{ scope.row.direction === 'inbound' ? '入库' : '出库' }}</el-tag></template>
          </el-table-column>
          <el-table-column prop="transaction_type_label" label="出入库类型" width="180" />
          <el-table-column prop="warehouse_name" label="仓库" width="160" />
          <el-table-column prop="item_type" label="物料类型" width="100"><template #default="scope">{{ itemTypeLabel(scope.row.item_type) }}</template></el-table-column>
          <el-table-column prop="item_code" label="编码" width="150" />
          <el-table-column prop="item_name" label="名称" min-width="180" />
          <el-table-column prop="batch_no" label="批次号" width="150" />
          <el-table-column prop="quantity" label="变动数量" width="120"><template #default="scope">{{ formatNumber(scope.row.quantity) }}</template></el-table-column>
          <el-table-column prop="related_no" label="关联单号" width="160"><template #default="scope">{{ scope.row.related_no || '-' }}</template></el-table-column>
          <el-table-column prop="reason" label="原因 / 说明" min-width="240" show-overflow-tooltip />
          <el-table-column prop="created_by_name" label="操作人" width="120"><template #default="scope">{{ scope.row.created_by_name || '-' }}</template></el-table-column>
        </el-table>
      </div>
      <AppPagination
        v-model:page="transactionPagination.page"
        v-model:page-size="transactionPagination.pageSize"
        :total="transactionTotal"
        :page-sizes="pageSizes"
        @change="handleTransactionPaginationChange"
      />
    </PageSection>

    <el-drawer v-model="drawerVisible" size="56%" title="库存流水">
      <div v-if="activeStock" class="drawer-head">
        <div>
          <div class="drawer-title">{{ activeStock.item_name }}</div>
          <div class="drawer-subtitle">{{ activeStock.warehouse_name }} · {{ activeStock.item_code }}</div>
        </div>
        <el-tag :type="activeStock.item_type === 'product' ? 'success' : activeStock.item_type === 'material' ? 'warning' : 'info'">{{ itemTypeLabel(activeStock.item_type) }}</el-tag>
      </div>
      <el-table :data="activeStockTransactionRows" stripe>
        <el-table-column prop="transaction_no" label="流水号" width="150" />
        <el-table-column prop="transaction_type" label="事务类型" width="190">
          <template #default="scope">{{ scope.row.transaction_type_label || transactionTypeLabel(scope.row.transaction_type) }}</template>
        </el-table-column>
        <el-table-column prop="batch_no" label="批次号" min-width="150" />
        <el-table-column prop="quantity" label="数量" width="110"><template #default="scope">{{ formatNumber(scope.row.quantity) }}</template></el-table-column>
        <el-table-column prop="unit_cost" label="单价" width="110"><template #default="scope">{{ formatUnitCost(scope.row.unit_cost) }}</template></el-table-column>
        <el-table-column prop="total_cost" label="总额" width="120"><template #default="scope">{{ formatNumber(scope.row.total_cost) }}</template></el-table-column>
        <el-table-column label="成本状态" width="100"><template #default="scope">{{ costStatusLabel(scope.row.cost_status) }}</template></el-table-column>
        <el-table-column prop="related_type" label="关联业务" width="150" />
        <el-table-column prop="created_at" label="时间" min-width="170"><template #default="scope">{{ formatDateTime(scope.row.created_at) }}</template></el-table-column>
      </el-table>
    </el-drawer>

    <el-dialog v-model="costDialogVisible" title="库存成本调整" width="700px">
      <p v-if="costStock" class="cost-note">{{ costStock.warehouse_name }} · {{ costStock.item_name }}（{{ costStock.item_code }}） · 当前数量 {{ formatNumber(costStock.quantity) }}。仅调整当前库存估值，不追改历史出入库流水。</p>
      <el-form :model="costForm" label-width="110px">
        <el-form-item label="当前移动均价"><span>{{ formatUnitCost(costStock?.avg_unit_cost) }} / {{ costStatusLabel(costStock?.cost_status) }}</span></el-form-item>
        <el-form-item label="新单位成本" required><el-input-number v-model="costForm.unit_cost" :min="0" :precision="8" :step="0.0001" style="width: 240px" /></el-form-item>
        <el-form-item label="调整原因" required><el-input v-model="costForm.reason" type="textarea" :rows="3" maxlength="500" show-word-limit placeholder="说明期初估价依据或后续调整原因" /></el-form-item>
      </el-form>
      <el-table :data="costHistory" max-height="200px" stripe>
        <el-table-column prop="created_at" label="时间" width="170"><template #default="scope">{{ formatDateTime(scope.row.created_at) }}</template></el-table-column>
        <el-table-column prop="old_unit_cost" label="原单价" width="95"><template #default="scope">{{ formatUnitCost(scope.row.old_unit_cost) }}</template></el-table-column>
        <el-table-column prop="new_unit_cost" label="新单价" width="95"><template #default="scope">{{ formatUnitCost(scope.row.new_unit_cost) }}</template></el-table-column>
        <el-table-column prop="created_by_name" label="操作人" width="95" />
        <el-table-column prop="reason" label="原因" min-width="180" show-overflow-tooltip />
      </el-table>
      <template #footer><el-button @click="costDialogVisible = false">取消</el-button><el-button type="primary" @click="submitCostAdjustment">保存暂估成本</el-button></template>
    </el-dialog>

    <el-dialog v-model="operationDialogVisible" :title="operationDialogTitle" width="860px">
      <el-form v-if="activeOperation" :model="operationForm" label-width="100px">
        <el-form-item label="作业号"><el-input :model-value="activeOperation.request_no" disabled /></el-form-item>
        <el-form-item label="作业说明"><el-input :model-value="activeOperation.remark || activeOperation.source_no || '-'" disabled /></el-form-item>
        <el-descriptions v-if="sourceDetailEntries.length" :column="2" border class="mb-16">
          <el-descriptions-item v-for="item in sourceDetailEntries" :key="item.key" :label="item.label" :span="item.span || 1">
            {{ item.value }}
          </el-descriptions-item>
        </el-descriptions>
        <el-table v-if="sourceDetailItems.length" :data="sourceDetailItems" border class="mb-16">
          <el-table-column prop="item_name" label="来源明细" min-width="180" />
          <el-table-column prop="display_specification" label="规格" width="130" />
          <el-table-column prop="packaging_name" label="包装" width="140" />
          <el-table-column prop="kg_per_bag" label="kg/袋" width="100">
            <template #default="scope">{{ scope.row.kg_per_bag == null ? '-' : formatNumber(scope.row.kg_per_bag) }}</template>
          </el-table-column>
          <el-table-column prop="bag_count" label="袋数" width="100">
            <template #default="scope">{{ scope.row.bag_count == null ? '-' : formatNumber(scope.row.bag_count) }}</template>
          </el-table-column>
          <el-table-column prop="quantity" label="订单/计划数量" width="130">
            <template #default="scope">{{ formatNumber(sourceItemQuantity(scope.row)) }}</template>
          </el-table-column>
          <el-table-column prop="received_quantity" label="到货数量" width="110">
            <template #default="scope">{{ scope.row.received_quantity == null ? '-' : formatNumber(scope.row.received_quantity) }}</template>
          </el-table-column>
          <el-table-column prop="requested_quantity" label="申请数量" width="110">
            <template #default="scope">{{ scope.row.requested_quantity == null ? '-' : formatNumber(scope.row.requested_quantity) }}</template>
          </el-table-column>
          <el-table-column v-if="!hidePriceInOperation" prop="unit_cost" label="单价" width="100">
            <template #default="scope">{{ scope.row.unit_cost == null ? '-' : formatNumber(scope.row.unit_cost) }}</template>
          </el-table-column>
        </el-table>
        <el-button v-if="canSplitOperation && !operationItemsReadOnly" @click="addOperationBatch">增加一个批次</el-button>
        <el-table :data="operationForm.items" border>
          <el-table-column label="产品ID" width="100"><template #default="scope">{{ scope.row.product_id || '-' }}</template></el-table-column>
          <el-table-column label="原料ID" width="100"><template #default="scope">{{ scope.row.material_id || '-' }}</template></el-table-column>
          <el-table-column label="物料名称" min-width="160"><template #default="scope">{{ operationItemName(scope.row) }}</template></el-table-column>
          <el-table-column label="批次号" min-width="220"><template #default="scope"><el-select v-if="canSplitOperation && !operationItemsReadOnly" v-model="scope.row.batch_no" filterable placeholder="搜索实际移库批号" @change="markBatchSelection"><el-option v-for="b in activeOperation.batch_choices || []" :key="b.batch_no || 'legacy'" :value="b.batch_no || ''" :label="(b.batch_no || '历史未分批')+' · 可用 '+b.quantity" :disabled="Number(b.quantity)<=0" /></el-select><span v-else>{{ scope.row.batch_no || '历史未记录' }}</span></template></el-table-column>
          <el-table-column :label="expectedQuantityLabel" width="120">
            <template #default="scope">{{ formatNumber(scope.row.expected_quantity ?? scope.row.original_quantity ?? scope.row.quantity) }}</template>
          </el-table-column>
          <el-table-column :label="actualQuantityLabel" width="140">
            <template #default="scope">
              <el-input-number v-model="scope.row.quantity" :disabled="operationItemsReadOnly" :min="0.0001" :precision="4" style="width: 100%" />
            </template>
          </el-table-column>
          <el-table-column v-if="!hidePriceInOperation" label="单价" width="140">
            <template #default="scope">
              <el-input-number v-model="scope.row.unit_cost" :disabled="operationItemsReadOnly" :min="0" :precision="4" style="width: 100%" />
            </template>
          </el-table-column>
          <el-table-column v-if="activeOperation.source_type==='stock_transfer' && activeOperation.operation_type==='inbound'" label="存放位置（选填）" min-width="160"><template #default="scope"><el-input v-model="scope.row.location" :disabled="operationReadOnly" /></template></el-table-column>
          <el-table-column v-if="canSplitOperation && !operationItemsReadOnly" label="操作" width="85"><template #default="scope"><el-button text type="danger" :disabled="operationForm.items.length<=1" @click="operationForm.items.splice(scope.$index,1)">移除</el-button></template></el-table-column>
        </el-table>
        <el-form-item class="mt-16" label="处理备注"><el-input v-model="operationForm.handled_remark" :disabled="operationReadOnly" type="textarea" :rows="3" /></el-form-item>
        <el-form-item label="调整原因"><el-input v-model="operationForm.adjust_reason" :disabled="operationReadOnly || operationApprovalMode" type="textarea" :rows="3" /></el-form-item>
        <el-form-item label="差异备注"><el-input v-model="operationForm.quantity_difference_remark" :disabled="operationReadOnly || operationApprovalMode" type="textarea" :rows="3" placeholder="应到/实到或应出/实出不一致时必填" /></el-form-item>
        <el-alert v-if="isProductionInbound" type="warning" :closable="false" show-icon title="库管实收数量将作为最终实际生产量；与报工不一致时必须填写差异备注，并上传纸质入库单或称重单。" />
        <AttachmentUploader v-if="isProductionInbound && activeOperation" business-type="inventory_operation_request" :business-id="activeOperation.id" :readonly="operationReadOnly" :preset-types="['纸质入库单', '入库称重单', '入库照片']" />
      </el-form>
      <template #footer>
        <el-button @click="operationDialogVisible = false">关闭</el-button>
        <DelayedActionButton v-if="!operationReadOnly && canRejectOperation(activeOperation)" type="danger" @click="rejectActiveOperation">{{ activeOperation?.request_category === 'production_material_issue' ? '拒绝领料申请' : '拒绝申请' }}</DelayedActionButton>
        <DelayedActionButton v-if="!operationReadOnly" type="primary" @click="submitOperationRequest">{{ operationSubmitLabel }}</DelayedActionButton>
      </template>
    </el-dialog>

    <el-dialog v-model="rejectDialogVisible" title="拒绝库存作业" width="560px">
      <el-form :model="rejectForm" label-width="100px">
        <el-form-item label="作业号">
          <el-input :model-value="rejectOperation?.request_no || '-'" disabled />
        </el-form-item>
        <el-form-item label="拒绝原因">
          <el-input v-model="rejectForm.reject_reason" type="textarea" :rows="4" placeholder="请说明拒绝原因，系统将同步给发起部门" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="rejectDialogVisible = false">取消</el-button>
        <DelayedActionButton type="danger" @click="submitRejectOperation">确认拒绝</DelayedActionButton>
      </template>
    </el-dialog>

    <el-dialog v-model="manualDialogVisible" :title="manualOperationType === 'inbound' ? '手工入库' : '手工出库'" width="920px">
      <el-form :model="manualForm" label-width="100px">
        <el-row :gutter="16">
          <el-col :span="12">
            <el-form-item label="目标仓库">
              <el-select v-model="manualForm.warehouse_id" filterable style="width: 100%">
                <el-option v-for="item in warehouses" :key="item.id" :label="item.name" :value="item.id" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="关联单号">
              <el-input v-model="manualForm.source_no" placeholder="可选，用于记录来源单据号" />
            </el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="出入库原因" required>
          <el-input v-model="manualForm.remark" type="textarea" :rows="3" placeholder="请说明盘盈、盘亏、破损、临时领用等具体原因" />
        </el-form-item>
        <div class="detail-toolbar">
          <span>明细</span>
          <el-button size="small" @click="addManualItem">新增明细</el-button>
        </div>
        <el-table :data="manualForm.items" border>
          <el-table-column label="类型" width="120">
            <template #default="scope">
              <el-select v-model="scope.row.item_type" style="width: 100%" @change="handleManualItemTypeChange(scope.row)">
                <el-option label="产品" value="product" />
                <el-option label="原料" value="material" />
                <el-option label="包装" value="packaging" />
              </el-select>
            </template>
          </el-table-column>
          <el-table-column label="物料/产品" min-width="220">
            <template #default="scope">
              <el-select v-model="scope.row.item_id" filterable style="width: 100%">
                <el-option
                  v-for="item in manualItemOptions(scope.row.item_type)"
                  :key="item.id"
                  :label="item.name || item.packaging_name"
                  :value="item.id"
                />
              </el-select>
            </template>
          </el-table-column>
          <el-table-column label="批次号" min-width="160">
            <template #default="scope">
              <el-input v-model="scope.row.batch_no" />
            </template>
          </el-table-column>
          <el-table-column label="数量" width="140">
            <template #default="scope">
              <el-input-number v-model="scope.row.quantity" :min="0.01" :precision="2" style="width: 100%" />
            </template>
          </el-table-column>
          <el-table-column label="单价" width="140">
            <template #default="scope">
              <el-input-number v-model="scope.row.unit_cost" :min="0" :precision="4" style="width: 100%" />
            </template>
          </el-table-column>
          <el-table-column label="操作" width="90">
            <template #default="scope">
              <el-button size="small" text type="danger" @click="removeManualItem(scope.$index)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-form>
      <template #footer>
        <el-button @click="manualDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="submitManualOperation">确认{{ manualOperationType === 'inbound' ? '入库' : '出库' }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import 'element-plus/es/components/button/style/css'
import 'element-plus/es/components/card/style/css'
import 'element-plus/es/components/col/style/css'
import 'element-plus/es/components/descriptions/style/css'
import 'element-plus/es/components/date-picker/style/css'
import 'element-plus/es/components/dialog/style/css'
import 'element-plus/es/components/drawer/style/css'
import 'element-plus/es/components/form/style/css'
import 'element-plus/es/components/input/style/css'
import 'element-plus/es/components/input-number/style/css'
import 'element-plus/es/components/message/style/css'
import 'element-plus/es/components/row/style/css'
import 'element-plus/es/components/select/style/css'
import 'element-plus/es/components/switch/style/css'
import 'element-plus/es/components/table/style/css'
import 'element-plus/es/components/tooltip/style/css'
import 'element-plus/es/components/tag/style/css'

import { ElMessage } from 'element-plus/es/components/message/index.mjs'
import ElButton from 'element-plus/es/components/button/index.mjs'
import ElCard from 'element-plus/es/components/card/index.mjs'
import ElCol from 'element-plus/es/components/col/index.mjs'
import ElDescriptions, { ElDescriptionsItem } from 'element-plus/es/components/descriptions/index.mjs'
import ElDatePicker from 'element-plus/es/components/date-picker/index.mjs'
import ElDialog from 'element-plus/es/components/dialog/index.mjs'
import ElDrawer from 'element-plus/es/components/drawer/index.mjs'
import ElForm, { ElFormItem } from 'element-plus/es/components/form/index.mjs'
import ElInput from 'element-plus/es/components/input/index.mjs'
import ElInputNumber from 'element-plus/es/components/input-number/index.mjs'
import ElRow from 'element-plus/es/components/row/index.mjs'
import ElSelect, { ElOption } from 'element-plus/es/components/select/index.mjs'
import ElSwitch from 'element-plus/es/components/switch/index.mjs'
import ElTable, { ElTableColumn } from 'element-plus/es/components/table/index.mjs'
import ElTooltip from 'element-plus/es/components/tooltip/index.mjs'
import ElTag from 'element-plus/es/components/tag/index.mjs'

import { computed, nextTick, onMounted, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import { get, post } from '../../api/client'
import AppPagination from '../../components/AppPagination.vue'
import DelayedActionButton from '../../components/DelayedActionButton.vue'
import PageSection from '../../components/PageSection.vue'
import FactoryBatchWork from '../../components/FactoryBatchWork.vue'
import InventoryQueuesView from './InventoryQueuesView.vue'
import { ElMessageBox } from 'element-plus/es/components/message-box/index.mjs'
import 'element-plus/es/components/message-box/style/css'
import AttachmentUploader from '../../components/AttachmentUploader.vue'
import { useAuthStore } from '../../stores/auth'
import { exportRowsToCsv } from '../../utils/export'
import { formatDateTime, formatNumber, transactionTypeLabel } from '../../utils/format'

const route = useRoute()
const auth = useAuthStore()

const rows = ref([])
const warehouses = ref([])
const products = ref([])
const materials = ref([])
const packagingConfigs = ref([])
const transactions = ref([])
const transactionLedgerRows = ref([])
const transactionTotal = ref(0)
const operationRequests = ref([])
const inventoryInboxAnchor=ref(null)
const operationStatusFilter=ref('pending'),operationSearch=ref('')
function operationStatusText(row){
  if(row.request_category==='factory_material_issue'){
    if(row.status==='pending')return '待库管核定数量'
    if(row.status==='completed')return '已核定并出库'
  }
  if(row.request_category==='factory_material_return'){
    if(row.status==='pending')return '待库管核定退料'
    if(row.status==='completed')return '已核定并退库'
  }
  return row.status_label
}
const operationPending=row=>['pending','processing','pending_manager_approval','pending_supervisor_approval'].includes(row.status)
const pendingOperationCount=computed(()=>operationRequests.value.filter(operationPending).length)
const filteredOperationRequests=computed(()=>operationRequests.value.filter(row=>{
  if(operationStatusFilter.value==='pending' && !operationPending(row))return false
  if(operationStatusFilter.value==='completed' && row.status!=='completed')return false
  const key=operationSearch.value.toLowerCase()
  return !key || [row.request_no,row.source_no,row.request_category_label,...(row.item_lines || []).flatMap(i=>[i.item_name,i.batch_no])].some(v=>String(v || '').toLowerCase().includes(key))
}).sort((a,b)=>Number(operationPending(b))-Number(operationPending(a))))
const factoryOperations = ref(null)
const salesOperations = ref(null)
const pendingSamples = ref([])
const reservationsVisible=ref(false)
const reservationDetail=ref(null)
const reservationReason=ref('')
const reservationBusy=ref(false)
const reservationStockId=ref(null)
const canAuditReservations=computed(()=>auth.isRole('inventory') || auth.user?.role_code==='system_admin')
function reservationStatus(status){return ({draft:'草稿',rejected:'已驳回',cancelled:'已取消',completed:'已完成',shipped:'已发货',pending_shipment:'待发货',pending_approval:'待审批'})[status] || status}
async function openReservations(row){
  reservationStockId.value=row.id
  reservationReason.value=''
  reservationDetail.value=await get('/api/inventory/stocks/'+row.id+'/reservations',{force:true})
  reservationsVisible.value=true
}
async function reconcileReservations(){
  if(reservationBusy.value)return
  reservationBusy.value=true
  try{
    reservationDetail.value=await post('/api/inventory/stocks/'+reservationStockId.value+'/reservations/reconcile',{reason:reservationReason.value})
    reservationReason.value=''
    await load()
    ElMessage.success('占货核对完成')
  }catch(error){ElMessage.error(error.message)}finally{reservationBusy.value=false}
}
const canConfirmProduction = computed(()=>(auth.isRole('inventory') || auth.isRole('system_admin')))
const batchSearch = ref('')
const batchIncludeEmpty = ref(false)
const batchRecordVisible=ref(false), batchRecord=ref(null)
const filteredBatches = computed(()=>(batchDetail.value?.batches || []).filter(b=>!batchSearch.value || [b.batch_no,b.packaging,b.grade,b.worker,b.worker_no,b.location].some(v=>String(v || '').toLowerCase().includes(batchSearch.value.toLowerCase()))))
async function openBatchRecord(row) {
  try {
    batchRecord.value=await get('/api/inventory/stocks/'+batchDetail.value.stock_id+'/batch-record?batch_no='+encodeURIComponent(row.batch_no),{force:true})
    batchRecordVisible.value=true
  } catch(e) { ElMessage.error(e.message) }
}
async function editBatchLocation(row) {
  try {
    const {value}=await ElMessageBox.prompt('填写当前实际存放位置（选填），系统会记录此次修改。','修改批次库位',{inputValue:row.location || ''})
    await post('/api/inventory/stocks/'+batchDetail.value.stock_id+'/batches/'+row.id+'/location',{location:value || ''})
    await openBatches({id:batchDetail.value.stock_id})
    ElMessage.success('库位已更新')
  } catch(e) { if(e?.message) ElMessage.error(e.message) }
}
const batchesVisible = ref(false)
const batchDetail = ref(null)
async function reloadBatches() {
  if(!batchDetail.value?.stock_id) return
  batchDetail.value=await get('/api/inventory/stocks/'+batchDetail.value.stock_id+'/batches?include_empty='+batchIncludeEmpty.value,{force:true})
}
async function openBatches(row) {
  try {
    batchSearch.value=''
    batchDetail.value = await get('/api/inventory/stocks/'+row.id+'/batches?include_empty='+batchIncludeEmpty.value, {force:true})
    batchesVisible.value = true
  } catch(e) { ElMessage.error(e.message) }
}
const sampleReceiveVisible = ref(false)
const sampleReceiveSubmitting = ref(false)
const activeSample = ref(null)
const sampleReceiveForm = reactive({
  received_quantity: 1,
  batch_no: '',
  storage_location: '',
  label_code: '',
  label_applied: false,
  preliminary_result: 'passed',
  preliminary_reason: '',
  receipt_remark: ''
})
const drawerVisible = ref(false)
const operationDialogVisible = ref(false)
const manualDialogVisible = ref(false)
const rejectDialogVisible = ref(false)
const costDialogVisible = ref(false)
const costStock = ref(null)
const costHistory = ref([])
const costForm = reactive({ unit_cost: 0, reason: '' })
const manualOperationType = ref('inbound')
const activeStock = ref(null)
const activeOperation = ref(null)
const rejectOperation = ref(null)
const operationReadOnly = ref(true)
const filters = reactive({ warehouseId: null, itemType: '', keyword: '', alertOnly: false })
const transactionFilters = reactive({ warehouseId: null, direction: '', itemType: '', dateRange: [], keyword: '' })
const operationForm = reactive({ items: [], handled_remark: '', adjust_reason: '', quantity_difference_remark: '' })
const isProductionInbound = computed(() => ['production_finished_inbound', 'production_quality_inbound'].includes(activeOperation.value?.request_category))
const manualForm = reactive({ warehouse_id: null, source_no: '', remark: '', items: [] })
const rejectForm = reactive({ reject_reason: '' })
const canManualOperate = computed(() => auth.isRole('inventory') || auth.isRole('system_admin'))
const canAdjustCost = computed(() => ['finance', 'finance_super', 'system_admin'].includes(auth.user?.role_code))
const costStatusLabel = (status) => status === 'actual' ? '实际成本' : status === 'estimated' ? '暂估成本' : '待定价'
const formatUnitCost = (value) => value == null ? '-' : Number(value).toLocaleString('zh-CN', { minimumFractionDigits: 3, maximumFractionDigits: 8 })
const canApproveInventoryOperation = (row) => Boolean(
  row && ['manager', 'system_admin'].includes(auth.user?.role_code) && row.status === 'pending_manager_approval'
)
const canExecuteInventoryOperation = (row) => Boolean(
  row && canManualOperate.value && ['pending', 'processing'].includes(row.status)
)
const approvalActionLabel = '\u5ba1\u6279'

const pagination = reactive({ page: 1, pageSize: 20 })
const transactionPagination = reactive({ page: 1, pageSize: 20 })
const total = ref(0)
const pageSizes = [10, 20, 50, 100]
const filteredRows = computed(() => rows.value)
const pagedRows = rows

const summary = computed(() => ({
  inventoryAmount: filteredRows.value.reduce((sum, item) => sum + Number(item.inventory_amount || 0), 0),
  belowSafety: filteredRows.value.filter((item) => item.below_safety_stock).length,
  availableQuantity: filteredRows.value.reduce((sum, item) => sum + Number(item.available_quantity || 0), 0)
}))

const activeStockTransactionRows = computed(() => {
  if (!activeStock.value) return []
  return transactions.value.filter((item) => item.warehouse_id === activeStock.value.warehouse_id && item.item_type === activeStock.value.item_type && item.item_id === activeStock.value.item_id)
})

const sourceDetailEntries = computed(() => {
  const detail = activeOperation.value?.source_detail || {}
  const entries = []
  const labels = {
    receipt_no: '到货单号',
    purchase_order_no: '采购单号',
    supplier_name: '供应商',
    received_by_name: '到货登记人',
    recorded_at: '到货登记时间',
    preliminary_acceptance_note: '初步验收',
    receipt_remark: '到货备注',
    task_no: '生产任务',
    product_name: '生产产品',
    completed_at: '完工时间',
    completion_recorded_by_name: '完工记录人',
    material_name: '领用原料',
    material_code: '原料编码',
    requested_quantity: '申请数量',
    approved_quantity: '批准数量',
    issued_quantity: '已出库数量',
    planned_quantity: '计划数量',
    warehouse_name: '仓库',
    status_label: '来源状态',
    task_status_label: '任务状态',
    remark: '来源备注'
  }
  Object.entries(labels).forEach(([key, label]) => {
    const value = detail[key]
    if (value !== null && value !== undefined && value !== '') {
      entries.push({ key, label, value: typeof value === 'number' ? formatNumber(value) : value, span: key === 'remark' ? 2 : 1 })
    }
  })
  return entries
})

const sourceDetailItems = computed(() => activeOperation.value?.source_detail?.items || [])
const hidePriceInOperation = computed(() => activeOperation.value?.request_category !== 'manual_inbound')
const expectedQuantityLabel = computed(() => activeOperation.value?.operation_type === 'inbound' ? '应到' : '应出')
const actualQuantityLabel = computed(() => activeOperation.value?.operation_type === 'inbound' ? '实到' : '实出')
const operationApprovalMode = computed(() => activeOperation.value?.status === 'pending_manager_approval' && canApproveInventoryOperation(activeOperation.value))
const canSplitOperation=computed(()=>activeOperation.value?.source_type==='stock_transfer' && activeOperation.value.operation_type==='outbound')
const operationItemsReadOnly = computed(() => operationReadOnly.value || operationApprovalMode.value || (activeOperation.value?.source_type==='stock_transfer' && activeOperation.value.operation_type==='inbound'))
function markBatchSelection(){if(!operationForm.adjust_reason)operationForm.adjust_reason='按实际批号核对移库'}
function addOperationBatch(){const first=operationForm.items[0];if(first){operationForm.items.push({...first,batch_no:'',quantity:0,expected_quantity:0});markBatchSelection()}}
const operationDialogTitle = computed(() => {
  if (operationReadOnly.value) return '库存作业详情'
  return operationApprovalMode.value ? '\u5ba1\u6279\u5e93\u5b58\u5165\u5e93' : '\u6267\u884c\u5e93\u5b58\u4f5c\u4e1a'
})
const operationSubmitLabel = computed(() => {
  if (operationApprovalMode.value) return '\u5ba1\u6279\u901a\u8fc7'
  if (activeOperation.value?.request_category === 'production_material_issue') return '同意领料并出库'
  if (activeOperation.value?.operation_type === 'inbound') return '确认入库'
  if (activeOperation.value?.operation_type === 'outbound') return '确认出库'
  return '确认完成'
})

function sourceItemQuantity(row) {
  return row.quantity ?? row.order_quantity ?? row.planned_quantity ?? row.requested_quantity ?? 0
}

async function load({ skipRouteFocus = false } = {}) {
  const stockParams = new URLSearchParams({ page: String(pagination.page), page_size: String(pagination.pageSize) })
  if (filters.warehouseId) stockParams.set('warehouse_id', String(filters.warehouseId))
  if (filters.itemType) stockParams.set('item_type', filters.itemType)
  if (filters.keyword) stockParams.set('keyword', filters.keyword)
  if (filters.alertOnly) stockParams.set('alert_only', 'true')
  const [stocks, warehouseRows] = await Promise.all([
    get(`/api/inventory/stocks?${stockParams.toString()}`),
    get('/api/master-data/warehouses')
  ])
  rows.value = stocks.items || stocks
  total.value = Number(stocks.pagination?.total || rows.value.length)
  warehouses.value = warehouseRows
  const [operationRows] = await Promise.all([
    get('/api/inventory/operation-requests'),
    loadTransactionLedger()
  ])
  operationRequests.value = operationRows
  if (auth.isRole('inventory')) {
    const sampleRows = await get('/api/supplier-samples?status=pending_receipt', { force: true })
    pendingSamples.value = (sampleRows || []).filter((row) => row.status === 'pending_receipt')
  }
  if (route.query.focusType === 'low_stock_alert') {
    filters.alertOnly = true
  }
  if (!skipRouteFocus) {
    await applyRouteFocus()
  }
}

function openReceiveSample(row) {
  activeSample.value = row
  Object.assign(sampleReceiveForm, {
    received_quantity: Number(row.quantity),
    batch_no: row.batch_no || '',
    storage_location: '',
    label_code: row.sample_no || '',
    label_applied: false,
    preliminary_result: 'passed',
    preliminary_reason: '',
    receipt_remark: ''
  })
  sampleReceiveVisible.value = true
}

async function receiveSample() {
  if (!activeSample.value || Number(sampleReceiveForm.received_quantity) <= 0) {
    ElMessage.warning('请填写正确的实收数量')
    return
  }
  if (!sampleReceiveForm.label_code?.trim() || !sampleReceiveForm.label_applied) {
    ElMessage.warning('请填写样品标签码，并确认已完成编码贴标')
    return
  }
  if (sampleReceiveForm.preliminary_result === 'rejected' && !sampleReceiveForm.preliminary_reason?.trim()) {
    ElMessage.warning('初筛不合格时必须填写不合格原因')
    return
  }
  if (sampleReceiveSubmitting.value) return
  sampleReceiveSubmitting.value = true
  try {
    const result = await post(`/api/supplier-samples/${activeSample.value.id}/receive`, sampleReceiveForm)
    ElMessage.success(result?.status === 'preliminary_rejected' ? '样品已接收并判定初筛不合格' : '样品已接收，质检任务已发送给质检人员')
  } catch (error) {
    ElMessage.error(error?.message || '确认收样失败，请稍后重试')
    return
  } finally {
    sampleReceiveSubmitting.value = false
  }
  sampleReceiveVisible.value = false
  activeSample.value = null
  try {
    // 当前 URL 仍可能带有 supplier_sample 定位参数，刷新列表时不要再次打开已处理样品。
    await load({ skipRouteFocus: true })
  } catch (error) {
    ElMessage.warning(`收样已成功，但列表刷新失败：${error?.message || '请手动刷新页面'}`)
  }
}

function resetManualForm() {
  manualForm.warehouse_id = null
  manualForm.source_no = ''
  manualForm.remark = ''
  manualForm.items = [{ item_type: 'product', item_id: null, batch_no: '', quantity: 1, unit_cost: 0 }]
}

function openManualDialog(operationType) {
  manualOperationType.value = operationType
  resetManualForm()
  manualDialogVisible.value = true
}

function addManualItem() {
  manualForm.items.push({ item_type: 'product', item_id: null, batch_no: '', quantity: 1, unit_cost: 0 })
}

function handleManualItemTypeChange(row) {
  row.item_id = null
}

function itemTypeLabel(itemType) {
  return itemType === 'product' ? '产品' : itemType === 'material' ? '原料' : '包装'
}

function manualItemOptions(itemType) {
  return itemType === 'product' ? products.value : itemType === 'material' ? materials.value : packagingConfigs.value
}

function removeManualItem(index) {
  manualForm.items.splice(index, 1)
}

function stockRowClassName({ row }) {
  if (route.query.focusType !== 'low_stock_alert') return ''
  const focusId = Number(route.query.focusId || 0)
  return focusId && row.id === focusId ? 'row-focus' : ''
}

async function applyRouteFocus() {
  const focusId = Number(route.query.focusId || 0)
  const focusType = String(route.query.focusType || '')
  if (!focusId) return
  if (focusType === 'supplier_sample') {
    const target = pendingSamples.value.find((item) => item.id === focusId)
    if (!target) {
      ElMessage.info('该样品已确认收样，或当前账号没有目标仓库的收样权限')
      return
    }
    await nextTick()
    openReceiveSample(target)
    return
  }
  if (focusType !== 'inventory_operation_request') return
  const target = operationRequests.value.find((item) => item.id === focusId)
  await nextTick()
  await openOperationRequest(target || { id: focusId }, route.query.mode === 'execute')
}

async function openTransactions(row) {
  activeStock.value = row
  const params = new URLSearchParams({ page: '1', page_size: '100' })
  params.set('warehouse_id', String(row.warehouse_id))
  params.set(row.item_type === 'product' ? 'product_id' : row.item_type === 'material' ? 'material_id' : 'packaging_config_id', String(row.item_id))
  const data = await get(`/api/inventory/transactions?${params.toString()}`)
  transactions.value = data.items || data
  drawerVisible.value = true
}

async function openCostAdjustment(row) {
  costStock.value = row
  costForm.unit_cost = Number(row.avg_unit_cost || 0)
  costForm.reason = ''
  costHistory.value = await get(`/api/inventory/stocks/${row.id}/cost-adjustments`)
  costDialogVisible.value = true
}

async function submitCostAdjustment() {
  if (!costStock.value || costForm.reason.trim().length < 3) {
    ElMessage.warning('请填写至少三个字的调整原因')
    return
  }
  try {
    await post(`/api/inventory/stocks/${costStock.value.id}/cost-adjustments`, {
      unit_cost: costForm.unit_cost, reason: costForm.reason.trim()
    })
    ElMessage.success('库存暂估成本已调整，并已记录操作日志')
    costDialogVisible.value = false
    await load({ skipRouteFocus: true })
  } catch (error) {
    ElMessage.error(error.message || '成本调整失败')
  }
}

async function loadTransactionLedger() {
  const params = new URLSearchParams({
    page: String(transactionPagination.page),
    page_size: String(transactionPagination.pageSize)
  })
  if (transactionFilters.warehouseId) params.set('warehouse_id', String(transactionFilters.warehouseId))
  if (transactionFilters.direction) params.set('direction', transactionFilters.direction)
  if (transactionFilters.itemType) params.set('item_type', transactionFilters.itemType)
  if (transactionFilters.keyword.trim()) params.set('keyword', transactionFilters.keyword.trim())
  if (transactionFilters.dateRange?.[0]) params.set('start_date', transactionFilters.dateRange[0])
  if (transactionFilters.dateRange?.[1]) params.set('end_date', transactionFilters.dateRange[1])
  const data = await get(`/api/inventory/transactions?${params.toString()}`, { force: true })
  transactionLedgerRows.value = data.items || data
  transactionTotal.value = Number(data.pagination?.total || transactionLedgerRows.value.length)
}

async function searchTransactions() {
  transactionPagination.page = 1
  await loadTransactionLedger()
}

async function resetTransactionFilters() {
  Object.assign(transactionFilters, { warehouseId: null, direction: '', itemType: '', dateRange: [], keyword: '' })
  transactionPagination.page = 1
  await loadTransactionLedger()
}

async function handleTransactionPaginationChange({ page, pageSize }) {
  transactionPagination.page = page
  transactionPagination.pageSize = pageSize
  await loadTransactionLedger()
}

function exportTransactionLedger() {
  exportRowsToCsv('inventory_transactions', transactionLedgerRows.value)
}

async function handleStockPaginationChange({ page, pageSize }) {
  pagination.page = page
  pagination.pageSize = pageSize
  await load({ skipRouteFocus: true })
}

function buildOperationForm(row) {
  operationForm.items = ((row.status==='completed' && row.handled_items?.length) ? row.handled_items : row.original_items || []).map((item) => ({
    product_id: item.product_id || null,
    sales_order_item_id: item.sales_order_item_id || null,
    material_id: item.material_id || null,
    packaging_config_id: item.packaging_config_id || null,
    batch_no: item.batch_no || '',
    location: item.location || '',
    expected_quantity: Number(item.quantity || 0),
    original_quantity: Number(item.quantity || 0),
    quantity: Number(item.quantity || 0),
    unit_cost: Number(item.unit_cost || 0)
  }))
  operationForm.handled_remark = row.handled_remark || ''
  operationForm.adjust_reason = row.adjust_reason || ''
  operationForm.quantity_difference_remark = row.quantity_difference_remark || ''
}

function operationItemName(row) {
  if (row.product_id) {
    return products.value.find((item) => item.id === row.product_id)?.name || `产品#${row.product_id}`
  }
  if (row.material_id) {
    return materials.value.find((item) => item.id === row.material_id)?.name || `原料#${row.material_id}`
  }
  if (row.packaging_config_id) {
    return packagingConfigs.value.find((item) => item.id === row.packaging_config_id)?.packaging_name || `包装#${row.packaging_config_id}`
  }
  return '-'
}

function canRejectOperation(row) {
  if (!row) return false
  if(row.source_type==='sales_dispatch' || (row.factory_task_id && row.source_type!=='factory_ticket'))return false
  if (row.status === 'pending_manager_approval') return canApproveInventoryOperation(row)
  return canExecuteInventoryOperation(row)
}

async function openOperationRequest(row, editable = false) {
  if(row.source_type==='sales_dispatch' && editable && canExecuteInventoryOperation(row)){
    await salesOperations.value.openUnifiedShipment(row)
    return
  }
  if(row.factory_task_id && canConfirmProduction.value && factoryOperations.value){
    try{await factoryOperations.value.openOperation(row,editable && canExecuteInventoryOperation(row))}catch(e){ElMessage.error(e.message)}
    return
  }
  const detail = await get(`/api/inventory/operation-requests/${row.id}`)
  activeOperation.value = detail
  const canEdit = editable && (
    canApproveInventoryOperation(detail) || canExecuteInventoryOperation(detail)
  )
  operationReadOnly.value = !canEdit || detail.status === 'completed'
  buildOperationForm(detail)
  operationDialogVisible.value = true
}

async function submitOperationRequest() {
  if (!activeOperation.value) return
  try {
    if (operationApprovalMode.value) {
      await post(`/api/inventory/operation-requests/${activeOperation.value.id}/approve`, {
        decision: 'approved',
        note: operationForm.handled_remark
      })
      ElMessage.success('\u5e93\u5b58\u5165\u5e93\u7533\u8bf7\u5df2\u5ba1\u6279\u901a\u8fc7')
    } else {
      await post(`/api/inventory/operation-requests/${activeOperation.value.id}/complete`, {
        items: operationForm.items,
        handled_remark: operationForm.handled_remark,
        adjust_reason: operationForm.adjust_reason,
        quantity_difference_remark: operationForm.quantity_difference_remark
      })
      ElMessage.success('库存作业已完成')
    }
    operationDialogVisible.value = false
    await load({ skipRouteFocus: true })
  } catch (error) {
    ElMessage.error(error.message || '库存作业执行失败')
  }
}

async function rejectActiveOperation() {
  if (!activeOperation.value) return
  openRejectDialog(activeOperation.value)
  operationDialogVisible.value = false
}

function openRejectDialog(row) {
  rejectOperation.value = row
  rejectForm.reject_reason = ''
  rejectDialogVisible.value = true
}

async function submitRejectOperation() {
  if (!rejectOperation.value || rejectForm.reject_reason.trim().length < 2) {
    ElMessage.warning('请填写有效的拒绝原因')
    return
  }
  try {
    if (rejectOperation.value.status === 'pending_manager_approval') {
      await post(`/api/inventory/operation-requests/${rejectOperation.value.id}/approve`, {
        decision: 'rejected',
        note: rejectForm.reject_reason.trim()
      })
    } else {
      await post(`/api/inventory/operation-requests/${rejectOperation.value.id}/reject`, {
        reject_reason: rejectForm.reject_reason.trim()
      })
    }
    ElMessage.success('库存作业已拒绝并同步发起部门')
    rejectDialogVisible.value = false
    await load({ skipRouteFocus: true })
  } catch (error) {
    ElMessage.error(error.message || '库存作业拒绝失败')
  }
}

async function submitManualOperation() {
  const items = manualForm.items
    .filter((item) => item.item_id && Number(item.quantity || 0) > 0)
    .map((item) => ({
      product_id: item.item_type === 'product' ? item.item_id : null,
      material_id: item.item_type === 'material' ? item.item_id : null,
      packaging_config_id: item.item_type === 'packaging' ? item.item_id : null,
      batch_no: item.batch_no || null,
      quantity: item.quantity,
      unit_cost: item.unit_cost || 0
    }))

  if (!manualForm.warehouse_id) {
    ElMessage.warning('请选择目标仓库')
    return
  }
  if (!items.length) {
    ElMessage.warning('请至少填写一条有效明细')
    return
  }
  if (manualForm.remark.trim().length < 2) {
    ElMessage.warning('请填写具体的出入库原因')
    return
  }

  try {
    await post('/api/inventory/manual-operations', {
      warehouse_id: manualForm.warehouse_id,
      operation_type: manualOperationType.value,
      source_no: manualForm.source_no,
      remark: manualForm.remark,
      items
    })
    ElMessage.success(manualOperationType.value === 'inbound' ? '手工入库已完成' : '手工出库已完成')
    manualDialogVisible.value = false
    resetManualForm()
    await load({ skipRouteFocus: true })
  } catch (error) {
    ElMessage.error(error.message || (manualOperationType.value === 'inbound' ? '手工入库失败' : '手工出库失败'))
  }
}

function exportTable() {
  exportRowsToCsv('inventory_stocks', filteredRows.value)
}

onMounted(async () => {
  const [productRows, materialRows, packagingRows] = await Promise.all([
    get('/api/master-data/products'),
    get('/api/master-data/materials'),
    get('/api/master-data/packaging-configs?entity_type=global&active_only=true')
  ])
  products.value = productRows
  materials.value = materialRows
  packagingConfigs.value = packagingRows
  await load()
})

watch(
  () => [route.query.focusId, route.query.focusType, route.query.mode],
  async () => {
    await applyRouteFocus()
  }
)
let inboxRefreshTimer
onMounted(()=>{inboxRefreshTimer=window.setInterval(async()=>{
  if(document.hidden)return
  try{operationRequests.value=await get('/api/inventory/operation-requests',{force:true})}catch{}
},30000)})
onBeforeUnmount(()=>{if(inboxRefreshTimer)window.clearInterval(inboxRefreshTimer)})
</script>

<style scoped>
.inventory-inbox-notice{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:14px 18px;background:#edf6ff;border:1px solid #b7d8fb;border-radius:8px;color:#174f7a;font-weight:600;flex-wrap:wrap}
.page-stack { display: flex; flex-direction: column; gap: 16px; }
.summary-row { margin-bottom: 0; }
.summary-label { color: #909399; margin-bottom: 8px; }
.summary-value { font-size: 28px; font-weight: 700; color: #0f5c90; }
.text-danger { color: #f56c6c; }
.w-140 { width: 140px; }
.w-180 { width: 180px; }
.w-240 { width: 240px; }
.w-280 { width: 280px; }
.transaction-date-range { width: 260px; }
.inventory-table-scroll {
  width: 100%;
  min-width: 0;
  overflow-x: auto;
  overflow-y: hidden;
  overscroll-behavior-x: contain;
  -webkit-overflow-scrolling: touch;
  scrollbar-width: thin;
  scrollbar-color: #9db5c7 transparent;
}
.inventory-status-table-scroll { overflow-x: hidden; }
.inventory-status-table { width: 100%; min-width: 0; }
.inventory-operation-table-scroll { overflow-x: hidden; }
.inventory-operation-table { width: 100%; min-width: 100%; }
.inventory-transaction-table { min-width: 2050px; }
.operation-item-line { min-height: 24px; line-height: 24px; white-space: normal; word-break: break-word; }
.operation-item-type { color: #606266; font-weight: 600; }
.transaction-section :deep(.section-header) { flex-wrap: wrap; align-items: flex-start; }
.transaction-section :deep(.section-main) { flex: 1 0 100%; min-width: 240px; }
.transaction-section :deep(.section-actions) { width: 100%; min-width: 0; flex-wrap: wrap; justify-content: flex-start; white-space: normal; }
.transaction-section :deep(.section-title),
.transaction-section :deep(.section-description) { word-break: normal; white-space: normal; }
.drawer-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 16px; }
.drawer-title { font-size: 18px; font-weight: 700; color: #303133; }
.drawer-subtitle { font-size: 13px; color: #909399; margin-top: 4px; }
.detail-toolbar { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
.mb-16 { margin-bottom: 16px; }
:deep(.row-focus td) { background: #fff3d8 !important; }

@media (max-width: 768px) {
  .inventory-table-scroll {
    padding-bottom: 8px;
  }

  .inventory-transaction-table {
    width: max-content !important;
    max-width: none !important;
  }

  .inventory-status-table {
    width: 100% !important;
    min-width: 0 !important;
    max-width: 100% !important;
  }

  .inventory-operation-table {
    width: 100% !important;
    min-width: 100% !important;
  }

  .inventory-transaction-table {
    min-width: 2050px !important;
  }
}
</style>
