from decimal import Decimal as D

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from models import Base, InventoryTransaction, Product, SalesOrder, SalesOrderItem, Warehouse
from services.core import apply_inventory_change
from services import sales_batches


def test_multiple_batches_are_reserved_shipped_and_released():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False) as db:
        warehouse = Warehouse(code="W", name="仓库", warehouse_type="finished")
        product = Product(product_code="P", name="产品")
        db.add_all([warehouse, product])
        db.flush()
        for number in ("B1", "B2"):
            apply_inventory_change(db, warehouse_id=warehouse.id, product_id=product.id,
                                   quantity=D(10), unit_cost=D(2), batch_no=number,
                                   transaction_type="purchase_inbound")
        items = []
        for index in range(2):
            order = SalesOrder(order_no=f"S{index}", sales_user_id=1, operator_user_id=1,
                               consignee="客户", consignee_phone="0", delivery_address="厂区", payment_type="cash")
            db.add(order)
            db.flush()
            item = SalesOrderItem(sales_order_id=order.id, product_id=product.id, quantity=12,
                                  unit_price=3, total_amount=36, placed_quantity=12)
            db.add(item)
            items.append(item)
        db.commit()
        first, second = items
        sales_batches.place(db, first, warehouse.id, D(12))
        picks = sales_batches.allocations(db, first.id, warehouse.id)
        assert [(p.batch_no, p.quantity) for p in picks] == [("B1", 10), ("B2", 2)]
        assert sales_batches.choices(db, warehouse.id, product.id)[1]["quantity"] == 8
        with pytest.raises(HTTPException):
            with db.begin_nested():
                sales_batches.place(db, second, warehouse.id, D(9))
        with pytest.raises(HTTPException):
            apply_inventory_change(db, warehouse_id=warehouse.id, product_id=product.id,
                                   quantity=D(-1), batch_no="B1", transaction_type="manual_outbound")
        sales_batches.ship(db, first, warehouse.id, D(11), 1,
                           requested=[{"batch_no": "B1", "quantity": 10}, {"batch_no": "B2", "quantity": 1}])
        first.placed_quantity = 1
        first.shipped_quantity = 11
        db.flush()
        txs = list(db.scalars(select(InventoryTransaction).where(InventoryTransaction.related_type == "sales_order")))
        assert [(tx.batch_no, tx.quantity) for tx in txs] == [("B1", -10), ("B2", -1)]
        assert sum(tx.total_cost for tx in txs) == -22
        sales_batches.release(db, first.sales_order)
        assert first.placed_quantity == 0
        assert sales_batches.reserved(db, warehouse.id, product.id, "B2") == 0
        sales_batches.place(db, second, warehouse.id, D(9))
        with pytest.raises(HTTPException):
            with db.begin_nested():
                sales_batches.ship(db, first, warehouse.id, D(1), 1, batch_no="B2")


