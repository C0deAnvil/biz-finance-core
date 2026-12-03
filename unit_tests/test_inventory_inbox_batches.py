from decimal import Decimal as D
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session
from models import (Base,Role,User,Warehouse,Product,Inventory,InventoryBatch,InventoryOperationRequest,
    InventoryTransaction,StockTransfer,FactoryMaterialTicket,ProductionTask,BOM,BOMItem,Material)
from services.core import apply_inventory_change
from services.stock_transfer_workflow import create_transfer_operation,batch_lines
from services.workflow import complete_inventory_operation_request
from schemas.inventory import InventoryOperationHandleRequest
from api.routers.inventory import stocks


def test_multi_batch_transfer_preserves_identity_quantity_cost_and_location(monkeypatch):
    engine=create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine,autoflush=False) as db:
        user=User(username='keeper',full_name='库管',hashed_password='unused',role=Role(code='inventory',name='库存',home_route='/'),data_scope='all')
        product=Product(product_code='P',name='产品',unit='kg')
        db.add_all([user,product]);db.flush()
        source=Warehouse(code='S',name='源仓',warehouse_type='finished',manager_user_id=user.id)
        target=Warehouse(code='T',name='目标仓',warehouse_type='finished',manager_user_id=user.id)
        db.add_all([source,target]);db.flush()
        for number,qty,cost in [('B1',6,2),('B2',4,3)]:
            apply_inventory_change(db,warehouse_id=source.id,product_id=product.id,quantity=D(qty),unit_cost=D(cost),batch_no=number,transaction_type='purchase_inbound')
            batch=db.scalar(select(InventoryBatch).where(InventoryBatch.batch_no==number))
            batch.quality_grade='优级品';batch.detail_json={'worker_no':'000','production_date':'2026-12-03','location':'源仓A排'}
        transfer=StockTransfer(transfer_no='YK1',source_warehouse_id=source.id,target_warehouse_id=target.id,
            product_id=product.id,quantity=5,created_by_id=user.id,status='pending_outbound')
        db.add(transfer);db.flush()
        out=create_transfer_operation(db,transfer,'outbound',user.id)
        db.commit()
        payload=InventoryOperationHandleRequest(items=[{'product_id':product.id,'batch_no':'B1','quantity':3},
            {'product_id':product.id,'batch_no':'B2','quantity':2}],adjust_reason='按实际批次移库')
        complete_inventory_operation_request(out.id,payload,user,db)
        assert transfer.status=='pending_inbound' and transfer.quantity==5
        assert [(b['batch_no'],D(str(b['quantity']))) for b in batch_lines(db,transfer.id)]==[('B1',3),('B2',2)]
        incoming=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.request_category=='stock_transfer_inbound'))
        with pytest.raises(HTTPException) as error:
            complete_inventory_operation_request(incoming.id,InventoryOperationHandleRequest(items=[{'product_id':product.id,'batch_no':'B1','quantity':5}],adjust_reason='错误合并'),user,db)
        assert error.value.status_code==409
        payload=InventoryOperationHandleRequest(items=[{'product_id':product.id,'batch_no':'B2','quantity':2,'location':'目标仓B排'},
            {'product_id':product.id,'batch_no':'B1','quantity':3,'location':'目标仓A排'}],adjust_reason='核对批次')
        complete_inventory_operation_request(incoming.id,payload,user,db)
        assert transfer.status=='completed'
        outgoing=list(db.scalars(select(InventoryTransaction).where(InventoryTransaction.transaction_type=='stock_transfer_out')))
        received=list(db.scalars(select(InventoryTransaction).where(InventoryTransaction.transaction_type=='stock_transfer_in')))
        assert {(r.batch_no,r.quantity,r.total_cost) for r in received}=={(r.batch_no,-r.quantity,-r.total_cost) for r in outgoing}
        assert sum(r.total_cost for r in received)==12
        balances=list(db.scalars(select(Inventory).where(Inventory.product_id==product.id)))
        assert sum(r.quantity for r in balances)==10 and sum(r.cost_balance for r in balances)==24
        batches=list(db.scalars(select(InventoryBatch).where(InventoryBatch.warehouse_id==target.id)))
        assert {b.batch_no:b.quantity for b in batches}=={'B1':3,'B2':2}
        assert all(b.quality_grade=='优级品' and b.detail_json['worker_no']=='000' for b in batches)
        assert {b.detail_json['location'] for b in batches}=={'目标仓A排','目标仓B排'}
        ledger=stocks.list_transactions(warehouse_id=source.id,product_id=product.id,material_id=None,packaging_config_id=None,
            item_type=None,direction='outbound',transaction_type='stock_transfer_out',keyword=transfer.transfer_no,
            start_date=None,end_date=None,page=1,page_size=50,current_user=user,db=db)['data']['items']
        assert {r['batch_no'] for r in ledger}=={'B1','B2'} and all(r['related_no']==transfer.transfer_no for r in ledger)
        with pytest.raises(HTTPException):
            complete_inventory_operation_request(incoming.id,payload,user,db)


