from decimal import Decimal as D
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from api.routers.factory import MaterialRequest, Posting, Receipt, Movement, Review, Disposition
from api.routers import factory
from api.routers.quality import create_inspection
from schemas.quality import InspectionCreate
from schemas.production import ProductionTaskCreate
from services.production_service import create_task
from services.core import apply_inventory_change
from models import (Base, Role, Department, User, Material, BOM, BOMItem, Product, Warehouse,
                    Inventory, QualityTask, ProductionTask, FactoryLot, FactoryMaterialTicket, Attachment)


@pytest.mark.parametrize("disposition", ["scrap", "reinspect", "rework"])
def test_weighed_receipt_release_quarantine_return_and_close(disposition):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False) as db:
        dept = Department(code="P", name="工厂")
        db.add(dept)
        users = {}
        for code in ["production", "inventory", "quality", "manager"]:
            role = Role(code=code, name=code, home_route="/")
            user = User(username=code, full_name=code, hashed_password="unused", role=role, department=dept)
            db.add(user)
            users[code] = user
        db.flush()
        worker, keeper, inspector, manager = users.values()
        wh = Warehouse(code="WH-RM", name="工厂仓", warehouse_type="raw",
                       manager_user_id=keeper.id, qc_user_id=inspector.id)
        product = Product(product_code="p", name="成品", unit="吨")
        mat = Material(material_code="m", name="原料", unit="吨")
        db.add_all([wh, product, mat])
        db.flush()
        bom = BOM(product_id=product.id, version_no="1")
        db.add(bom)
        db.flush()
        db.add(BOMItem(bom_id=bom.id, material_id=mat.id, standard_quantity=D(1),
                       min_quantity=D("0.9"), max_quantity=D("1.1")))
        apply_inventory_change(db, warehouse_id=wh.id, material_id=mat.id, quantity=D(15), unit_cost=D(20),
                               transaction_type="purchase_inbound", batch_no="RAW-A")
        db.commit()
        task_id = create_task(ProductionTaskCreate(product_id=product.id, planned_quantity=3,
                              worker_id=worker.id, workshop="一车间"), worker, db)["data"]["id"]

        def attachment(business, ident, owner):
            doc = Attachment(business_type=business, business_id=ident, attachment_type="凭证",
                             original_name="scan.pdf", relative_path="scan.pdf",
                             stored_name=f"{business}-{ident}-{owner.id}", uploaded_by_id=owner.id)
            db.add(doc)
            db.commit()
            return doc.id

        def apply(kind, quantity, source=None):
            factory.request(task_id, MaterialRequest(kind=kind, material_id=mat.id, quantity=quantity,
                            source_id=source, note="现场核算"), db, worker)
            return db.scalar(select(FactoryMaterialTicket).order_by(FactoryMaterialTicket.id.desc()))

        def post(ticket, qty):
            factory.post_ticket(task_id, ticket.id, Posting(quantity=qty, batch_no="RAW-A", note="按现场实际需求出库",
                                attachment_id=attachment("factory_ticket", ticket.id, keeper)), db, keeper)

        assert factory.list_tasks(db, worker, search="成品")["data"][0]["id"] == task_id
        first = apply("issue", 2)
        assert first.status == "pending"
        assert db.scalar(select(Inventory).where(Inventory.material_id==mat.id)).quantity==15
        with pytest.raises(HTTPException) as denied:
            factory.post_ticket(task_id,first.id,Posting(quantity='2',batch_no='RAW-A',attachment_id=0),db,worker)
        assert denied.value.status_code==403 and first.status=='pending'
        post(first, "2")
        assert db.scalar(select(Inventory).where(Inventory.material_id==mat.id)).quantity==13
        assert first.consumed==0
        with pytest.raises(HTTPException):
            factory.post_ticket(task_id,first.id,Posting(quantity='2',batch_no='RAW-A',attachment_id=0),db,keeper)
        assert db.scalar(select(Inventory).where(Inventory.material_id==mat.id)).quantity==13
        second = apply("issue", "1.5")
        assert second.status == "review"
        assert factory.list_tasks(db, manager, approvals=True)["data"][0]["id"] == task_id
        factory.review(task_id, second.id, Review(approve=True), db, manager)
        assert db.scalar(select(Inventory).where(Inventory.material_id==mat.id)).quantity==13
        post(second, ".6")
        assert second.requested==D('1.5') and second.actual==D('.6') and second.keeper_id==keeper.id
        assert db.scalar(select(Inventory).where(Inventory.material_id==mat.id)).quantity==D('12.4')
        post(apply("return", ".2", second.id), ".2")
        task=db.get(ProductionTask,task_id)
        assert task.usages[0].approved_quantity==D('2.6') and task.usages[0].actual_quantity==D('2.4')
        slip = attachment("factory_receipt", task_id, keeper)
        receipt = Receipt(quantity="2.4", confirmation="2.5", location="待检东",
                          attachment_id=slip, inputs={first.id: "2", second.id: ".4"})
        with pytest.raises(HTTPException, match="两次"):
            factory.receive(task_id, receipt, db, keeper)
        receipt.confirmation = D("2.4")
        if disposition == "rework":
            receipt.inputs = {}
            receipt.lot_inputs = [{first.id:D(1)}, {first.id:D(1)}, {second.id:D(".4")}]
        factory.receive(task_id, receipt, db, keeper)
        with pytest.raises(HTTPException, match="已登记"):
            factory.receive(task_id, receipt, db, keeper)
        lots = list(db.scalars(select(FactoryLot).order_by(FactoryLot.id)))
        assert [l.quantity for l in lots] == [1, 1, D(".4")]
        from models import PlacementPrintJob, FactoryProductionRun
        from services.production_runs import records
        assert db.scalar(select(PlacementPrintJob).where(PlacementPrintJob.production_task_id==task_id)).status == "pending"
        assert len(set(l.run_id for l in lots)) == 1 and lots[0].run_id
        run = records(db,db.get(ProductionTask,task_id))[0]
        assert run["received"] == D("2.4")
        assert sum(i["consumed"] for i in run["inputs"]) == D("2.4")
        assert len(run["lots"]) == 3
        from models import InventoryOperationRequest
        inbox_receipt=db.scalar(select(InventoryOperationRequest).where(
            InventoryOperationRequest.source_type=="factory_receipt_evidence",
            InventoryOperationRequest.source_id==receipt.attachment_id))
        assert inbox_receipt.status=="completed"
        assert [item["batch_no"] for item in inbox_receipt.handled_items_json]==[l.batch_no for l in lots]
        issue_request=db.scalar(select(InventoryOperationRequest).where(
            InventoryOperationRequest.source_type=="factory_ticket",InventoryOperationRequest.source_id==first.id))
        assert issue_request.status=="completed" and issue_request.handled_items_json[0]["batch_no"]=="RAW-A"
        assert D(issue_request.handled_items_json[0]['warehouse_confirmed_quantity'])==2
        assert issue_request.handled_items_json[0]['warehouse_confirmed_by_id']==keeper.id
        detail=factory.detail(task_id,db,keeper)['data']
        assert detail['materials'][0]['issued']==D('2.6') and detail['materials'][0]['consumed']==D('2.4')
        if disposition == "rework":
            assert [i["ticket"] for i in lots[-1].sources] == [second.id]
        assert db.scalar(select(Inventory).where(Inventory.product_id == product.id)).quantity == 0
        from api.routers.inventory.stocks import stock_batches
        stock_id = db.scalar(select(Inventory.id).where(Inventory.product_id == product.id))
        before_quality = stock_batches(stock_id, keeper, db)["data"]
        assert len(before_quality["staging"]) == 3 and before_quality["quantity"] == 0
        for i, lot in enumerate(lots):
            qc = db.get(QualityTask, lot.quality_task_id)
            grade = ["优级品", "高级品", "不合格品"][i]
            create_inspection(InspectionCreate(quality_task_id=qc.id, inspected_quantity=lot.quantity,
                              sequence_no=1, result_text="检测完成", grade=grade,
                              report_attachment_id=attachment("factory_qc", qc.id, inspector)), inspector, db)
            factory.move(task_id, lot.id, Movement(location="隔离区" if i == 2 else "A排", quantity=lot.quantity), db, keeper)
            with pytest.raises(HTTPException, match="无需移库"):
                factory.move(task_id, lot.id, Movement(location="A排", quantity=lot.quantity), db, keeper)
        stock = db.scalar(select(Inventory).where(Inventory.product_id == product.id))
        assert stock.quantity == 2 and stock.cost_balance == 40
        after_quality = stock_batches(stock.id, keeper, db)["data"]
        assert sum(batch["quantity"] for batch in after_quality["batches"]) == 2
        assert after_quality["staging"][0]["status"] == "不合格区"
        from api.routers.inventory.stocks import stock_batch_record, update_batch_location, BatchLocationUpdate
        archive = stock_batch_record(stock.id, lots[0].batch_no, keeper, db)["data"]
        assert archive["worker_no"] == str(worker.id) and archive["grade"] == "优级品"
        assert len(archive["reports"]) == 1 and len(archive["inspections"]) == 1
        assert archive["receipt_attachment_id"] == lots[0].receipt_attachment_id
        batch_id = next(b["id"] for b in after_quality["batches"] if b["batch_no"] == lots[0].batch_no)
        update_batch_location(stock.id, batch_id, BatchLocationUpdate(location="B排"), keeper, db)
        assert lots[0].location == "B排" and stock.quantity == 2
        from services.factory_inventory_requests import sync_task
        sync_task(db,db.get(ProductionTask,task_id))
        putaway=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=='factory_lot',
            InventoryOperationRequest.source_id==lots[0].id,InventoryOperationRequest.request_category=='factory_putaway'))
        assert putaway.handled_items_json[0]['location']=='A排'
        with pytest.raises(HTTPException, match="批次余量"):
            apply_inventory_change(db, warehouse_id=wh.id, product_id=product.id, quantity=D(-1), transaction_type="sales_outbound")
        factory.dispose(task_id, lots[-1].id, Disposition(decision=disposition, reason="检验不合格"), db, manager)
        if disposition != "scrap":
            tail = lots[-1]
            if disposition == "rework":
                factory.rework_receipt(task_id, tail.id, factory.ReworkReceipt(quantity=".39", confirmation=".39",
                    location="待检区", attachment_id=attachment("factory_rework", tail.id, keeper)), db, keeper)
                successor = db.scalar(select(FactoryLot).where(FactoryLot.parent_lot_id == tail.id))
                assert successor.batch_no != tail.batch_no
                run=records(db,db.get(ProductionTask,task_id))[0]
                assert sum(i["consumed"] for i in run["inputs"]) == D("2.4")
                assert run["rework_received"] == D(".39")
                tail = successor
            qc = db.get(QualityTask, tail.quality_task_id)
            create_inspection(InspectionCreate(quality_task_id=qc.id, inspected_quantity=tail.quantity,
                sequence_no=1, result_text="复核通过", grade="合格品", sample_consumption_qty=".01",
                report_attachment_id=attachment("factory_qc", qc.id, inspector)), inspector, db)
            factory.move(task_id, tail.id, Movement(location="B排", quantity=tail.quantity-D(".01")), db, keeper)
        from models import Customer, SalesOrder
        customer = Customer(code="customer", name="批次追溯客户", contact_name="采购", phone="0", address="厂区")
        sale = SalesOrder(order_no="SALE-1", customer=customer, sales_user_id=worker.id, operator_user_id=worker.id,
                          consignee="采购", consignee_phone="0", delivery_address="厂区", payment_type="cash")
        db.add(sale)
        db.flush()
        apply_inventory_change(db, warehouse_id=wh.id, product_id=product.id, quantity=D("-0.8"),
                               transaction_type="sales_outbound", batch_no=lots[0].batch_no,
                               related_type="sales_order", related_id=sale.id)
        factory.close(task_id, Review(approve=True, note="当天实际产量较低"), db, worker)
        task = db.get(ProductionTask, task_id)
        assert task.status == "factory_review"
        factory.close(task_id, Review(approve=True), db, manager)
        assert task.status == "completed" and task.produced_quantity == D("2.4")
        assert task.scrap_quantity == {"scrap":D(".4"), "reinspect":0, "rework":D(".01")}[disposition]
        assert factory.detail(task_id, db, worker)["data"]["lots"][0]["movements"][-1]["customer"] is None
        traced = factory.detail(task_id, db, manager)["data"]["lots"][0]
        assert traced["sources"][0]["batch"] == "RAW-A"
        assert traced["movements"][-1]["customer"] == customer.name
        assert traced["movements"][-1]["document"] == sale.order_no
        assert factory.list_tasks(db, worker, search="RAW-A", closed=True)["data"][0]["id"] == task_id


