"""Quantity allocations between production work and sales replenishment demands."""
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select

from models import FactoryLot, FulfillmentDemand, Inventory, InventoryDispatchQueue, Product, ProductionSupplyAllocation, ProductionTask, SalesOrder, SalesOrderItem

ZERO = Decimal(0)
OPEN = {"factory_open", "factory_review"}


def lock_product(db, product_id):
    db.scalar(select(Product.id).where(Product.id == product_id).with_for_update())


def rows(db, task_id):
    return list(db.scalars(select(ProductionSupplyAllocation).where(
        ProductionSupplyAllocation.task_id == task_id).order_by(ProductionSupplyAllocation.id).with_for_update()))


def free_quantity(db, task):
    if task.status != "factory_open":
        return ZERO
    received = Decimal((task.ext_json or {}).get("supply_received_applied", "0"))
    promised = sum((max(r.quantity-r.received_quantity, ZERO) for r in rows(db, task.id)
                    if db.get(FulfillmentDemand, r.demand_id).status != "cancelled"), ZERO)
    return max(Decimal(task.planned_quantity) - received - promised, ZERO)


def summary(db):
    """Derived quantities for inventory screens, with no extra balance columns."""
    tasks = list(db.scalars(select(ProductionTask).where(ProductionTask.status.in_(OPEN))))
    promised = {}
    for allocation in db.scalars(select(ProductionSupplyAllocation).join(
        FulfillmentDemand, FulfillmentDemand.id == ProductionSupplyAllocation.demand_id,
    ).where(FulfillmentDemand.status != "cancelled")):
        promised[allocation.task_id] = promised.get(allocation.task_id, ZERO) + max(allocation.quantity-allocation.received_quantity, ZERO)
    result = {}
    for task in tasks:
        pending = max(task.planned_quantity-Decimal((task.ext_json or {}).get("supply_received_applied", "0")), ZERO)
        held = promised.get(task.id, ZERO)
        key = (task.warehouse_id, task.product_id)
        current = result.setdefault(key, {"expected": ZERO, "allocated": ZERO, "free": ZERO})
        current["expected"] += pending
        current["allocated"] += held
        current["free"] += max(pending-held, ZERO) if task.status == "factory_open" else ZERO
    return result


def refresh_demand(db, demand):
    allocations = db.scalars(select(ProductionSupplyAllocation).where(
        ProductionSupplyAllocation.demand_id == demand.id)).all()
    covered, received = ZERO, ZERO
    for allocation in allocations:
        task = db.get(ProductionTask, allocation.task_id)
        covered += allocation.quantity if task.status in OPEN else allocation.received_quantity
        received += allocation.received_quantity
    demand.fulfilled_quantity = covered
    demand.shortage_quantity = max(demand.required_quantity - covered, ZERO)
    if demand.status != "cancelled":
        demand.status = "converted" if not demand.shortage_quantity else "pending"
    demand.process_note = f"预计供应已分配 {covered}，合格正式入库已兑现 {received}，尚需安排 {demand.shortage_quantity}"


def assign(db, task, demand, quantity):
    lock_product(db, task.product_id)
    if demand.product_id != task.product_id or demand.fulfillment_mode != "production" or demand.status == "cancelled":
        raise HTTPException(409, "只能分配产品一致的有效生产补货需求")
    if not demand.required_quantity:
        demand.required_quantity = demand.shortage_quantity
    item = demand.sales_order_item
    queue = db.scalar(select(InventoryDispatchQueue).where(InventoryDispatchQueue.sales_order_id == demand.sales_order_id)) if item else None
    if queue and queue.warehouse_id and queue.warehouse_id != task.warehouse_id:
        raise HTTPException(409, "生产入库仓与销售履约仓不同，请分别安排生产或调拨")
    package_id = (task.ext_json or {}).get("packaging_id")
    if item and item.packaging_config_id and item.packaging_config_id != package_id:
        raise HTTPException(409, "需求包装与生产任务不一致，请分别安排")
    specification = (task.ext_json or {}).get("specification")
    if item and item.display_specification and specification and item.display_specification.strip() != specification.strip():
        raise HTTPException(409, "需求规格与生产任务不一致，请分别安排")
    if quantity <= 0 or quantity > demand.shortage_quantity or quantity > free_quantity(db, task):
        raise HTTPException(409, "分配量超过需求缺口或该任务未分配的预计产量")
    allocation = next((r for r in rows(db, task.id) if r.demand_id == demand.id), None)
    if allocation:
        allocation.quantity += quantity
    else:
        db.add(ProductionSupplyAllocation(task_id=task.id, demand_id=demand.id,
                                          quantity=quantity, received_quantity=0))
    db.flush()
    refresh_demand(db, demand)


def cover_from_existing(db, demand):
    lock_product(db, demand.product_id)
    tasks = db.scalars(select(ProductionTask).where(
        ProductionTask.product_id == demand.product_id, ProductionTask.status == "factory_open",
    ).order_by(ProductionTask.id).with_for_update()).all()
    for task in tasks:
        queue = db.scalar(select(InventoryDispatchQueue).where(InventoryDispatchQueue.sales_order_id == demand.sales_order_id)) if demand.sales_order_item else None
        if queue and queue.warehouse_id and queue.warehouse_id != task.warehouse_id:
            continue
        package_id = (task.ext_json or {}).get("packaging_id")
        if demand.sales_order_item and demand.sales_order_item.packaging_config_id and demand.sales_order_item.packaging_config_id != package_id:
            continue
        specification = (task.ext_json or {}).get("specification")
        if demand.sales_order_item and demand.sales_order_item.display_specification and specification and demand.sales_order_item.display_specification.strip() != specification.strip():
            continue
        take = min(demand.shortage_quantity, free_quantity(db, task))
        if take > 0:
            assign(db, task, demand, take)
        if not demand.shortage_quantity:
            break


