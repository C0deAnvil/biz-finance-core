from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload

from database import get_db
from dependencies import get_current_user
from models import (FactoryLot, FactoryMaterialTicket as Ticket, InventoryTransaction, ProductionTask,
                    SalesOrder, User, Product, Warehouse, InventoryBatch, InventoryOperationRequest, PurchaseReceipt, PurchaseOrder, QualityTask, Attachment, PlacementPrintJob)
from responses import api_response
from services import factory_batches as flow
from services.core import write_operation_log

router = APIRouter(prefix="/production/factory", tags=["生产批次"])


from api.routers.production_supply import planner
from schemas.production import ProductionTaskCreate


@router.post("/{task_id}/adopt")
def adopt_legacy(task_id: int, payload: ProductionTaskCreate,
                 db: Session = Depends(get_db), user: User = Depends(planner)):
    from services.production_adoption import adopt
    task = adopt(db, task_id, payload, user)
    db.commit()
    return api_response(data={"id": task.id, "task_no": task.task_no})
Qty = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=4)]
Location = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
DB = Annotated[Session, Depends(get_db)]
Actor = Annotated[User, Depends(get_current_user)]


class MaterialRequest(BaseModel):
    kind: Literal["issue", "return"]
    material_id: int
    source_id: int | None = None
    quantity: Qty
    note: str = Field("", max_length=500)


class Review(BaseModel):
    approve: bool
    note: str = Field("", max_length=500)


class Posting(BaseModel):
    inventory_request_id: int | None = None
    quantity: Qty
    batch_no: str | None = Field(None, max_length=80)
    attachment_id: int
    note: str = Field("", max_length=500)


class Receipt(BaseModel):
    inventory_request_id: int | None = None
    quantity: Qty
    confirmation: Qty
    inputs: dict[int, Qty] = Field(default_factory=dict)
    lot_inputs: list[dict[int, Qty]] | None = Field(None, min_length=1, max_length=1000)
    location: str = Field("待检区", max_length=120)
    kg_per_unit: Qty | None = None
    attachment_id: int


class Movement(BaseModel):
    inventory_request_id: int | None = None
    location: str = Field("", max_length=120)
    quantity: Decimal = Field(ge=0, decimal_places=4)


class Disposition(BaseModel):
    decision: Literal["scrap", "reinspect", "rework"]
    reason: str = Field(min_length=2, max_length=500)


def finish(db, task, user, action, data):
    from services.factory_inventory_requests import sync_task
    sync_task(db,task)
    write_operation_log(db, user_id=user.id, module="production", action=action,
                        content=task.task_no, after_data={"task_id": task.id, **data})
    db.commit()
    return api_response(data={"status": task.status})


def capabilities(db, task, user):
    admin = user.role.code == "system_admin"
    return {
        "worker": admin or user.id in {task.created_by_id, task.ext_json["worker_id"]},
        "raw": admin or user.role.code == "inventory_super" or user.id in flow.keepers(db, flow._raw_warehouse(db).id),
        "finished": admin or user.role.code == "inventory_super" or user.id in flow.keepers(db, task.warehouse_id),
        "supervisor": admin or user.id in flow.supervisors(db, task),
    }


