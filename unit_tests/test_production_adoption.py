from decimal import Decimal as D
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from models import (Base, BOM, BOMItem, FactoryMaterialTicket, Inventory, InventoryOperationRequest,
                    Material, Product, ProductionMaterialUsage, ProductionTask, Role, User, Warehouse, Attachment, FactoryLot)
from schemas.production import ProductionTaskCreate
from services.core import apply_inventory_change
from services.production_adoption import adopt


def test_adopting_issued_task_preserves_stock_and_report_history():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False) as db:
        user = User(username="worker", full_name="工人", hashed_password="unused",
                    role=Role(code="production", name="生产", home_route="/"))
        warehouse = Warehouse(code="WH-RM", name="工厂仓", warehouse_type="raw")
        product = Product(product_code="P", name="产品")
        material = Material(material_code="M", name="原料")
        db.add_all([user, warehouse, product, material])
        keeper = User(username="keeper", full_name="库管", hashed_password="unused",
                      role=Role(code="inventory", name="库存", home_route="/"))
        inspector = User(username="qc", full_name="质检", hashed_password="unused",
                         role=Role(code="quality", name="质检", home_route="/"))
        db.add_all([keeper, inspector])
        db.flush()
        warehouse.manager_user_id = keeper.id
        warehouse.qc_user_id = inspector.id
        bom = BOM(product_id=product.id)
        db.add(bom)
        db.flush()
        db.add(BOMItem(bom_id=bom.id, material_id=material.id, standard_quantity=1))
        task = ProductionTask(task_no="OLD", product_id=product.id, planned_quantity=10,
                              reported_quantity=3, produced_quantity=3, scrap_quantity=1,
                              created_by_id=user.id, warehouse_id=warehouse.id, status="material_issued")
        db.add(task)
        db.flush()
        usage = ProductionMaterialUsage(production_task_id=task.id, material_id=material.id,
                                        planned_quantity=10, actual_quantity=3, issued_quantity=3)
        request = InventoryOperationRequest(request_no="ISSUE", operation_type="outbound",
                    request_category="production_material_issue", source_module="production",
                    source_type="production_task", source_id=task.id, warehouse_id=warehouse.id,
                    requested_by_id=user.id, status="completed")
        db.add_all([usage, request])
        db.flush()
        apply_inventory_change(db, warehouse_id=warehouse.id, material_id=material.id, quantity=D(10),
                               batch_no="RAW", transaction_type="purchase_inbound", unit_cost=D(2))
        stock, _ = apply_inventory_change(db, warehouse_id=warehouse.id, material_id=material.id,
                    quantity=D(-3), batch_no="RAW", transaction_type="manual_outbound",
                    related_type="inventory_operation_request", related_id=request.id)
        pending = InventoryOperationRequest(request_no="IN", operation_type="inbound",
                    request_category="production_finished_inbound", source_module="production",
                    source_type="production_task", source_id=task.id, warehouse_id=warehouse.id,
                    requested_by_id=user.id, status="pending")
        db.add(pending)
        db.commit()
        payload = ProductionTaskCreate(product_id=product.id, planned_quantity=10, worker_id=user.id,
                                       warehouse_id=warehouse.id, workshop="一车间")
        adopt(db, task.id, payload, user)
        db.commit()
        assert stock.quantity == 7
        assert not db.scalar(select(Inventory).where(Inventory.product_id == product.id))
        assert task.produced_quantity == 0 and task.reported_quantity == 3 and task.scrap_quantity == 0
        assert task.ext_json["legacy_adoption"]["reported_scrap"] == "1.0000"
        ticket = db.scalar(select(FactoryMaterialTicket))
        assert ticket.actual == 3 and ticket.unit_cost == 2 and ticket.batch_no == "RAW"
        assert task.ext_json["legacy_ticket_cost_status"][str(ticket.id)] == "actual"
        assert pending.status == "cancelled" and task.status == "factory_open"
        adopt(db, task.id, payload, user)
        assert len(list(db.scalars(select(FactoryMaterialTicket)))) == 1
        document = Attachment(business_type="factory_receipt", business_id=task.id, attachment_type="核算单",
                              original_name="paper.pdf", stored_name="paper.pdf", relative_path="paper.pdf",
                              uploaded_by_id=keeper.id)
        db.add(document)
        db.commit()
        from api.routers.factory import Receipt
        from services.factory_batches import receive
        receive(db, task, keeper, Receipt(quantity=3, confirmation=3, inputs={ticket.id: D(3)},
                                         location="待检区", attachment_id=document.id))
        db.flush()
        assert stock.quantity == 7 and task.produced_quantity == 3
        lot = db.scalar(select(FactoryLot).where(FactoryLot.task_id == task.id))
        assert lot.material_cost == 6 and lot.sources[0]["cost_status"] == "actual"
        other = ProductionTask(task_no="RECEIVED", product_id=product.id, planned_quantity=10,
                               accepted_quantity=3, created_by_id=user.id, status="ready_for_inbound")
        db.add(other)
        db.flush()
        with pytest.raises(HTTPException, match="实收入库"):
            adopt(db, other.id, payload, user)