def receive_supply(db, task):
    lock_product(db, task.product_id)
    total = sum((lot.quantity-lot.sample_quantity for lot in db.scalars(select(FactoryLot).where(
        FactoryLot.task_id == task.id, FactoryLot.status == "stored"))), ZERO)
    previous = Decimal((task.ext_json or {}).get("supply_received_applied", "0"))
    remaining = max(total-previous, ZERO)
    allocations = rows(db, task.id)
    for allocation in allocations:
        if db.get(FulfillmentDemand, allocation.demand_id).status == "cancelled":
            continue
        take = min(allocation.quantity-allocation.received_quantity, remaining)
        demand = db.get(FulfillmentDemand, allocation.demand_id)
        item = demand.sales_order_item
        unavailable = ZERO
        if take > 0 and item:
            from services.core import ensure_inventory_record
            inventory = ensure_inventory_record(db, warehouse_id=task.warehouse_id, product_id=task.product_id, for_update=True)
            needed = max(item.quantity-item.shipped_quantity-item.reserved_quantity, ZERO)
            reserve = min(take, needed, max(inventory.quantity-inventory.reserved_quantity, ZERO))
            inventory.reserved_quantity += reserve
            item.reserved_quantity += reserve
            unavailable = min(take, needed) - reserve
        allocation.received_quantity += take-unavailable
        remaining -= take
    task.ext_json = {**(task.ext_json or {}), "supply_received_applied": str(total)}
    db.flush()
    for allocation in allocations:
        demand = db.get(FulfillmentDemand, allocation.demand_id)
        previous_gap = demand.shortage_quantity
        refresh_demand(db, demand)
        if demand.status != "cancelled" and demand.shortage_quantity > previous_gap:
            from services.core import create_todo
            create_todo(db, title=f"生产供应不足需补排 {demand.demand_no}",
                        description=demand.process_note, module="production",
                        assigned_user_id=demand.assigned_user_id or task.created_by_id,
                        business_type="fulfillment_demand", business_id=demand.id)


def cover_open_orders(db, task, user):
    """Allocate spare production to confirmed sales before another task is created."""
    from services.core import next_business_no, create_notification
    lock_product(db, task.product_id)
    candidates = db.execute(select(SalesOrderItem, InventoryDispatchQueue).join(
        SalesOrder, SalesOrder.id == SalesOrderItem.sales_order_id,
    ).join(InventoryDispatchQueue, InventoryDispatchQueue.sales_order_id == SalesOrder.id).where(
        SalesOrderItem.product_id == task.product_id, SalesOrder.status == "pending_shipment",
        SalesOrderItem.quantity > SalesOrderItem.shipped_quantity,
    ).order_by(SalesOrderItem.id)).all()
    pools = {}
    for item, queue in candidates:
        if (item.sales_order.ext_json or {}).get("inventory_hold_released"):
            continue
        if free_quantity(db, task) <= 0:
            break
        if queue.warehouse_id and queue.warehouse_id != task.warehouse_id:
            continue
        if item.packaging_config_id and item.packaging_config_id != (task.ext_json or {}).get("packaging_id"):
            continue
        specification = (task.ext_json or {}).get("specification")
        if item.display_specification and specification and item.display_specification.strip() != specification.strip():
            continue
        demand = db.scalars(select(FulfillmentDemand).where(
            FulfillmentDemand.sales_order_item_id == item.id, FulfillmentDemand.status != "cancelled",
        ).order_by(FulfillmentDemand.id.desc()).with_for_update()).first()
        if demand:
            cover_from_existing(db, demand)
            continue
        if queue.warehouse_id not in pools:
            stock = db.scalar(select(Inventory).where(
                Inventory.warehouse_id == queue.warehouse_id, Inventory.product_id == item.product_id,
                Inventory.material_id.is_(None), Inventory.packaging_config_id.is_(None)).with_for_update())
            pools[queue.warehouse_id] = max(stock.quantity-stock.reserved_quantity, ZERO) if stock else ZERO
        remaining = max(item.quantity-item.shipped_quantity-item.reserved_quantity, ZERO)
        physical = min(remaining, pools[queue.warehouse_id])
        pools[queue.warehouse_id] -= physical
        gap = remaining-physical
        if gap <= 0:
            continue
        demand = FulfillmentDemand(
            demand_no=next_business_no(db, "BH"), sales_order_id=item.sales_order_id,
            sales_order_item_id=item.id, product_id=item.product_id, fulfillment_mode="production",
            required_quantity=gap, shortage_quantity=gap, fulfilled_quantity=0,
            created_by_id=user.id, status="pending", process_note="系统核对在产供应时建立的需求分配记录",
        )
        db.add(demand)
        db.flush()
        cover_from_existing(db, demand)
        create_notification(db, title="销售需求已核对在产供应", content=f"{demand.demand_no} 已安排 {demand.fulfilled_quantity}，尚需安排 {demand.shortage_quantity}",
                            module="production", recipient_user_ids=[user.id], created_by_id=user.id)