@router.get("")
def list_tasks(db: DB, user: Actor, search: str = "", closed: bool = False, approvals: bool = False):
    query = select(ProductionTask).options(joinedload(ProductionTask.product)).where(
        ProductionTask.ext_json["factory_flow"].as_boolean().is_(True),
        ProductionTask.status.in_(["completed"] if closed else ["factory_open", "factory_review"]))
    if approvals:
        query = query.where(or_(ProductionTask.status == "factory_review",
            ProductionTask.id.in_(select(Ticket.task_id).where(Ticket.status == "review")),
            ProductionTask.id.in_(select(FactoryLot.task_id).where(FactoryLot.status == "isolated"))))
    if search:
        query = query.where(or_(ProductionTask.task_no.contains(search),
            ProductionTask.product.has(Product.name.contains(search)),
            ProductionTask.ext_json["worker"].as_string().contains(search),
            ProductionTask.ext_json["workshop"].as_string().contains(search),
            ProductionTask.id.in_(select(Ticket.task_id).where(Ticket.batch_no.contains(search))),
            ProductionTask.id.in_(select(FactoryLot.task_id).where(FactoryLot.batch_no.contains(search)))))
    found = []
    access_cache = {}
    for task in db.scalars(query.order_by(ProductionTask.id.desc())):
        meta = task.ext_json
        key = (task.created_by_id, meta["worker_id"], task.warehouse_id)
        if key not in access_cache:
            access_cache[key] = capabilities(db, task, user)
        rights = access_cache[key]
        if not (rights["supervisor"] if approvals else any(rights.values())):
            continue
        job = db.scalar(select(PlacementPrintJob).where(PlacementPrintJob.production_task_id == task.id))
        found.append(dict(id=task.id, task_no=task.task_no, product=task.product.name, print_status=job.status if job else "printed" if meta.get("production_printed_at") else "not_queued",
                          expected=task.planned_quantity, produced=task.produced_quantity, status=task.status, **meta, rights=rights))
    return api_response(data=found)


@router.get("/{task_id}")
def detail(task_id: int, db: DB, user: Actor):
    task = flow.lock_task(db, task_id)
    rights = capabilities(db, task, user)
    flow.check(any(rights.values()), "无权查看这张任务", 403)
    rows = flow.tickets(db, task)
    materials = [dict(id=u.material_id, name=u.material.name, unit=u.material.unit, net=u.actual_quantity,
                      issued=sum((r.actual for r in rows if r.material_id==u.material_id and r.kind=="issue" and r.status=="posted"),flow.ZERO),
                      consumed=sum((r.consumed for r in rows if r.material_id==u.material_id and r.kind=="issue" and r.status=="posted"),flow.ZERO),
                      limits=task.ext_json["limits"][str(u.material_id)]) for u in task.usages]
    material_tickets = [dict(id=r.id, kind=r.kind, source_id=r.source_id, material_id=r.material_id,
                             material=next(m["name"] for m in materials if m["id"] == r.material_id),
                             status=r.status, requested=r.requested, actual=r.actual, batch=r.batch_no,
                             available=flow.balance(rows, r) if r.kind == "issue" and r.status == "posted" else 0,
                             confirmed_by=db.get(User,r.keeper_id).full_name if r.keeper_id and db.get(User,r.keeper_id) else None,
                             attachment_id=r.attachment_id, note=r.note, applicant=r.applicant_id) for r in rows]
    batches = []
    for lot in flow.lots(db, task):
        movements = db.scalars(select(InventoryTransaction).where(InventoryTransaction.batch_no == lot.batch_no,
                               InventoryTransaction.product_id == task.product_id).order_by(InventoryTransaction.id)).all()
        destinations = []
        for tx in movements:
            order = db.get(SalesOrder, tx.related_id) if tx.related_type == "sales_order" else None
            destinations.append(dict(type=tx.transaction_type, quantity=tx.quantity, warehouse_id=tx.warehouse_id,
                                     document=order.order_no if order and rights["supervisor"] else tx.transaction_no,
                                     customer=order.customer.name if order and order.customer and rights["supervisor"] else None))
        balances = db.execute(select(Warehouse.name, InventoryBatch.quantity).join(Warehouse, Warehouse.id == InventoryBatch.warehouse_id)
            .where(InventoryBatch.batch_no == lot.batch_no, InventoryBatch.product_id == task.product_id, InventoryBatch.quantity > 0)).all()
        sources = []
        for source in lot.sources:
            receipts = []
            for op in db.scalars(select(InventoryOperationRequest).join(InventoryTransaction,
                    InventoryTransaction.related_id == InventoryOperationRequest.id).where(
                    InventoryTransaction.material_id == source["material"], InventoryTransaction.batch_no == source["batch"],
                    InventoryTransaction.related_type == "inventory_operation_request",
                    InventoryOperationRequest.source_type == "purchase_receipt",
                    InventoryTransaction.quantity > 0)).unique():
                receipt = db.get(PurchaseReceipt, op.source_id)
                po = db.get(PurchaseOrder, receipt.purchase_order_id) if receipt else None
                if po:
                    receipts.append(dict(receipt=receipt.receipt_no, order=po.order_no, supplier=po.supplier.name))
            sources.append({**source, "purchases": receipts})
        reports = db.scalars(select(Attachment).join(QualityTask, QualityTask.id == Attachment.business_id)
                .where(Attachment.business_type == "factory_qc", QualityTask.batch_no == lot.batch_no,
                       QualityTask.production_task_id == task.id)).all()
        parent = db.get(FactoryLot, lot.parent_lot_id) if lot.parent_lot_id else None
        batches.append(dict(id=lot.id, parent=parent.batch_no if parent else None,
                            reports=[dict(id=r.id, original_name=r.original_name) for r in reports], batch=lot.batch_no, quantity=lot.quantity, sample=lot.sample_quantity,
                            status=lot.status, grade=lot.grade, location=lot.location, staging=lot.staging_location,
                            stock=[dict(warehouse=w, quantity=q) for w, q in balances], sources=sources, movements=destinations, attachment_id=lot.receipt_attachment_id,
                            quality_id=lot.quality_task_id, disposition=lot.disposition))
    from services.production_runs import records
    return api_response(data=dict(task=dict(id=task.id,task_no=task.task_no,product=task.product.name,
        expected=task.planned_quantity,produced=task.produced_quantity,status=task.status,**task.ext_json),
        materials=materials, tickets=material_tickets, lots=batches, rights=rights, runs=records(db, task),
                                  notes=task.notes, warehouse=task.warehouse.name))


