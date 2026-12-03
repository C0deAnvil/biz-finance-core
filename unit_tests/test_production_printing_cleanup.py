from datetime import timedelta
from decimal import Decimal as D
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import Request, HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from models import (Base,Role,User,Warehouse,Product,Material,ProductionTask,ProductionMaterialUsage,
                    PlacementPrintAgent,PlacementPrintJob,Inventory,InventoryTransaction,InventoryOperationRequest)
from services.production_printing import enqueue,render_task_pdf
from services.production_runs import ensure_run
from services import legacy_production_cleanup as cleanup
from services.time_utils import now_local
from api.routers import printing, factory


def setup_db():
    engine=create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db=Session(engine,autoflush=False)
    user=User(username="admin",full_name="生产负责人",hashed_password="unused",role=Role(code="system_admin",name="管理员",home_route="/"))
    wh=Warehouse(code="WH-RM",name="工厂仓",warehouse_type="raw")
    product=Product(product_code="P",name="结晶尿素",unit="kg",specification="优级品标准")
    material=Material(material_code="M",name="尿素原料",unit="kg")
    db.add_all([user,wh,product,material]);db.flush()
    meta=dict(factory_flow=True,worker_id=user.id,worker="执行工人",workshop="结晶车间白班",unit="kg",packaging="25kg编织袋",specification=product.specification,limits={str(material.id):["900","1100"]})
    task=ProductionTask(task_no="SC-TEST",source_type="manual",product_id=product.id,planned_quantity=1000,
        status="factory_open",created_by_id=user.id,warehouse_id=wh.id,ext_json=meta,notes="保持清洁，按实际重量核对。")
    db.add(task);db.flush()
    db.add(ProductionMaterialUsage(production_task_id=task.id,material_id=material.id,planned_quantity=1000,requested_quantity=0))
    db.commit()
    return db,user,wh,product,material,task


def request():
    return Request({"type":"http","method":"POST","path":"/api/printing/agent/jobs/claim",
        "headers":[],"client":("127.0.0.1",1234)})


def test_durable_print_job_is_opt_in_leased_and_confirmed():
    db,user,wh,product,material,task=setup_db()
    with db:
        job=enqueue(db,task)
        assert enqueue(db,task).id==job.id
        agent=PlacementPrintAgent(name="生产打印机",token_hash=sha256(b"token").hexdigest(),created_by_id=user.id,
                                  created_at=now_local()-timedelta(days=1))
        db.add(agent);db.commit()
        assert printing.claim_job(printing.JobClaim(),request(),"token",db)["data"] is None
        payload=printing.JobClaim(document_kinds=["production"])
        claimed=printing.claim_job(payload,request(),"token",db)["data"]
        assert claimed["production_task_id"]==task.id and claimed["order_id"] is None
        assert printing.claim_job(payload,request(),"token",db)["data"] is None
        pdf=printing.agent_job_pdf(job.id,request(),"token",claimed["lease_token"],db)
        assert pdf.body.startswith(b"%PDF")
        printing.complete_job(job.id,printing.JobResult(lease_token=claimed["lease_token"],success=True,verification="spooler_completed"),request(),"token",db)
        assert job.status=="printed" and job.printed_at
        assert printing.claim_job(payload,request(),"token",db)["data"] is None
        printing.queue_production_print(task.id,user,db)
        assert job.status=="pending"
        printing.mark_production_printed(task.id,user,db)
        assert job.status=="manual_printed"
        assert printing.claim_job(payload,request(),"token",db)["data"] is None
        db.delete(job);db.commit()
        printing._sync_new_jobs(db,agent)
        assert db.scalar(select(PlacementPrintJob).where(PlacementPrintJob.production_task_id==task.id)) is None


def test_task_pdf_worker_actions_and_daily_record_are_available_without_customer_fields(monkeypatch):
    db,user,wh,product,material,task=setup_db()
    with db:
        run=ensure_run(db,task)
        assert ensure_run(db,task).id==run.id
        rows=factory.list_tasks(db,user)["data"]
        assert rows[0]["rights"]["worker"]
        assert factory.detail(task.id,db,user)["data"]["materials"][0]["id"]==material.id
        from services import production_printing
        rendered=[]
        original=production_printing._p
        def capture(value,*args,**kwargs):
            rendered.append(str(value))
            return original(value,*args,**kwargs)
        monkeypatch.setattr(production_printing,"_p",capture)
        content=render_task_pdf(task)
        Path("tmp").mkdir(exist_ok=True)
        Path("tmp/production-task-preview.pdf").write_bytes(content)
        text=" ".join(rendered)
        assert "生产任务单" in text and "执行工人" in text and "领料参考" in text
        assert "客户" not in text and "销售金额" not in text and "成本" not in text
        assert content.startswith(b"%PDF")
        stranger=User(username="stranger",full_name="其他工人",hashed_password="unused",role=Role(code="production",name="生产",home_route="/"))
        db.add(stranger);db.commit()
        with pytest.raises(HTTPException) as error:
            printing.production_task_pdf(task.id,stranger,db)
        assert error.value.status_code==403


def test_cleanup_only_deletes_empty_old_tasks_and_keeps_inventory_history():
    db,user,wh,product,material,new=setup_db()
    with db:
        old=ProductionTask(task_no="OLD-EMPTY",source_type="manual",product_id=product.id,planned_quantity=1,status="pending_material",created_by_id=user.id,warehouse_id=wh.id)
        linked=ProductionTask(task_no="OLD-LINKED",source_type="manual",product_id=product.id,planned_quantity=1,status="material_issued",created_by_id=user.id,warehouse_id=wh.id)
        db.add_all([old,linked]);db.flush()
        operation=InventoryOperationRequest(request_no="REQ",operation_type="outbound",request_category="production_material",source_module="production",source_type="production_task",source_id=linked.id,warehouse_id=wh.id,status="completed",requested_by_id=user.id,original_items_json=[])
        db.add(operation);db.commit()
        rows=cleanup.plan(db,cleanup.candidates(db))
        assert {r['task'].id:r['action'] for r in rows}=={old.id:'delete',linked.id:'archive'}
        old_id=old.id
        cleanup.apply(db,rows,user,"test-backup.json");db.commit()
        assert db.get(ProductionTask,old_id) is None
        assert linked.status=="legacy_archived" and operation.status=="completed"
        assert new.status=="factory_open" and new.ext_json['factory_flow']
        assert cleanup.candidates(db)==[]
