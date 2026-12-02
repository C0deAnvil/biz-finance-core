from decimal import Decimal as D
import pytest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from models import (Base, BOM, BOMItem, FactoryLot, FulfillmentDemand, InventoryDispatchQueue,
                    Material, Product, ProductionSupplyAllocation, ProductionTask, Role, SalesOrder,
                    SalesOrderItem, User, Warehouse)
from schemas.production import ProductionTaskCreate
from services.production_service import create_task
from services.production_supply import cover_open_orders, free_quantity, receive_supply, summary


@pytest.mark.parametrize("second_demand_exists", [False, True, "late"])
def test_one_task_covers_two_orders_and_reopens_actual_shortfall(second_demand_exists):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False) as db:
        role = Role(code="production", name="生产", home_route="/")
        user = User(username="lead", full_name="负责人", hashed_password="unused", role=role)
        warehouse = Warehouse(code="WH-RM", name="工厂", warehouse_type="raw")
        product = Product(product_code="P", name="成品", fulfillment_mode="production")
        material = Material(material_code="M", name="原料")
        db.add_all([user, warehouse, product, material])
        db.flush()
        bom = BOM(product_id=product.id)
        db.add(bom)
        db.flush()
        db.add(BOMItem(bom_id=bom.id, material_id=material.id, standard_quantity=1))
        items = []
        for number, quantity in [("XS1", 10), ("XS2", 8)]:
            order = SalesOrder(order_no=number, sales_user_id=user.id, operator_user_id=user.id,
                               consignee="客户", consignee_phone="0", delivery_address="地址",
                               payment_type="cash", status="draft" if number == "XS2" and second_demand_exists == "late" else "pending_shipment")
            db.add(order)
            db.flush()
            item = SalesOrderItem(sales_order_id=order.id, product_id=product.id, quantity=quantity,
                                  unit_price=1, total_amount=quantity)
            db.add_all([item, InventoryDispatchQueue(sales_order_id=order.id, warehouse_id=warehouse.id)])
            items.append(item)
        db.flush()
        demand1 = FulfillmentDemand(demand_no="D1", sales_order_id=items[0].sales_order_id,
                                   sales_order_item_id=items[0].id, product_id=product.id,
                                   fulfillment_mode="production", required_quantity=10, shortage_quantity=10)
        db.add(demand1)
        if second_demand_exists is True:
            db.add(FulfillmentDemand(demand_no="D2", sales_order_id=items[1].sales_order_id,
                                    sales_order_item_id=items[1].id, product_id=product.id,
                                    fulfillment_mode="production", required_quantity=8, shortage_quantity=8))
        db.commit()
        selected_ids = list(db.scalars(select(FulfillmentDemand.id))) if second_demand_exists is True else []
        task_id = create_task(ProductionTaskCreate(product_id=product.id, planned_quantity=20,
                              fulfillment_demand_id=None if second_demand_exists is True else demand1.id,
                              demand_ids=selected_ids, worker_id=user.id, workshop="一车间"), user, db)["data"]["id"]
        task = db.get(ProductionTask, task_id)
        if second_demand_exists == "late":
            assert db.scalar(select(FulfillmentDemand).where(FulfillmentDemand.sales_order_item_id == items[1].id)) is None
            items[1].sales_order.status = "pending_shipment"
            db.flush()
            cover_open_orders(db, task, user)
        demand2 = db.scalar(select(FulfillmentDemand).where(FulfillmentDemand.sales_order_item_id == items[1].id))
        assert demand2 is not None
        assert demand1.fulfilled_quantity == 10 and demand2.fulfilled_quantity == 8
        assert demand2.shortage_quantity == 0
        assert free_quantity(db, task) == 2
        assert summary(db)[(warehouse.id, product.id)] == {"expected": 20, "allocated": 18, "free": 2}
        cover_open_orders(db, task, user)
        assert len(list(db.scalars(select(ProductionSupplyAllocation)))) == 2
        db.add(FactoryLot(task_id=task.id, batch_no="LOT", quality_task_id=1, receipt_attachment_id=1,
                          received_by=user.id, quantity=15, sample_quantity=0, material_cost=15, sources=[],
                          location="成品区", staging_location="待检区", status="stored"))
        db.flush()
        from services.core import apply_inventory_change
        apply_inventory_change(db, warehouse_id=warehouse.id, product_id=product.id, quantity=D(15),
                               unit_cost=D(1), batch_no="LOT", transaction_type="production_finished_inbound")
        receive_supply(db, task)
        links = list(db.scalars(select(ProductionSupplyAllocation).order_by(ProductionSupplyAllocation.id)))
        assert [link.received_quantity for link in links] == [10, 5]
        assert [item.reserved_quantity for item in items] == [10, 5]
        receive_supply(db, task)
        assert [item.reserved_quantity for item in items] == [10, 5]
        assert summary(db)[(warehouse.id, product.id)] == {"expected": 5, "allocated": 3, "free": 2}
        task.status = "completed"
        receive_supply(db, task)
        assert demand1.shortage_quantity == 0
        assert demand2.shortage_quantity == 3 and demand2.status == "pending"