@router.post("/{task_id}/materials")
def request(task_id: int, p: MaterialRequest, db: DB, user: Actor):
    task = flow.lock_task(db, task_id)
    flow.request_material(db, task, user, p)
    return finish(db, task, user, "factory_material_request", p.model_dump(mode="json"))


def child(db, model, task, ident):
    row = db.scalar(select(model).where(model.id == ident, model.task_id == task.id).with_for_update())
    flow.check(row, "任务明细不存在", 404)
    return row


@router.post("/{task_id}/tickets/{ident}/review")
def review(task_id: int, ident: int, p: Review, db: DB, user: Actor):
    task = flow.lock_task(db, task_id)
    row = child(db, Ticket, task, ident)
    flow.review_ticket(db, task, row, user, p.approve)
    return finish(db, task, user, "factory_material_review", {"ticket": ident, **p.model_dump()})


@router.post("/{task_id}/tickets/{ident}/withdraw")
def withdraw(task_id: int, ident: int, db: DB, user: Actor):
    task = flow.lock_task(db, task_id)
    row = child(db, Ticket, task, ident)
    flow.check(row.applicant_id == user.id and row.status in {"pending", "review"}, "只能撤回本人尚未入账的申请")
    row.status = "withdrawn"
    return finish(db, task, user, "factory_withdraw", {"ticket": ident})


@router.post("/{task_id}/tickets/{ident}/post")
def post_ticket(task_id: int, ident: int, p: Posting, db: DB, user: Actor):
    task = flow.lock_task(db, task_id)
    from services.factory_inventory_requests import validate_pending
    validate_pending(db,task,p.inventory_request_id,"factory_ticket",ident)
    flow.post_ticket(db, task, child(db, Ticket, task, ident), user, p)
    return finish(db, task, user, "factory_material_post", {"ticket": ident, **p.model_dump(mode="json")})


@router.post("/{task_id}/receipt")
def receive(task_id: int, p: Receipt, db: DB, user: Actor):
    task = flow.lock_task(db, task_id)
    from services.factory_inventory_requests import validate_pending
    validate_pending(db,task,p.inventory_request_id,"factory_receipt_ready",task_id)
    flow.receive(db, task, user, p)
    return finish(db, task, user, "factory_weigh_receipt", p.model_dump(mode="json"))


