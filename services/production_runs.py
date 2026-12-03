"""Daily task records. Actual consumption comes from original lot sources only."""
from decimal import Decimal
from sqlalchemy import select
from models import FactoryProductionRun, FactoryLot, Material, User
from services.time_utils import now_local


def ensure_run(db, task, day=None):
    # Every caller holds the task lock, or is creating a new task.
    day = day or now_local().date()
    row = db.scalar(select(FactoryProductionRun).where(
        FactoryProductionRun.task_id == task.id, FactoryProductionRun.production_date == day))
    if row:
        return row
    responsible = db.get(User, task.created_by_id)
    worker_id = task.ext_json["worker_id"]
    row = FactoryProductionRun(run_no=f"RC{day:%y%m%d}-{worker_id:03d}-{task.id}",
        task_id=task.id, production_date=day, snapshot={
            **task.ext_json, "responsible_id": task.created_by_id,
            "responsible": responsible.full_name if responsible else "未记录",
            "product": task.product.name, "expected_quantity": str(task.planned_quantity),
            "requirements": task.notes})
    db.add(row)
    db.flush()
    return row


def records(db, task):
    runs = list(db.scalars(select(FactoryProductionRun).where(
        FactoryProductionRun.task_id == task.id).order_by(FactoryProductionRun.production_date.desc())))
    lots = list(db.scalars(select(FactoryLot).where(FactoryLot.task_id == task.id).order_by(FactoryLot.id)))
    result = []
    for run in runs:
        children = [lot for lot in lots if lot.run_id == run.id]
        inputs = {}
        for lot in children:
            if lot.parent_lot_id:
                continue  # Rework carries forward original inputs; never consume them again.
            for source in lot.sources:
                key = (source["material"], source["batch"], source["ticket"])
                inputs[key] = inputs.get(key, Decimal(0)) + Decimal(source["quantity"])
        materials = []
        for (ident, batch, ticket), qty in inputs.items():
            material = db.get(Material, ident)
            materials.append(dict(material_id=ident, material=material.name, unit=material.unit,
                                  batch_no=batch, ticket_id=ticket, consumed=qty))
        responsible = db.get(User, run.snapshot.get("responsible_id"))
        result.append(dict(id=run.id, run_no=run.run_no, production_date=run.production_date,
            worker=run.snapshot.get("worker"), worker_no=run.snapshot.get("worker_id"),
            responsible=run.snapshot.get("responsible") or (responsible.full_name if responsible else "未记录"),
            workshop=run.snapshot.get("workshop"), product=run.snapshot.get("product") or task.product.name,
            packaging=run.snapshot.get("packaging"), specification=run.snapshot.get("specification"),
            unit=run.snapshot.get("unit"), received=sum((lot.quantity for lot in children if not lot.parent_lot_id), Decimal(0)),
            rework_received=sum((lot.quantity for lot in children if lot.parent_lot_id), Decimal(0)),
            inputs=materials, lots=[dict(id=l.id, batch_no=l.batch_no, quantity=l.quantity,
                grade=l.grade, status=l.status, location=l.location, received_at=l.created_at,
                quality_task_id=l.quality_task_id, attachment_id=l.receipt_attachment_id,
                rework=bool(l.parent_lot_id)) for l in children]))
    return result