def test_factory_inbox_approval_withdrawal_rejection_scope_and_idempotent_sync(monkeypatch):
    from api.routers import factory
    from schemas.production import ProductionTaskCreate
    from services.production_service import create_task
    from services import factory_inventory_requests as inbox
    engine=create_engine('sqlite://');Base.metadata.create_all(engine)
    with Session(engine,autoflush=False) as db:
        admin=User(username='admin',full_name='负责人',hashed_password='unused',role=Role(code='system_admin',name='管理员',home_route='/'))
        wh=Warehouse(code='WH-RM',name='工厂仓',warehouse_type='raw')
        product=Product(product_code='P',name='产品',unit='kg')
        material=Material(material_code='M',name='原料',unit='kg')
        db.add_all([admin,wh,product,material]);db.flush()
        bom=BOM(product_id=product.id,version_no='1');db.add(bom);db.flush()
        db.add(BOMItem(bom_id=bom.id,material_id=material.id,standard_quantity=1,min_quantity=D('.9'),max_quantity=D('1.1')))
        db.commit()
        task_id=create_task(ProductionTaskCreate(product_id=product.id,planned_quantity=100,worker_id=admin.id,workshop='车间'),admin,db)['data']['id']
        factory.request(task_id,factory.MaterialRequest(kind='issue',material_id=material.id,quantity=30),db,admin)
        ticket=db.scalar(select(FactoryMaterialTicket))
        row=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=='factory_ticket'))
        assert row.status=='pending' and D(row.original_items_json[0]['quantity'])==30
        before=db.scalar(select(InventoryTransaction.id).limit(1))
        inbox.repair(db);inbox.repair(db)
        assert len(list(db.scalars(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=='factory_ticket'))))==1
        assert db.scalar(select(InventoryTransaction.id).limit(1))==before
        with pytest.raises(HTTPException,match='专用核对'):
            complete_inventory_operation_request(row.id,InventoryOperationHandleRequest(items=[{'material_id':material.id,'quantity':30}]),admin,db)
        inbox.reject(db,row,admin,'本次申请需重新核对')
        assert ticket.status=='rejected' and row.status=='rejected'
        factory.request(task_id,factory.MaterialRequest(kind='issue',material_id=material.id,quantity=20),db,admin)
        second=db.scalar(select(FactoryMaterialTicket).where(FactoryMaterialTicket.id!=ticket.id))
        factory.withdraw(task_id,second.id,db,admin)
        withdrawn=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=='factory_ticket',InventoryOperationRequest.source_id==second.id))
        assert withdrawn.status=='cancelled'
        from services import factory_batches as flow
        supervisor=User(username='supervisor',full_name='主管',hashed_password='unused',role=Role(code='manager',name='主管',home_route='/'))
        stranger=User(username='stranger',full_name='其他工人',hashed_password='unused',role=Role(code='production',name='生产',home_route='/'))
        db.add_all([supervisor,stranger]);db.commit()
        monkeypatch.setattr(flow,'supervisors',lambda *args:[supervisor.id])
        factory.request(task_id,factory.MaterialRequest(kind='issue',material_id=material.id,quantity=120,note='累计超限说明'),db,admin)
        over=db.scalar(select(FactoryMaterialTicket).where(FactoryMaterialTicket.status=='review'))
        over_request=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=='factory_ticket',InventoryOperationRequest.source_id==over.id))
        assert over_request.status=='pending_supervisor_approval'
        factory.review(task_id,over.id,factory.Review(approve=True),db,supervisor)
        assert over_request.status=='pending'
        visible=stocks.list_operation_requests(admin,db)['data']
        matching=next(r for r in visible if r['id']==over_request.id)
        assert matching['factory_task_id']==task_id and matching['request_category_label']=='生产领料出库'
        from api.routers.inventory._common import _can_access_operation_request
        assert not _can_access_operation_request(db,stranger,over_request)
