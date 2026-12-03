"""Durable inventory inbox for the factory workflow; no second stock posting path."""
from collections import defaultdict
from decimal import Decimal
from fastapi import HTTPException
from sqlalchemy import select,func
from models import (FactoryLot, FactoryMaterialTicket, InventoryOperationRequest, InventoryTransaction,
                    ProductionTask, User)
from services.core import next_business_no, complete_todos, create_notification
from services.time_utils import now_local

SOURCES = {"factory_ticket", "factory_receipt_ready", "factory_receipt_evidence", "factory_lot", "factory_rework"}
LABELS = {"factory_material_issue":"生产领料出库", "factory_material_return":"生产退料入库",
          "factory_receipt":"生产核对待检实收", "factory_putaway":"生产质检合格正式入库",
          "factory_isolate":"不合格品转入隔离区", "factory_rework_receipt":"生产返工待检实收"}


def _ensure(db, task, source, ident, category, items, warehouse_id, applicant_id, created_at=None):
    row = db.scalar(select(InventoryOperationRequest).where(
        InventoryOperationRequest.source_type==source, InventoryOperationRequest.source_id==ident,
        InventoryOperationRequest.request_category==category).order_by(InventoryOperationRequest.id.desc()).limit(1).with_for_update())
    if row:
        return row
    row=InventoryOperationRequest(request_no=next_business_no(db,"CK" if category=="factory_material_issue" else "RK"),
        operation_type="outbound" if category=="factory_material_issue" else "inbound",request_category=category,
        source_module="production",source_type=source,source_id=ident,source_no=task.task_no,
        warehouse_id=warehouse_id,requested_by_id=applicant_id,status="new",original_items_json=items,
        handled_items_json=[],remark=LABELS[category],created_at=created_at or now_local())
    db.add(row);db.flush()
    return row


def _state(db,row,state,recipients,*,items=None,keeper=None,completed_at=None):
    previous=row.status
    if previous=="completed" and state=="completed":
        return  # Completed documents keep their original quantities, locations and timestamps.
    row.status=state
    if items is not None:
        row.handled_items_json=items
    if state=="completed":
        row.handled_by_id=keeper
        row.completed_at=completed_at or row.completed_at or now_local()
    if state!="pending":
        complete_todos(db,business_type="inventory_operation_request",business_id=row.id)
    elif previous!="pending":
        from services.workflow import _ensure_inventory_operation_todos
        _ensure_inventory_operation_todos(db,request=row,user_ids=recipients,
            title=f"待处理{LABELS[row.request_category]} {row.source_no}",description="请到库存状态的库存作业请求核对实际批号、数量与凭证。")
        if recipients:
            create_notification(db,title=LABELS[row.request_category],content=f"{row.source_no} 待库管处理",
                module="inventory",recipient_user_ids=recipients,created_by_id=row.requested_by_id)


def _product(task,lot=None):
    return {"product_id":task.product_id,"quantity":str(lot.quantity-lot.sample_quantity) if lot else "0",
            "batch_no":lot.batch_no if lot else None,"quantity_pending":lot is None,
            "task_id":task.id,"lot_id":lot.id if lot else None,
            "quality_grade":lot.grade if lot else None,
            "quality_task_id":lot.quality_task_id if lot else None}


