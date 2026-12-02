from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from database import get_db
from dependencies import require_roles
from models import FulfillmentDemand, InventoryDispatchQueue, ProductionSupplyAllocation, ProductionTask, User
from responses import api_response
from schemas.production import ProductionTaskCreate
from services.core import write_operation_log
from services.production_service import create_task
from services.production_supply import assign, free_quantity, lock_product

router = APIRouter(prefix="/production/supply", tags=["生产供应分配"])


def planner(user: User = Depends(require_roles("production", "manager", "system_admin"))):
    if user.role.code == "production" and user.data_scope == "self":
        raise HTTPException(403, "请由生产负责人分配需求")
    return user


@router.get("")
def board(user: User = Depends(planner), db: Session = Depends(get_db)):
    demands = db.scalars(select(FulfillmentDemand).where(
        FulfillmentDemand.fulfillment_mode == "production",
        FulfillmentDemand.status != "cancelled",
    ).order_by(FulfillmentDemand.id.desc())).all()
    tasks = db.scalars(select(ProductionTask).where(ProductionTask.status == "factory_open")).all()
    links = db.scalars(select(ProductionSupplyAllocation)).all()
    targets = dict(db.execute(select(InventoryDispatchQueue.sales_order_id, InventoryDispatchQueue.warehouse_id)).all())
    received = {}
    for link in links:
        received[link.demand_id] = received.get(link.demand_id, Decimal(0)) + link.received_quantity
    return api_response(data=dict(
        demands=[dict(id=d.id, number=d.demand_no, product_id=d.product_id, product=d.product.name,
                      warehouse_id=targets.get(d.sales_order_id),
                      packaging_id=d.sales_order_item.packaging_config_id if d.sales_order_item else None,
                      packaging=d.sales_order_item.packaging_config.packaging_name if d.sales_order_item and d.sales_order_item.packaging_config else None,
                      specification=d.sales_order_item.display_specification if d.sales_order_item else d.product.specification,
                      required=d.required_quantity or d.shortage_quantity, pending=d.shortage_quantity,
                      planned=d.fulfilled_quantity, received=received.get(d.id, 0)) for d in demands],
        tasks=[dict(id=t.id, number=t.task_no, product_id=t.product_id, product=t.product.name,
                    warehouse_id=t.warehouse_id,
                    packaging_id=(t.ext_json or {}).get("packaging_id"),
                    expected=t.planned_quantity, free=free_quantity(db, t)) for t in tasks],
    ))


class DemandQuantity(BaseModel):
    demand_id: int
    quantity: Decimal = Field(gt=0, decimal_places=4)


class AllocationRequest(BaseModel):
    task_id: int
    demands: list[DemandQuantity] = Field(min_length=1)


@router.post("/allocate")
def allocate(payload: AllocationRequest, user: User = Depends(planner), db: Session = Depends(get_db)):
    task = db.get(ProductionTask, payload.task_id)
    if task is None:
        raise HTTPException(404, "生产任务不存在")
    lock_product(db, task.product_id)
    db.refresh(task, with_for_update=True)
    for item in payload.demands:
        demand = db.scalar(select(FulfillmentDemand).where(FulfillmentDemand.id == item.demand_id).with_for_update())
        if demand is None:
            raise HTTPException(404, "补货需求不存在")
        assign(db, task, demand, item.quantity)
    write_operation_log(db, user_id=user.id, module="production", action="allocate_production_supply",
                        content=task.task_no, after_data=payload.model_dump(mode="json"))
    db.commit()
    return api_response(msg="已分配预计供应，等待合格正式入库")


@router.post("/tasks")
def combined_task(payload: ProductionTaskCreate, user: User = Depends(planner), db: Session = Depends(get_db)):
    if not payload.demand_ids:
        raise HTTPException(409, "请勾选需要合并安排的需求")
    return create_task(payload, user, db)