def test_placement_and_shipment_entry_points_retry_and_partial_ship(monkeypatch):
    from types import SimpleNamespace
    from api.routers.inventory import queues
    from models import InventoryDispatchQueue
    from schemas.sales import PlacementActionRequest, SalesShipmentRequest

    monkeypatch.setattr(queues, "warehouse_in_scope", lambda *args: True)
    monkeypatch.setattr(queues, "_placement_blocked_reason", lambda *args: None)
    monkeypatch.setattr(queues, "shipment_blocked_conditions", lambda *args: [])
    monkeypatch.setattr(queues, "sync_sales_order_process_status", lambda *args, **kwargs: {})
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False) as db:
        warehouse = Warehouse(code="W", name="仓库", warehouse_type="finished")
        product = Product(product_code="P", name="成品")
        db.add_all([warehouse, product])
        db.flush()
        for number in ("B1", "B2"):
            apply_inventory_change(db, warehouse_id=warehouse.id, product_id=product.id, quantity=D(5),
                                   batch_no=number, unit_cost=D(2), transaction_type="purchase_inbound")
        order = SalesOrder(order_no="S", sales_user_id=1, operator_user_id=1, consignee="客户",
                           consignee_phone="0", delivery_address="厂区", payment_type="cash", status="pending_shipment")
        db.add(order)
        db.flush()
        item = SalesOrderItem(sales_order_id=order.id, product_id=product.id, quantity=8, unit_price=3, total_amount=24)
        queue = InventoryDispatchQueue(sales_order_id=order.id, warehouse_id=warehouse.id)
        db.add_all([item, queue])
        db.commit()
        user = SimpleNamespace(id=1)
        placement = PlacementActionRequest(action="placed", idempotency_key="placement1",
                    items=[{"sales_order_item_id": item.id, "placed_quantity": 8,
                            "batches": [{"batch_no": "B1", "quantity": 5}, {"batch_no": "B2", "quantity": 3}]}])
        queues.mark_placement(queue.id, placement, user, db)
        queues.mark_placement(queue.id, placement, user, db)
        assert item.placed_quantity == 8
        assert len(sales_batches.allocations(db, item.id, warehouse.id)) == 2
        shipment = SalesShipmentRequest(idempotency_key="shipment1", items=[
            {"sales_order_item_id": item.id, "shipped_quantity": 6,
             "batches": [{"batch_no": "B1", "quantity": 5}, {"batch_no": "B2", "quantity": 1}]}])
        queues.mark_shipment(queue.id, shipment, user, db)
        queues.mark_shipment(queue.id, shipment, user, db)
        assert item.shipped_quantity == 6 and item.placed_quantity == 2
        from models import InventoryOperationRequest
        completed=list(db.scalars(select(InventoryOperationRequest).where(
            InventoryOperationRequest.source_type=='sales_dispatch',InventoryOperationRequest.status=='completed')))
        assert len(completed)==1
        assert [(b['batch_no'],D(b['quantity'])) for b in completed[0].handled_items_json if b.get('product_id')]==[('B1',5),('B2',1)]
        assert sum(D(str(b['quantity'])) for b in completed[0].original_items_json)==8
        pending=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=='sales_dispatch',InventoryOperationRequest.status=='pending'))
        assert pending and sum(D(str(b['quantity'])) for b in pending.original_items_json)==2
        assert item.reserved_quantity == 2
        queues.release_placement(queue.id, user, db)
        assert item.placed_quantity == 0 and item.shipped_quantity == 6
        assert item.reserved_quantity == 2
        assert sales_batches.reserved(db, warehouse.id, product.id, "B2") == 0
        request = queues.PlacementReleaseRequest(release_stock=True, reason="客户暂缓收货")
        queues.release_placement(queue.id, user, db, request)
        queues.release_placement(queue.id, user, db, request)
        assert item.reserved_quantity == 0
        assert (order.ext_json or {})["inventory_hold_released"] is True
        plan = sales_batches.scan_plan(db, order, warehouse.id, "placement")
        assert plan[0]["batches"] == [{"batch_no": "B2", "quantity": "2.0000"}]
        queues.mark_placement(queue.id, PlacementActionRequest(
            action="placed", items=[{"sales_order_item_id": item.id, "placed_quantity": 2,
                                    "batches": plan[0]["batches"]}]), user, db)
        assert (order.ext_json or {})["inventory_hold_released"] is False
        plan = sales_batches.scan_plan(db, order, warehouse.id, "shipment")
        final = SalesShipmentRequest(idempotency_key="shipment2", items=[
            {"sales_order_item_id": item.id, "shipped_quantity": 2, "batches": plan[0]["batches"]}])
        queues.mark_shipment(queue.id, final, user, db)
        queues.mark_shipment(queue.id, final, user, db)
        assert item.shipped_quantity == 8 and item.placed_quantity == 0
        completed=list(db.scalars(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=='sales_dispatch',InventoryOperationRequest.status=='completed')))
        assert len(completed)==2
        assert sorted(sum(D(b['quantity']) for b in r.handled_items_json if b.get('product_id')) for r in completed)==[2,6]
        historical = SalesOrder(order_no="OLD", sales_user_id=1, operator_user_id=1, consignee="客户",
                                consignee_phone="0", delivery_address="厂区", payment_type="cash",
                                status="pending_shipment")
        db.add(historical)
        db.flush()
        old_item = SalesOrderItem(sales_order_id=historical.id, product_id=product.id, quantity=2,
                                 unit_price=3, total_amount=6, placed_quantity=2, shipped_quantity=1)
        db.add_all([old_item, InventoryDispatchQueue(sales_order_id=historical.id, warehouse_id=warehouse.id)])
        db.commit()
        available = sales_batches.choices(db, warehouse.id, product.id)
        assert available[0]["quantity"] == 1
        assert old_item.placed_quantity == 1
        assert sales_batches.allocations(db, old_item.id, warehouse.id)[0].quantity == 1
