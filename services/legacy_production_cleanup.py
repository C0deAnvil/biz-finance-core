"""Retire the old workflow without removing stock, QC or accounting evidence."""
from decimal import Decimal
from sqlalchemy import select, or_, delete
from models import (Base, ProductionTask, ProductionMaterialUsage, InventoryOperationRequest,
    InventoryTransaction, Attachment, QualityTask, QualityInboundApplication)
from services.core import complete_todos, write_operation_log
from services.time_utils import now_local


def candidates(db):
    return [task for task in db.scalars(select(ProductionTask).where(
        ProductionTask.source_type.in_(["manual","sales_order","routine_plan","fulfillment_demand","rework"]),
        ProductionTask.status != "legacy_archived").order_by(ProductionTask.id).with_for_update())
        if not (task.ext_json or {}).get("factory_flow")]


def linked_requests(db, task, usages):
    return list(db.scalars(select(InventoryOperationRequest).where(or_(
        InventoryOperationRequest.source_type.in_(["production_task","quality_inbound"]) & (InventoryOperationRequest.source_id==task.id),
        (InventoryOperationRequest.source_type=="production_material_usage") & InventoryOperationRequest.source_id.in_([u.id for u in usages]),
    )).with_for_update()))


def deletion_blocker(db, task, usages):
    if task.sales_order_id or task.fulfillment_demand_id or task.parent_task_id:
        return "关联销售需求或来源任务"
    # Check every declared FK, including future modules added to the application.
    for table in Base.metadata.tables.values():
        if table.name == "production_material_usages":
            continue
        for column in table.c:
            if any(f.column.table.name=="production_tasks" for f in column.foreign_keys):
                if db.execute(select(column).where(column==task.id).limit(1)).first():
                    return "关联单据 "+table.name
        for id_name,type_name in [("business_id","business_type"),("related_id","related_type"),
                                  ("source_id","source_type"),("replenishment_source_id","replenishment_source_type")]:
            if id_name not in table.c or type_name not in table.c:
                continue
            if db.execute(select(table.c[id_name]).where(table.c[id_name]==task.id,
                table.c[type_name].in_(["production","production_task","production_order","quality_inbound"])).limit(1)).first():
                return "关联业务记录 "+table.name
            if db.execute(select(table.c[id_name]).where(table.c[id_name].in_([u.id for u in usages]),
                table.c[type_name].in_(["production_material_usage","production_material_request","production_special_request"])).limit(1)).first():
                return "关联领料记录 "+table.name
    if any(Decimal(getattr(task,k) or 0) for k in ["produced_quantity","reported_quantity","accepted_quantity","scrap_quantity"]):
        return "已有报工或实收记录"
    if any(Decimal(u.actual_quantity or 0) or Decimal(u.issued_quantity or 0) for u in usages):
        return "已有实际用料"
    if linked_requests(db,task,usages):
        return "已有库存作业单"
    if db.scalar(select(InventoryTransaction.id).where(
        InventoryTransaction.related_type.in_(["production_task","production"]),
        InventoryTransaction.related_id==task.id).limit(1)):
        return "已有库存流水"
    if db.scalar(select(InventoryTransaction.id).where(
        InventoryTransaction.related_type=="production_material_usage",
        InventoryTransaction.related_id.in_([u.id for u in usages])).limit(1)):
        return "已有领料流水"
    if db.scalar(select(Attachment.id).where(Attachment.business_type.in_(["production_task","production"]),
        Attachment.business_id==task.id).limit(1)):
        return "已有附件"
    return None


def plan(db, tasks):
    rows=[]
    for task in tasks:
        usages=list(db.scalars(select(ProductionMaterialUsage).where(ProductionMaterialUsage.production_task_id==task.id).with_for_update()))
        reason=deletion_blocker(db,task,usages)
        rows.append(dict(task=task,usages=usages,action="archive" if reason else "delete",reason=reason))
    return rows


def apply(db, rows, user, backup_path):
    summary=[]
    for row in rows:
        task,usages=row["task"],row["usages"]
        complete_todos(db,business_type="production_task",business_id=task.id)
        for usage in usages:
            for kind in ["production_material_request","production_special_request"]:
                complete_todos(db,business_type=kind,business_id=usage.id)
        if row["action"]=="delete":
            db.execute(delete(ProductionMaterialUsage).where(ProductionMaterialUsage.production_task_id==task.id))
            db.delete(task)
        else:
            task.ext_json={**(task.ext_json or {}),"legacy_archive":{
                "previous_status":task.status,"archived_at":now_local().isoformat(),
                "by":user.id,"backup":backup_path,"reason":row["reason"]}}
            task.status="legacy_archived"
            for request in linked_requests(db,task,usages):
                if request.status not in {"completed","cancelled","rejected"}:
                    request.status="cancelled"
                    complete_todos(db,business_type="inventory_operation_request",business_id=request.id)
            for qc in db.scalars(select(QualityTask).where(QualityTask.production_task_id==task.id).with_for_update()):
                if qc.status not in {"completed","cancelled","scrapped","partially_scrapped","reworked"}:
                    qc.status="cancelled"
                complete_todos(db,business_type="quality_task",business_id=qc.id)
                app=db.scalar(select(QualityInboundApplication).where(QualityInboundApplication.quality_task_id==qc.id))
                if app and app.status not in {"approved","cancelled","rejected"}:
                    app.status="cancelled"
        summary.append(dict(id=task.id,task_no=task.task_no,action=row["action"],reason=row["reason"]))
    write_operation_log(db,user_id=user.id,module="production",action="retire_legacy_production",
        content="旧任务退出业务流程；无关联空单删除，关联历史保留审计",after_data={"backup":backup_path,"tasks":summary})
    db.flush()
    return summary
