from datetime import date
from decimal import Decimal as D

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from models import (Base, Inventory, InventoryBatch, InventoryTransaction,
                    Product, Role, SalesBatchAllocation, SalesOrder, SalesOrderItem, User, Warehouse)
from services.core import apply_inventory_change
from services.inventory_batch_details import batch_record, convert_opening_products
from services import sales_batches


def setup_db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = Session(engine, autoflush=False)
    role = Role(code="system_admin", name="管理员", home_route="/")
    admin = User(username="admin", full_name="管理员", hashed_password="unused", role=role)
    warehouse = Warehouse(code="W", name="成品库", warehouse_type="finished")
    product = Product(product_code="P", name="产品", unit="kg", specification="原规格")
    db.add_all([admin, warehouse, product])
    db.flush()
    apply_inventory_change(db, warehouse_id=warehouse.id, product_id=product.id, quantity=D(2300),
                           unit_cost=D(2), transaction_type="opening_inbound")
    stock = db.scalar(select(Inventory))
    db.commit()
    return db, admin, warehouse, product, stock


def test_conversion_preserves_totals_costs_locks_and_shipping_history():
    db, admin, wh, product, stock = setup_db()
    with db:
        order = SalesOrder(order_no="S", sales_user_id=admin.id, operator_user_id=admin.id,
            consignee="客户", consignee_phone="0", delivery_address="厂区", payment_type="cash",
            status="pending_shipment")
        db.add(order)
        db.flush()
        item = SalesOrderItem(sales_order_id=order.id, product_id=product.id, quantity=1600,
            unit_price=3, total_amount=4800, placed_quantity=1500, shipped_quantity=100,
            reserved_quantity=1500)
        db.add(item)
        db.flush()
        hold = SalesBatchAllocation(sales_order_item_id=item.id, warehouse_id=wh.id, batch_no=None,
            quantity=D(1600), shipped_quantity=D(100), released=False)
        db.add(hold)
        stock.reserved_quantity=D(1500)
        db.commit()
        transactions_before = len(list(db.scalars(select(InventoryTransaction))))
        summary = convert_opening_products(db, date(2026,12,3), admin.id)
        db.commit()
        batches = list(db.scalars(select(InventoryBatch).order_by(InventoryBatch.id)))
        assert summary[0]["batches"] == 3
        assert [b.quantity for b in batches] == [1000,1000,300]
        assert all(b.batch_no.startswith("20261203000") for b in batches)
        assert stock.quantity == 2300 and stock.reserved_quantity == 1500
        assert stock.cost_balance == 4600 and stock.avg_unit_cost == 2
        assert item.placed_quantity == 1500 and item.shipped_quantity == 100
        assert hold.released and hold.quantity == hold.shipped_quantity == 100
        assert sum(a.quantity-a.shipped_quantity for a in sales_batches.allocations(db,item.id,wh.id)) == 1500
        assert len(list(db.scalars(select(InventoryTransaction)))) == transactions_before
        assert convert_opening_products(db, date(2026,12,3), admin.id) == []
        db.commit()
        assert len(list(db.scalars(select(InventoryBatch)))) == 3
        detail = batch_record(db,stock,batch=batches[0],include_history=True)
        assert detail["worker_no"] == "000" and detail["assumed"]
        assert detail["grade"] == "未记录" and detail["packaging"] == "历史未记录"
        assert detail["production_date"] == "2026-12-03"
        sales_batches.ship(db,item,wh.id,D(100),admin.id,
            requested=[{"batch_no":batches[0].batch_no,"quantity":100}])
        item.placed_quantity-=100
        item.shipped_quantity+=100
        db.flush()
        assert stock.quantity == 2200 and batches[0].quantity == 900
        assert batch_record(db,stock,batch=batches[0],include_history=True)["last_outbound_at"]


def test_conversion_rolls_back_if_unbatched_holds_exceed_stock():
    db, admin, wh, product, stock = setup_db()
    with db:
        order = SalesOrder(order_no="S", sales_user_id=admin.id, operator_user_id=admin.id,
            consignee="客户", consignee_phone="0", delivery_address="厂区", payment_type="cash")
        db.add(order)
        db.flush()
        item = SalesOrderItem(sales_order_id=order.id, product_id=product.id, quantity=3000,
            unit_price=3, total_amount=9000)
        db.add(item)
        db.flush()
        db.add(SalesBatchAllocation(sales_order_item_id=item.id, warehouse_id=wh.id,
            quantity=3000, shipped_quantity=0, released=False))
        db.commit()
        with pytest.raises(HTTPException, match=""):
            convert_opening_products(db, date(2026,12,3), admin.id)
        db.rollback()
        assert not list(db.scalars(select(InventoryBatch)))
        assert stock.quantity == 2300


def test_location_is_scoped_logged_and_not_a_stock_movement(monkeypatch):
    from api.routers.inventory import stocks
    db, admin, wh, product, stock = setup_db()
    with db:
        convert_opening_products(db, date(2026,12,3), admin.id)
        db.commit()
        batch = db.scalar(select(InventoryBatch))
        monkeypatch.setattr(stocks,"warehouse_in_scope", lambda *args: False)
        with pytest.raises(HTTPException) as error:
            stocks.update_batch_location(stock.id,batch.id,stocks.BatchLocationUpdate(location="A区"),admin,db)
        assert error.value.status_code == 403
        monkeypatch.setattr(stocks,"warehouse_in_scope", lambda *args: True)
        stocks.update_batch_location(stock.id,batch.id,stocks.BatchLocationUpdate(location="A区"),admin,db)
        assert batch.detail_json["location"] == "A区"
        assert stock.quantity == 2300 and stock.cost_balance == 4600
        assert stocks.stock_batch_record(stock.id,batch.batch_no,admin,db)["data"]["location"] == "A区"


@pytest.mark.parametrize("unit,expected", [("1公斤",1),("1kg",1),("1瓶=2公斤",2),
    ("1公斤=2瓶",1),("吨",1000),("1克",D(".001")),("1升",None),("1袋",None)])
def test_legacy_explicit_unit_weights(unit,expected):
    from services.production_units import weight_per_unit
    assert weight_per_unit(unit) == expected


def test_opening_batches_use_explicit_weight_and_round_without_quantity_loss():
    db, admin, wh, product, stock = setup_db()
    with db:
        product.unit="1瓶=3公斤"
        db.commit()
        convert_opening_products(db,date(2026,12,3),admin.id)
        db.commit()
        batches=list(db.scalars(select(InventoryBatch)))
        assert len(batches)==7 and sum(b.quantity for b in batches)==stock.quantity
        assert all(b.quantity*3<=1000 for b in batches)