def sync_task(db,task):
    if not (task.ext_json or {}).get("factory_flow"):
        return
    from services import factory_batches as flow
    db.flush()
    if not (task.ext_json or {}).get("inventory_inbox_synced"):
        task.ext_json={**(task.ext_json or {}),"inventory_inbox_synced":True}
    raw=flow._raw_warehouse(db).id
    raw_users,finished_users=flow.keepers(db,raw),flow.keepers(db,task.warehouse_id)
    active=task.status=="factory_open"
    tickets=flow.tickets(db,task)
    for ticket in tickets:
        category="factory_material_issue" if ticket.kind=="issue" else "factory_material_return"
        source=db.get(FactoryMaterialTicket,ticket.source_id) if ticket.source_id else None
        original={"material_id":ticket.material_id,"quantity":str(ticket.requested),
                  "batch_no":source.batch_no if source else None,"task_id":task.id,"ticket_id":ticket.id}
        row=_ensure(db,task,"factory_ticket",ticket.id,category,[original],raw,ticket.applicant_id,ticket.created_at)
        state={"review":"pending_supervisor_approval","withdrawn":"cancelled","posted":"completed"}.get(ticket.status,ticket.status)
        if not active and state in {"pending","pending_supervisor_approval"}:
            state="cancelled"
        tx=db.scalar(select(InventoryTransaction).where(InventoryTransaction.related_type=="factory_ticket",
            InventoryTransaction.related_id==ticket.id).order_by(InventoryTransaction.id).limit(1)) if state=="completed" else None
        handled=[{**original,"batch_no":ticket.batch_no,"quantity":str(ticket.actual),
                  "requested_quantity":str(ticket.requested),"warehouse_confirmed_quantity":str(ticket.actual),
                  "warehouse_confirmed_by_id":ticket.keeper_id,
                  "warehouse_confirmed_at":tx.created_at.isoformat() if tx else None,
                  "attachment_id":ticket.attachment_id,"transaction_id":tx.id if tx else None}] if state=="completed" else None
        _state(db,row,state,raw_users,items=handled,keeper=ticket.keeper_id,completed_at=tx.created_at if tx else None)
        row.handled_remark=ticket.note
    lots=list(db.scalars(select(FactoryLot).where(FactoryLot.task_id==task.id).order_by(FactoryLot.id)))
    receipts=defaultdict(list)
    for lot in lots:
        if not lot.parent_lot_id:
            receipts[lot.receipt_attachment_id].append(lot)
    for evidence,children in receipts.items():
        done=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=="factory_receipt_evidence",
            InventoryOperationRequest.source_id==evidence).limit(1))
        if done:
            continue
        ready=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=="factory_receipt_ready",
            InventoryOperationRequest.source_id==task.id,InventoryOperationRequest.status=="pending").with_for_update())
        row=ready or _ensure(db,task,"factory_receipt_evidence",evidence,"factory_receipt",[_product(task)],
                            task.warehouse_id,task.created_by_id,children[0].created_at)
        row.source_type,row.source_id="factory_receipt_evidence",evidence
        _state(db,row,"completed",[],keeper=children[0].received_by,completed_at=children[0].created_at,
            items=[{**_product(task,l),"quantity":str(l.quantity),"attachment_id":evidence,"location":l.staging_location} for l in children])
    ready=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=="factory_receipt_ready",
        InventoryOperationRequest.source_id==task.id).order_by(InventoryOperationRequest.id.desc()).limit(1))
    available=any(flow.balance(tickets,t)-sum((r.requested for r in tickets if r.kind=="return" and r.source_id==t.id and r.status=="pending"),Decimal(0))>0
                  for t in tickets if t.kind=="issue" and t.status=="posted")
    if active and available:
        if ready and ready.status!="pending":
            # Superseded ready records are audit evidence; use a new pending request.
            ready=None
        if ready is None:
            row=InventoryOperationRequest(request_no=next_business_no(db,"RK"),operation_type="inbound",
                request_category="factory_receipt",source_module="production",source_type="factory_receipt_ready",
                source_id=task.id,source_no=task.task_no,warehouse_id=task.warehouse_id,requested_by_id=task.created_by_id,
                status="new",original_items_json=[_product(task)],remark=LABELS["factory_receipt"])
            db.add(row);db.flush();ready=row
        _state(db,ready,"pending",finished_users)
    elif ready and ready.status=="pending":
        _state(db,ready,"cancelled",[])
    for lot in lots:
        for category,waiting,finished in [("factory_putaway","putaway","stored"),("factory_isolate","isolate","isolated")]:
            old=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=="factory_lot",
                InventoryOperationRequest.source_id==lot.id,InventoryOperationRequest.request_category==category).order_by(InventoryOperationRequest.id.desc()).limit(1))
            if lot.status not in {waiting,finished} and not old:
                continue
            item=_product(task,lot)
            row=old or _ensure(db,task,"factory_lot",lot.id,category,[item],task.warehouse_id,task.created_by_id)
            if lot.status==waiting:
                if row.status=="completed" and (row.original_items_json or [{}])[0].get("quality_task_id")!=lot.quality_task_id:
                    row=InventoryOperationRequest(request_no=next_business_no(db,"RK"),operation_type="inbound",request_category=category,
                        source_module="production",source_type="factory_lot",source_id=lot.id,source_no=task.task_no,
                        warehouse_id=task.warehouse_id,requested_by_id=task.created_by_id,status="new",original_items_json=[item])
                    db.add(row);db.flush()
                _state(db,row,"pending",finished_users)
            elif lot.status==finished:
                tx=db.scalar(select(InventoryTransaction).where(InventoryTransaction.related_type=="factory_lot",
                    InventoryTransaction.related_id==lot.id,InventoryTransaction.quantity>0).order_by(InventoryTransaction.id).limit(1)) if category=="factory_putaway" else None
                _state(db,row,"completed",[],items=[{**item,"location":lot.location,"transaction_id":tx.id if tx else None}],keeper=lot.moved_by,completed_at=lot.moved_at)
            elif row.status=="pending":
                _state(db,row,"cancelled",[])
        children=[l for l in lots if l.parent_lot_id==lot.id]
        if lot.status=="reworking" or children:
            row=_ensure(db,task,"factory_rework",lot.id,"factory_rework_receipt",[_product(task,lot)],task.warehouse_id,task.created_by_id)
            if children:
                _state(db,row,"completed",[],keeper=children[0].received_by,completed_at=children[0].created_at,
                    items=[{**_product(task,l),"quantity":str(l.quantity),"attachment_id":l.receipt_attachment_id} for l in children])
            else:
                _state(db,row,"pending",finished_users)
    db.flush()