def test_routine_generation_and_one_off_conversion_keep_worker_and_bom_snapshot():
    from datetime import date
    from models import ProductionPlan, ProductionPlanRun
    from schemas.production import ProductionPlanCreate, PlanTaskSettings
    from services.production_service import create_plan, convert_plan_to_task, generate_routine_tasks_for_date

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False) as db:
        role = Role(code="production", name="生产", home_route="/")
        lead = User(username="lead", full_name="负责人", hashed_password="unused", role=role)
        worker = User(username="worker", full_name="工人", hashed_password="unused", role=role)
        product = Product(product_code="p", name="产品", unit="kg", specification="规格1")
        raw = Material(material_code="m", name="原料")
        db.add_all([lead, worker, product, raw, Warehouse(code="WH-RM", name="工厂", warehouse_type="raw")])
        db.flush()
        bom = BOM(product_id=product.id, version_no="2")
        db.add(bom)
        db.flush()
        item = BOMItem(bom_id=bom.id, material_id=raw.id, standard_quantity=D(1), max_quantity=D("1.25"))
        db.add(item)
        db.commit()
        template = ProductionPlanCreate(product_id=product.id, plan_mode="routine", assigned_user_id=worker.id,
                                        line_name="车间一", planned_quantity=100, routine_weekdays=[0, 2])
        create_plan(template, lead, db)
        monday = date(2026, 11, 30)
        assert len(generate_routine_tasks_for_date(db, None, monday)) == 1
        assert generate_routine_tasks_for_date(db, None, monday) == []
        assert generate_routine_tasks_for_date(db, None, date(2026, 12, 1)) == []
        run = db.scalar(select(ProductionPlanRun))
        task = db.get(ProductionTask, run.production_task_id)
        assert task.created_by_id == lead.id and task.ext_json["worker_id"] == worker.id
        assert task.usages[0].requested_quantity == 0
        item.max_quantity = D(2)
        db.commit()
        assert D(task.ext_json["limits"][str(raw.id)][1]) == 125
        plan_id = create_plan(ProductionPlanCreate(product_id=product.id, plan_mode="routine"), lead, db)["data"]["id"]
        result = convert_plan_to_task(plan_id, lead, db, PlanTaskSettings(worker_id=worker.id, planned_quantity=20, workshop="车间二"))
        assert db.get(ProductionPlan, plan_id).converted_task_id == result["data"]["production_task_id"]
        with pytest.raises(HTTPException, match="已转"):
            convert_plan_to_task(plan_id, lead, db)
