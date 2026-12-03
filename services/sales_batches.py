"""Physical batch reservations. Callers lock the warehouse stock before mutation."""
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select

from models import FactoryLot, ProductionTask, InventoryBatch, InventoryDispatchQueue, SalesBatchAllocation, SalesOrder, SalesOrderItem
from services.core import apply_inventory_change, ensure_inventory_record

ZERO = Decimal(0)


def allocations(db, item_id, warehouse_id):
    return list(db.scalars(select(SalesBatchAllocation).where(
        SalesBatchAllocation.sales_order_item_id == item_id,
        SalesBatchAllocation.warehouse_id == warehouse_id,
        SalesBatchAllocation.released.is_(False),
    ).order_by(SalesBatchAllocation.id).with_for_update().execution_options(populate_existing=True)))


def reserved(db, warehouse_id, product_id, batch_no):
    rows = db.execute(select(
        SalesBatchAllocation.quantity, SalesBatchAllocation.shipped_quantity,
    ).join(SalesOrderItem, SalesOrderItem.id == SalesBatchAllocation.sales_order_item_id).where(
        SalesBatchAllocation.warehouse_id == warehouse_id,
        SalesOrderItem.product_id == product_id,
        SalesBatchAllocation.batch_no == batch_no,
        SalesBatchAllocation.released.is_(False),
    ).with_for_update()).all()
    return sum((quantity - shipped for quantity, shipped in rows), ZERO)


def choices(db, warehouse_id, product_id):
    stock = ensure_inventory_record(db, warehouse_id=warehouse_id, product_id=product_id, for_update=True)
    batches = list(db.scalars(select(InventoryBatch).where(
        InventoryBatch.warehouse_id == warehouse_id, InventoryBatch.product_id == product_id,
        InventoryBatch.quantity > 0,
    ).order_by(InventoryBatch.id).with_for_update()))
    result = [
        {"batch_no": batch.batch_no, "quantity": max(batch.quantity - reserved(db, warehouse_id, product_id, batch.batch_no), ZERO),
         "grade": batch.quality_grade}
        for batch in batches
    ]
    lots = {lot.batch_no: (lot, ext or {}, wh) for lot, ext, wh in db.execute(
        select(FactoryLot, ProductionTask.ext_json, ProductionTask.warehouse_id).join(ProductionTask).where(
            ProductionTask.product_id == product_id,
            FactoryLot.batch_no.in_([b.batch_no for b in batches])))} if batches else {}
    for batch, row in zip(batches, result):
        meta = batch.detail_json or {}
        lot, task_meta, wh = lots.get(batch.batch_no, (None, {}, None))
        row.update(location=meta.get("location", lot.location if lot and wh == warehouse_id else ""),
                   packaging=task_meta.get("packaging") or meta.get("packaging"),
                   production_date=meta.get("production_date") or (lot.created_at.date().isoformat() if lot else None))
    unbatched = stock.quantity - sum((batch.quantity for batch in batches), ZERO)
    if unbatched > 0:
        result.append({"batch_no": None, "quantity": max(unbatched - reserved(db, warehouse_id, product_id, None), ZERO), "grade": None})
    # Upgrade already placed documents before new orders take their physical stock.
    # The keeper sees and confirms this proposed assignment on the shipment screen.
    historical = db.scalars(select(SalesOrderItem).join(SalesOrder).join(
        InventoryDispatchQueue, InventoryDispatchQueue.sales_order_id == SalesOrder.id,
    ).where(
        SalesOrderItem.product_id == product_id, SalesOrder.status == "pending_shipment",
        InventoryDispatchQueue.warehouse_id == warehouse_id,
        SalesOrderItem.placed_quantity > 0,
        ~select(SalesBatchAllocation.id).where(
            SalesBatchAllocation.sales_order_item_id == SalesOrderItem.id,
        ).exists(),
    ).order_by(SalesOrderItem.id)).all()
    for item in historical:
        remaining = min(item.placed_quantity, max(item.quantity - item.shipped_quantity, ZERO))
        item.placed_quantity = remaining
        for row in result:
            take = min(row["quantity"], remaining)
            if take > 0:
                db.add(SalesBatchAllocation(sales_order_item_id=item.id, warehouse_id=warehouse_id,
                                           batch_no=row["batch_no"], quantity=take, shipped_quantity=0, released=False))
                row["quantity"] -= take
                remaining -= take
        if remaining:
            raise HTTPException(409, "历史已置货单的批次数量不足，请先核对库存与置货记录")
    db.flush()
    return result


