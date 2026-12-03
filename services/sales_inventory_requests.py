"""Inventory inbox entries for sales shipments; sales shipment remains authoritative."""
from decimal import Decimal
from sqlalchemy import select,or_
from models import InventoryDispatchQueue, InventoryOperationRequest, InventoryTransaction, SalesOrder
from services.core import complete_todos, next_business_no
from services.time_utils import now_local


def sync_one(db,order,queue):
    pending=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=="sales_dispatch",
        InventoryOperationRequest.source_id==queue.id,InventoryOperationRequest.status=="pending").with_for_update())
    ready=order.status=="pending_shipment" and queue.placement_status=="hidden" and not order.finance_edit_pending and not (order.ext_json or {}).get("inventory_hold_released")
    if not ready:
        if pending:
            pending.status="cancelled"
            complete_todos(db,business_type="inventory_operation_request",business_id=pending.id)
        return
    from services.sales_batches import allocations
    items=[]
    for item in order.items:
        for batch in allocations(db,item.id,queue.warehouse_id):
            remaining=batch.quantity-batch.shipped_quantity
            if remaining>0:
                items.append({"product_id":item.product_id,"sales_order_item_id":item.id,
                              "batch_no":batch.batch_no,"quantity":str(remaining)})
    if not items:
        return
    if pending:
        pending.original_items_json=items
        return
    from services.workflow import _ensure_inventory_operation_todos
    from services.production_service import _inventory_user_ids_for_warehouse
    row=InventoryOperationRequest(request_no=next_business_no(db,"CK"),operation_type="outbound",request_category="sales_shipment",source_module="sales",
        source_type="sales_dispatch",source_id=queue.id,source_no=order.order_no,warehouse_id=queue.warehouse_id,
        requested_by_id=order.operator_user_id,original_items_json=items,status="pending",remark="按已置货批次核对实际发货，允许分批发货。")
    db.add(row);db.flush()
    _ensure_inventory_operation_todos(db,request=row,user_ids=_inventory_user_ids_for_warehouse(db,queue.warehouse_id),
        title=f"待按批次发货 {order.order_no}",description="请在库存作业请求核对置货批次和实际出库数量。")


def repair(db):
    for old in db.scalars(select(InventoryOperationRequest).where(InventoryOperationRequest.request_category=="sales_shipment",
        InventoryOperationRequest.source_type!="sales_dispatch",InventoryOperationRequest.status.in_(["pending","processing"]))):
        old.status="cancelled"
        old.handled_remark="已切换到按置货批次核对发货，请使用新的销售发货作业。"
        complete_todos(db,business_type="inventory_operation_request",business_id=old.id)
    for queue in db.scalars(select(InventoryDispatchQueue).join(SalesOrder).where(or_(SalesOrder.status=="pending_shipment",
        InventoryDispatchQueue.id.in_(select(InventoryOperationRequest.source_id).where(InventoryOperationRequest.source_type=="sales_dispatch",
            InventoryOperationRequest.status=="pending")))).order_by(InventoryDispatchQueue.id).with_for_update()):
        order=db.get(SalesOrder,queue.sales_order_id)
        if order and queue.warehouse_id:
            sync_one(db,order,queue)


def record_shipment(db,order,queue,user,after_id):
    db.flush()
    transactions=list(db.scalars(select(InventoryTransaction).where(InventoryTransaction.related_type=="sales_order",
        InventoryTransaction.related_id==order.id,InventoryTransaction.warehouse_id==queue.warehouse_id,
        InventoryTransaction.id>after_id,InventoryTransaction.transaction_type.in_(["sales_outbound","sales_packaging_outbound"])).order_by(InventoryTransaction.id)))
    items=[{"product_id":tx.product_id,"packaging_config_id":tx.packaging_config_id,
        "sales_order_item_id":tx.sales_order_item_id,"batch_no":tx.batch_no,"quantity":str(-tx.quantity),
        "transaction_id":tx.id} for tx in transactions]
    row=db.scalar(select(InventoryOperationRequest).where(InventoryOperationRequest.source_type=="sales_dispatch",
        InventoryOperationRequest.source_id==queue.id,InventoryOperationRequest.status=="pending").with_for_update())
    if not row:
        row=InventoryOperationRequest(request_no=next_business_no(db,"CK"),operation_type="outbound",request_category="sales_shipment",
            source_module="sales",source_type="sales_dispatch",source_id=queue.id,source_no=order.order_no,
            warehouse_id=queue.warehouse_id,requested_by_id=order.operator_user_id,original_items_json=items)
        db.add(row);db.flush()
    row.status,row.handled_by_id,row.completed_at="completed",user.id,now_local()
    row.handled_items_json=items
    complete_todos(db,business_type="inventory_operation_request",business_id=row.id)
    db.flush()  # Do not let the next pending query reuse this just-completed row.
    sync_one(db,order,queue)