def context(db,row):
    if row.source_type=="factory_ticket":
        ticket=db.get(FactoryMaterialTicket,row.source_id)
        return db.get(ProductionTask,ticket.task_id) if ticket else None,"post",ticket.id if ticket else None
    if row.source_type=="factory_receipt_ready":
        return db.get(ProductionTask,row.source_id),"receipt",None
    if row.source_type=="factory_receipt_evidence":
        lot=db.scalar(select(FactoryLot).where(FactoryLot.receipt_attachment_id==row.source_id))
        return db.get(ProductionTask,lot.task_id) if lot else None,"receipt",None
    lot=db.get(FactoryLot,row.source_id)
    return db.get(ProductionTask,lot.task_id) if lot else None,"rework" if row.source_type=="factory_rework" else "move",lot.id if lot else None


def reject(db,row,user,reason):
    from services import factory_batches as flow
    task,action,ident=context(db,row)
    if not task or action!="post":
        raise HTTPException(409,"此作业应核对实际货物后处理，不能直接驳回")
    task=flow.lock_task(db,task.id)
    flow.access(db,task,user,"raw")
    ticket=db.scalar(select(FactoryMaterialTicket).where(FactoryMaterialTicket.id==ident).with_for_update())
    flow.check(ticket.status=="pending" and task.status=="factory_open","申请已处理或仍待主管审批")
    ticket.status,ticket.keeper_id="rejected",user.id
    ticket.note=(ticket.note or "")+"\n库管驳回："+reason
    sync_task(db,task)
    flow.announce(db,task,user,"领退料申请已被库管驳回",[ticket.applicant_id])


def validate_pending(db,task,request_id,source,target):
    if request_id is None:
        return
    row=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.id==request_id).with_for_update())
    if not row or row.status!="pending" or row.source_type!=source or row.source_id!=target:
        raise HTTPException(409,"此库存作业已处理或状态已变化，请刷新后核对")
    owner,_,_=context(db,row)
    if not owner or owner.id!=task.id:
        raise HTTPException(409,"库存作业不属于当前生产任务")


def repair(db):
    for old in db.scalars(select(InventoryOperationRequest).where(
        InventoryOperationRequest.request_category.in_(["production_material_issue","production_finished_inbound","production_quality_inbound"]),
        InventoryOperationRequest.status.in_(["pending","processing","pending_manager_approval"]))):
        old.status="cancelled"
        old.handled_remark="旧生产领料、报工申请入库流程已停用，请使用按批次核对的新生产作业。"
        complete_todos(db,business_type="inventory_operation_request",business_id=old.id)
    for task in db.scalars(select(ProductionTask).where(ProductionTask.ext_json["factory_flow"].as_boolean().is_(True),
        func.coalesce(ProductionTask.ext_json["inventory_inbox_synced"].as_boolean(),False).is_(False)).order_by(ProductionTask.id).with_for_update()):
        sync_task(db,task)