def place(db, item, warehouse_id, quantity, requested=None):
    options = choices(db, warehouse_id, item.product_id)
    available = {row["batch_no"]: row["quantity"] for row in options}
    if requested:
        picks = [(row.batch_no, row.quantity) for row in requested]
        if sum((qty for _, qty in picks), ZERO) != quantity:
            raise HTTPException(409, "批次置货数量合计必须等于本次置货数量")
    else:
        remaining = quantity
        picks = []
        for row in options:
            take = min(row["quantity"], remaining)
            if take > 0:
                picks.append((row["batch_no"], take))
                remaining -= take
        if remaining:
            raise HTTPException(409, "可置货批次不足，部分库存已被其他订单锁定")
    for number, qty in picks:
        if qty > available.get(number, ZERO):
            raise HTTPException(409, "批次可置货数量不足，请刷新后核对")
        available[number] -= qty
        db.add(SalesBatchAllocation(sales_order_item_id=item.id, warehouse_id=warehouse_id,
                                   batch_no=number, quantity=qty, shipped_quantity=0, released=False))
    db.flush()


def ship(db, item, warehouse_id, quantity, user_id, requested=None, batch_no=None):
    choices(db, warehouse_id, item.product_id)
    rows = allocations(db, item.id, warehouse_id)
    outstanding = sum((row.quantity - row.shipped_quantity for row in rows), ZERO)
    # Older placed documents acquire batch reservations before their first shipment.
    if outstanding < quantity:
        legacy = max(Decimal(item.placed_quantity or 0) - outstanding, ZERO)
        if legacy < quantity - outstanding:
            raise HTTPException(409, "本次发货超过该订单已置货数量")
        place(db, item, warehouse_id, legacy)
        rows = allocations(db, item.id, warehouse_id)
    if requested:
        picks = [(p["batch_no"], Decimal(p["quantity"])) for p in requested]
    elif batch_no:
        picks = [(batch_no, quantity)]
    else:
        remaining = quantity
        picks = []
        for row in rows:
            take = min(row.quantity - row.shipped_quantity, remaining)
            if take > 0:
                picks.append((row.batch_no, take))
                remaining -= take
    if sum((qty for _, qty in picks), ZERO) != quantity:
        raise HTTPException(409, "发货批次数量合计与本次发货数量不一致")
    for number, qty in picks:
        remaining = qty
        for row in rows:
            if row.batch_no != number:
                continue
            take = min(row.quantity - row.shipped_quantity, remaining)
            if take > 0:
                row.shipped_quantity += take
                remaining -= take
        if remaining:
            raise HTTPException(409, "本次批号或数量超出该订单锁定的置货批次")
        db.flush()
        apply_inventory_change(
            db, warehouse_id=warehouse_id, product_id=item.product_id, quantity=-qty,
            batch_no=number, transaction_type="sales_outbound", related_type="sales_order",
            related_id=item.sales_order_id, sales_order_item_id=item.id, created_by_id=user_id,
        )


def release(db, order):
    ids = [item.id for item in order.items]
    for row in db.scalars(select(SalesBatchAllocation).where(
        SalesBatchAllocation.sales_order_item_id.in_(ids),
        SalesBatchAllocation.released.is_(False),
    ).with_for_update()):
        row.released = True
    for item in order.items:
        item.placed_quantity = ZERO
    db.flush()


def trim_to_order_reservation(db, item, warehouse_id):
    """Reduce batch locks when an approved inventory exception releases product stock."""
    rows = allocations(db, item.id, warehouse_id)
    remaining = sum((row.quantity-row.shipped_quantity for row in rows), ZERO)
    excess = max(remaining-Decimal(item.reserved_quantity or 0), ZERO)
    for row in reversed(rows):
        take = min(row.quantity-row.shipped_quantity, excess)
        row.quantity -= take
        excess -= take
        if row.quantity == row.shipped_quantity:
            row.released = True
    placed = sum((row.quantity-row.shipped_quantity for row in rows if not row.released), ZERO) if rows else Decimal(item.placed_quantity or 0)
    item.placed_quantity = min(placed, Decimal(item.reserved_quantity or 0))
    db.flush()


def scan_plan(db, order, warehouse_id, action):
    result = []
    options_by_product = {}
    for item in order.items:
        quantity = max(item.quantity - item.shipped_quantity, ZERO)
        if action == "placement":
            quantity = max(quantity - item.placed_quantity, ZERO)
        if not quantity:
            continue
        if action == "shipment":
            choices(db, warehouse_id, item.product_id)
        rows = allocations(db, item.id, warehouse_id) if action == "shipment" else []
        if rows:
            options = [{"batch_no": r.batch_no, "quantity": r.quantity-r.shipped_quantity} for r in rows]
        else:
            if item.product_id not in options_by_product:
                options_by_product[item.product_id] = choices(db, warehouse_id, item.product_id)
            options = options_by_product[item.product_id]
        remaining = quantity
        picks = []
        for row in options:
            take = min(row["quantity"], remaining)
            if take > 0:
                picks.append({"batch_no": row["batch_no"], "quantity": str(take)})
                row["quantity"] -= take
                remaining -= take
        if remaining:
            raise HTTPException(409, "可用或已锁定批次数量不足，请到置货页面核对")
        result.append({"sales_order_item_id": item.id, "product": item.product.name,
                       "quantity": str(quantity), "batches": picks})
    return result
