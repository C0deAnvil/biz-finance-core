"""Move an unfinished legacy work order into warehouse receipt processing."""
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import or_, select

from models import (BOM, FactoryMaterialTicket, InventoryOperationRequest, InventoryTransaction,
                    ProductionMaterialUsage, ProductionSupplyAllocation, ProductionTask, QualityDisposition,
                    QualityInboundApplication, QualityTask, User, Warehouse, PackagingConfig, FulfillmentDemand)
from services.core import complete_todos, write_operation_log
from services.production_supply import refresh_demand


def adopt(db, task_id, payload, user):
    task = db.scalar(select(ProductionTask).where(ProductionTask.id == task_id).with_for_update())
    if task is None:
        raise HTTPException(404, "生产任务不存在")
    if (task.ext_json or {}).get("factory_flow"):
        return task
    if task.status in {"completed", "cancelled", "scrapped", "partially_scrapped", "reworked"}:
        raise HTTPException(409, "已结束的旧任务保留归档")
    if task.source_type not in {"manual", "sales_order", "routine_plan", "fulfillment_demand", "rework"}:
        raise HTTPException(409, "该任务属于其他业务流程")
    if payload.product_id != task.product_id:
        raise HTTPException(409, "衔接时不能更换产品")
    worker = db.get(User, payload.worker_id)
    if not worker or not worker.is_active or worker.role.code != "production":
        raise HTTPException(409, "请选择在岗生产工人")
    if not (payload.workshop or "").strip():
        raise HTTPException(409, "请填写生产车间")
    warehouse = db.get(Warehouse, payload.warehouse_id)
    if not warehouse or warehouse.warehouse_type not in {"raw", "finished"}:
        raise HTTPException(409, "请选择实际核算入库仓库")
    usages = list(task.usages)
    usage_ids = [usage.id for usage in usages]
    requests = list(db.scalars(select(InventoryOperationRequest).where(or_(
        InventoryOperationRequest.source_type.in_(["production_task", "quality_inbound"]) & (InventoryOperationRequest.source_id == task.id),
        (InventoryOperationRequest.source_type == "production_material_usage") & InventoryOperationRequest.source_id.in_(usage_ids),
    )).with_for_update()))
    inbound = [request for request in requests if request.operation_type == "inbound"]
    if task.accepted_quantity or any(request.status == "completed" for request in inbound):
        raise HTTPException(409, "该旧任务已有实收入库，请先由库管核对历史库存，避免重复入账")
    quality = list(db.scalars(select(QualityTask).where(QualityTask.production_task_id == task.id).with_for_update()))
    quality_ids = [q.id for q in quality]
    if db.scalar(select(QualityDisposition.id).where(QualityDisposition.quality_task_id.in_(quality_ids)).limit(1)):
        raise HTTPException(409, "该任务已有返工或报废处置，请先核对历史处置记录")
    applications = list(db.scalars(select(QualityInboundApplication).where(
        QualityInboundApplication.quality_task_id.in_(quality_ids)).with_for_update()))
    bom = db.scalar(select(BOM).where(BOM.product_id == task.product_id, BOM.is_active.is_(True)))
    if not bom or not bom.items:
        raise HTTPException(409, "请先维护有效产品配方")
    original = {"status": task.status, "planned": str(task.planned_quantity),
                "reported": str(task.reported_quantity), "produced": str(task.produced_quantity),
                "reported_scrap": str(task.scrap_quantity), "notes": task.notes, "quality_ids": quality_ids,
                "warehouse_id": task.warehouse_id}
    package_id = payload.packaging_config_id or bom.packaging_config_id
    packaging = db.get(PackagingConfig, package_id) if package_id else None
    if package_id and (not packaging or not packaging.is_active):
        raise HTTPException(409, "请选择有效包装")
    task.planned_quantity = payload.planned_quantity
    task.reported_quantity = max(task.reported_quantity, task.produced_quantity)
    task.produced_quantity = 0
    task.scrap_quantity = 0
    task.warehouse_id = warehouse.id
    limits = {}
    ticket_cost_status = {}
    usage_map = {usage.material_id: usage for usage in usages}
    for item in bom.items:
        limits[str(item.material_id)] = [
            str((item.min_quantity if item.min_quantity is not None else item.standard_quantity)*task.planned_quantity),
            str((item.max_quantity if item.max_quantity is not None else item.standard_quantity)*task.planned_quantity),
        ]
        if item.material_id not in usage_map:
            usage = ProductionMaterialUsage(production_task_id=task.id, material_id=item.material_id,
                                            planned_quantity=item.standard_quantity*task.planned_quantity)
            db.add(usage)
            usages.append(usage)
    for usage in usages:
        issued = max(Decimal(usage.actual_quantity or 0), Decimal(usage.issued_quantity or 0))
        limits.setdefault(str(usage.material_id), ["0", str(max(issued, Decimal(usage.planned_quantity or 0)))])
        issued_requests = [request.id for request in requests if request.operation_type == "outbound"]
        transactions = list(db.scalars(select(InventoryTransaction).where(
            InventoryTransaction.related_type == "inventory_operation_request",
            InventoryTransaction.related_id.in_(issued_requests),
            InventoryTransaction.material_id == usage.material_id,
            InventoryTransaction.quantity < 0,
        )))
        accounted = sum((-row.quantity for row in transactions), Decimal(0))
        if transactions and accounted != issued:
            raise HTTPException(409, "历史领料台账与实际出库流水不一致，请库管先核对")
        sources = [(row.batch_no or "历史未记录批号", -row.quantity, row.unit_cost, row.cost_status) for row in transactions]
        if not transactions and issued:
            sources = [("历史未记录批号", issued, Decimal(0), "unpriced")]
        for batch, quantity, cost, cost_status in sources:
            ticket = FactoryMaterialTicket(task_id=task.id, material_id=usage.material_id, kind="issue",
                status="posted", requested=quantity, actual=quantity, consumed=0, unit_cost=cost,
                batch_no=batch, applicant_id=task.created_by_id,
                note="旧任务已实发原料衔接，保留原出库流水，待库管核算实际耗用")
            db.add(ticket)
            db.flush()
            ticket_cost_status[str(ticket.id)] = cost_status or "unpriced"
        usage.actual_quantity = issued
        usage.requested_quantity = 0
        usage.special_request_status = usage.inventory_approval_status = usage.manager_approval_status = "not_required"
    for request in requests:
        if request.status not in {"completed", "cancelled", "rejected"}:
            request.status = "cancelled"
            complete_todos(db, business_type="inventory_operation_request", business_id=request.id)
    for application in applications:
        application.status = "cancelled"
    for q in quality:
        if q.status != "completed":
            q.status = "cancelled"
        complete_todos(db, business_type="quality_task", business_id=q.id)
    task.ext_json = {**(task.ext_json or {}), "factory_flow": True, "worker_id": worker.id,
                    "worker": worker.full_name, "workshop": payload.workshop.strip(),
                    "specification": task.product.specification, "unit": task.product.unit,
                    "packaging_id": package_id, "packaging": packaging.packaging_name if packaging else "无包装",
                    "bom_version": bom.version_no, "limits": limits, "legacy_adoption": original,
                    "legacy_ticket_cost_status": ticket_cost_status}
    task.notes = payload.notes
    task.status = "factory_open"
    db.flush()
    if task.fulfillment_demand_id and not db.scalar(select(ProductionSupplyAllocation.id).where(
        ProductionSupplyAllocation.task_id == task.id)):
        demand = db.get(FulfillmentDemand, task.fulfillment_demand_id)
        if demand and demand.status != "cancelled":
            quantity = min(task.planned_quantity, demand.required_quantity or task.planned_quantity)
            db.add(ProductionSupplyAllocation(task_id=task.id, demand_id=demand.id, quantity=quantity, received_quantity=0))
            db.flush()
            refresh_demand(db, demand)
    write_operation_log(db, user_id=user.id, module="production", action="adopt_legacy_production",
                        content=task.task_no, before_data=original,
                        after_data={"worker_id": worker.id, "warehouse_id": warehouse.id, "expected": str(task.planned_quantity)})
    return task