@router.post("/{task_id}/lots/{ident}/move")
def move(task_id: int, ident: int, p: Movement, db: DB, user: Actor):
    task = flow.lock_task(db, task_id)
    from services.factory_inventory_requests import validate_pending
    validate_pending(db,task,p.inventory_request_id,"factory_lot",ident)
    lot = child(db, FactoryLot, task, ident)
    flow.move(db, task, lot, user, p)
    return finish(db, task, user, "factory_move", {"batch": lot.batch_no, **p.model_dump(mode="json")})


@router.post("/{task_id}/lots/{ident}/dispose")
def dispose(task_id: int, ident: int, p: Disposition, db: DB, user: Actor):
    task = flow.lock_task(db, task_id)
    flow.access(db, task, user, "supervisor")
    lot = child(db, FactoryLot, task, ident)
    flow.check(lot.status == "isolated", "须由库管先转入不合格区")
    lot.disposition = p.reason
    if p.decision == "rework":
        lot.status = "reworking"
        flow.announce(db, task, user, f"{lot.batch_no} 待返工并重新称重", [task.ext_json["worker_id"], *flow.keepers(db, task.warehouse_id)])
    elif p.decision == "scrap":
        lot.status = "scrapped"
        task.scrap_quantity += lot.quantity - lot.sample_quantity
    else:
        lot.quality_task_id = flow.quality_task(db, task, lot.batch_no, user).id
        lot.status = "testing"
        flow.announce(db, task, user, f"{lot.batch_no} 待复检", flow.resolve_quality_recipients_for_warehouse(db, warehouse_id=task.warehouse_id, fallback_user_ids=[]))
    return finish(db, task, user, "factory_disposition", {"batch": lot.batch_no, **p.model_dump()})


class ReworkReceipt(BaseModel):
    inventory_request_id: int | None = None
    quantity: Qty
    confirmation: Qty
    location: str = Field("待检区", max_length=120)
    attachment_id: int


@router.post("/{task_id}/lots/{ident}/rework-receipt")
def rework_receipt(task_id: int, ident: int, p: ReworkReceipt, db: DB, user: Actor):
    task = flow.lock_task(db, task_id)
    from services.factory_inventory_requests import validate_pending
    validate_pending(db,task,p.inventory_request_id,"factory_rework",ident)
    flow.access(db, task, user, "finished")
    parent = child(db, FactoryLot, task, ident)
    flow.check(parent.status == "reworking", "当前批次没有待实收的返工")
    remaining = parent.quantity - parent.sample_quantity
    flow.check(p.quantity == p.confirmation and p.quantity <= remaining, "请核对两次返工实重和原批次余量")
    flow.evidence(db, user, "factory_rework", parent.id, p.attachment_id)
    prefix, seq = flow.batch_sequence(db, task)
    number = f"{prefix}{seq + 1:03d}"
    qc = flow.quality_task(db, task, number, user)
    from services.production_runs import ensure_run
    run = ensure_run(db, task)
    db.add(FactoryLot(task_id=task.id, run_id=run.id, parent_lot_id=parent.id, batch_no=number, quality_task_id=qc.id,
                      received_by=user.id, receipt_attachment_id=p.attachment_id, quantity=p.quantity,
                      material_cost=(parent.material_cost * remaining / parent.quantity).quantize(flow.QUANTUM),
                      sources=parent.sources, location=p.location.strip() or "待检区", staging_location=p.location.strip() or "待检区", status="testing"))
    parent.status = "reworked"
    task.scrap_quantity += remaining - p.quantity
    return finish(db, task, user, "factory_rework_receipt", {"batch": number, "parent": parent.batch_no})


@router.post("/{task_id}/close")
def close(task_id: int, p: Review, db: DB, user: Actor):
    task = flow.lock_task(db, task_id)
    flow.close_task(db, task, user, p)
    return finish(db, task, user, "factory_close", p.model_dump())

