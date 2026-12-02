from decimal import Decimal as D
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from models import (Base, Inventory, InventoryDispatchQueue, PackagingConfig, Product, SalesOrder,
                    SalesOrderItem, Warehouse)
from services.core import apply_inventory_change
from services.sales_batches import place, reserved
from services.sales_service._common import release_order_reservation
from services.reservation_audit import report, reconcile


def test_release_uses_order_warehouse_and_reconcile_preserves_other_orders():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False) as db:
        standard = Warehouse(code="WH-FG", name="默认仓", warehouse_type="finished")
        actual = Warehouse(code="ACTUAL", name="实际发货仓", warehouse_type="raw")
        product = Product(product_code="P", name="产品")
        package = PackagingConfig(entity_type="global", entity_id=0, packaging_name="袋", kg_per_bag=1)
        db.add_all([standard, actual, product, package])
        db.flush()
        stock, _ = apply_inventory_change(db, warehouse_id=actual.id, product_id=product.id, quantity=D(20),
                                         batch_no="B", transaction_type="purchase_inbound", unit_cost=D(1))
        package_stock, _ = apply_inventory_change(db, warehouse_id=actual.id, packaging_config_id=package.id,
                                                 quantity=D(10), transaction_type="purchase_inbound", unit_cost=D(1))
        orders, items = [], []
        for index, quantity in enumerate([5, 2]):
            order = SalesOrder(order_no=f"S{index}", sales_user_id=1, operator_user_id=1, consignee="客户",
                               consignee_phone="0", delivery_address="厂区", payment_type="cash", status="pending_shipment")
            db.add(order)
            db.flush()
            item = SalesOrderItem(sales_order_id=order.id, product_id=product.id, quantity=quantity,
                                  unit_price=1, total_amount=quantity, reserved_quantity=quantity,
                                  packaging_config_id=package.id, packaging_reserved_quantity=quantity,
                                  placed_quantity=0)
            db.add_all([item, InventoryDispatchQueue(sales_order_id=order.id, warehouse_id=actual.id)])
            db.flush()
            place(db, item, actual.id, D(quantity))
            item.placed_quantity = quantity
            db.flush()
            orders.append(order)
            items.append(item)
        stock.reserved_quantity = 7
        package_stock.reserved_quantity = 7
        db.commit()
        orders[0].status = "rejected"
        release_order_reservation(db, order=orders[0])
        release_order_reservation(db, order=orders[0])
        assert stock.reserved_quantity == package_stock.reserved_quantity == 2
        assert items[0].placed_quantity == items[0].reserved_quantity == items[0].packaging_reserved_quantity == 0
        assert reserved(db, actual.id, product.id, "B") == 2
        stock.reserved_quantity = 9  # Simulate a historical orphaned aggregate hold.
        db.flush()
        assert report(db, stock)["difference"] == 7
        assert reconcile(db, stock)["difference"] == 0
        assert stock.quantity == 20 and stock.reserved_quantity == 2
        assert items[1].reserved_quantity == items[1].placed_quantity == 2
        assert reserved(db, actual.id, product.id, "B") == 2
