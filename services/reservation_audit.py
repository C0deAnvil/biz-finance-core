"""Inspect sales-backed stock holds without treating batch holds as extra stock."""
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import or_, select

from models import InventoryDispatchQueue, SalesBatchAllocation, SalesOrder, SalesOrderItem
from services.warehouse_lookup import get_finished_warehouse

ZERO = Decimal(0)
INACTIVE = {"draft", "rejected", "cancelled", "shipped", "completed"}


def order_lines(db, stock, lock=False):
    fallback = get_finished_warehouse(db).id
    query = select(SalesOrderItem, SalesOrder).join(
        SalesOrder, SalesOrder.id == SalesOrderItem.sales_order_id,
    ).outerjoin(InventoryDispatchQueue, InventoryDispatchQueue.sales_order_id == SalesOrder.id).where(
        SalesOrderItem.product_id == stock.product_id,
        or_(SalesOrderItem.reserved_quantity > 0, SalesOrderItem.id.in_(select(
            SalesBatchAllocation.sales_order_item_id,
        ).where(SalesBatchAllocation.warehouse_id == stock.warehouse_id,
                SalesBatchAllocation.released.is_(False),
                SalesBatchAllocation.quantity > SalesBatchAllocation.shipped_quantity))),
        or_(InventoryDispatchQueue.warehouse_id == stock.warehouse_id,
            InventoryDispatchQueue.warehouse_id.is_(None) & (stock.warehouse_id == fallback)),
    ).order_by(SalesOrder.id, SalesOrderItem.id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(db.execute(query))


def effective(item, order):
    if order.status in INACTIVE or (order.ext_json or {}).get("inventory_hold_released"):
        return ZERO
    return min(item.reserved_quantity, max(item.quantity-item.shipped_quantity, ZERO))


def report(db, stock):
    from services.sales_batches import allocations
    rows = order_lines(db, stock)
    expected = sum((effective(item, order) for item, order in rows), ZERO)
    return {
        "stock_reserved": stock.reserved_quantity,
        "expected_reserved": expected,
        "difference": stock.reserved_quantity-expected,
        "orders": [dict(order_no=order.order_no, status=order.status, item_id=item.id,
                        reserved=item.reserved_quantity, effective=effective(item, order),
                        batch_held=sum((r.quantity-r.shipped_quantity for r in allocations(db, item.id, stock.warehouse_id)), ZERO),
                        placed=item.placed_quantity, shipped=item.shipped_quantity)
                   for item, order in rows],
    }


def reconcile(db, stock):
    from services.sales_batches import trim_to_order_reservation
    from services.sales_service._common import release_order_reservation
    rows = order_lines(db, stock, lock=True)
    expected = sum((effective(item, order) for item, order in rows), ZERO)
    if expected > stock.quantity:
        raise HTTPException(409, "有效订单占用超过实有库存，请先核对实物和订单，系统保留原账")
    released_orders = set()
    for item, order in rows:
        if order.status in INACTIVE or (order.ext_json or {}).get("inventory_hold_released"):
            if order.id not in released_orders:
                release_order_reservation(db, order=order)
                released_orders.add(order.id)
        else:
            item.reserved_quantity = effective(item, order)
            db.flush()
            trim_to_order_reservation(db, item, stock.warehouse_id)
    stock.reserved_quantity = expected
    db.flush()
    return report(db, stock)
