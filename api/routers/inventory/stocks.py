from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from database import get_db
from dependencies import get_current_user, require_roles
from models import (
    Customer,
    FulfillmentDemand,
    Inventory,
    InventoryDispatchQueue,
    InventoryOperationRequest,
    InventoryTransaction,
    InventoryCostAdjustment,
    Material,
    Product,
    ProductionMaterialUsage,
    ProductionTask,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    Role,
    OperationLog,
    PackagingConfig,
    ReceivableRecord,
    order_type_style,
    SalesOrderItem,
    SalesOrder,
    SalesReturn,
    StockTransfer,
    StockTakeItem,
    StockTakeTask,
    TodoItem,
    User,
    Warehouse,
)
from responses import api_response
from schemas.inventory import InventoryManualOperationCreateRequest, InventoryOperationApprovalRequest, InventoryOperationHandleRequest, InventoryOperationRejectRequest, StockTakeCreate, StockTakeSubmit, StockTransferCreateRequest, TransferQualityRequest
from schemas.production import FulfillmentDemandManualCreateRequest, SalesOrderReplenishmentCreateRequest
from schemas.sales import PlacementActionRequest, QueueActionRequest, SalesShipmentRequest
from services.core import apply_inventory_change, complete_todos, create_notification, create_todo, next_business_no, sync_low_stock_alerts, write_operation_log
from services.replenishment_service import create_manual_fulfillment_demand, ensure_fulfillment_demand_routing, resolve_demand_progress
from services.display import clean_display_text, inventory_request_category_label, status_label, transaction_type_label
from services.display import payment_type_label
from services.organization import get_inventory_scope_warehouse_ids, user_in_scope, warehouse_in_scope
from services.workflow import (
    approve_inventory_operation_request,
    complete_inventory_operation_request,
    create_inventory_operation_request,
    normalize_inventory_operation_request_approval,
)
from services.stock_transfer_workflow import repair_pending_transfer_jobs
from services.time_utils import now_local
from services.warehouse_lookup import get_finished_warehouse, get_raw_warehouse
from services.document_status import sync_sales_order_process_status
from services.inventory_availability import material_production_commitments, purchase_in_transit_map, stock_key

from api.routers.inventory._common import _apply_stock_take_submission, _assigned_operation_request_ids, _can_access_operation_request, _operation_source_detail, _scoped_warehouse_ids, _serialize_stock, _serialize_stock_take_item, _serialize_stock_take_task, _serialize_stock_take_template_item, _serialize_transaction





router = APIRouter(prefix="/inventory", tags=["inventory"])


def factory_task_id(db,row):
    from services.factory_inventory_requests import SOURCES,context
    if row.source_type not in SOURCES:
        return None
    task,_,_=context(db,row)
    return task.id if task else None


@router.get("/stocks/{stock_id}/batches")
def stock_batches(stock_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db), include_empty: bool = False):
    from models import FactoryLot, InventoryBatch
    from services.inventory_batch_details import batch_record
    stock = db.get(Inventory, stock_id)
    if stock is None:
        raise HTTPException(404, "库存记录不存在")
    if not warehouse_in_scope(db, current_user, stock.warehouse_id):
        raise HTTPException(403, "无权查看该仓库")
    batches = db.scalars(select(InventoryBatch).where(
        InventoryBatch.warehouse_id == stock.warehouse_id,
        InventoryBatch.product_id == stock.product_id,
        InventoryBatch.material_id == stock.material_id,
        InventoryBatch.packaging_config_id == stock.packaging_config_id,
        InventoryBatch.quantity >= 0 if include_empty else InventoryBatch.quantity > 0,
    ).order_by(InventoryBatch.batch_no)).all()
    result = []
    for batch in batches:
        result.append(batch_record(db, stock, batch=batch))
    unbatched = stock.quantity - sum((b.quantity for b in batches), Decimal(0))
    staging = []
    if stock.product_id:
        pending = db.scalars(select(FactoryLot).join(ProductionTask, ProductionTask.id == FactoryLot.task_id).where(
            ProductionTask.product_id == stock.product_id, ProductionTask.warehouse_id == stock.warehouse_id,
            FactoryLot.status.in_(["testing", "putaway", "isolate", "isolated", "reworking"]),
        )).all()
        staging = [batch_record(db, stock, lot=lot) for lot in pending]
    return api_response(data=dict(quantity=stock.quantity, reserved=stock.reserved_quantity,
                                  stock_id=stock.id, product=stock.product.name if stock.product else stock.material.name if stock.material else stock.packaging_config.packaging_name,
                                  unit=stock.product.unit if stock.product else stock.material.unit if stock.material else "个",
                                  unbatched_quantity=max(unbatched, Decimal(0)), batch_difference=min(unbatched, Decimal(0)),
                                  batches=result, staging=staging))


@router.get("/stocks/{stock_id}/batch-record")
def stock_batch_record(stock_id: int, batch_no: str = Query(max_length=80),
                       current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from models import InventoryBatch, FactoryLot
    from services.inventory_batch_details import batch_record
    stock = db.get(Inventory, stock_id)
    if stock is None:
        raise HTTPException(404, "库存记录不存在")
    if not warehouse_in_scope(db, current_user, stock.warehouse_id):
        raise HTTPException(403, "无权查看该仓库")
    batch = db.scalar(select(InventoryBatch).where(
        InventoryBatch.warehouse_id == stock.warehouse_id, InventoryBatch.product_id == stock.product_id,
        InventoryBatch.material_id == stock.material_id, InventoryBatch.packaging_config_id == stock.packaging_config_id,
        InventoryBatch.batch_no == batch_no))
    lot = db.scalar(select(FactoryLot).join(ProductionTask).where(
        ProductionTask.warehouse_id == stock.warehouse_id, ProductionTask.product_id == stock.product_id,
        FactoryLot.batch_no == batch_no)) if stock.product_id else None
    if not batch and not lot:
        raise HTTPException(404, "该仓库没有此批次")
    return api_response(data=batch_record(db, stock, batch=batch, lot=lot, include_history=True))


class BatchLocationUpdate(BaseModel):
    location: str = Field("", max_length=120)


@router.post("/stocks/{stock_id}/batches/{batch_id}/location")
def update_batch_location(stock_id: int, batch_id: int, payload: BatchLocationUpdate,
                          current_user: User = Depends(require_roles("inventory", "inventory_super", "system_admin")),
                          db: Session = Depends(get_db)):
    from models import InventoryBatch, FactoryLot
    stock = db.scalar(select(Inventory).where(Inventory.id == stock_id).with_for_update())
    if not stock:
        raise HTTPException(404, "库存记录不存在")
    if not warehouse_in_scope(db, current_user, stock.warehouse_id):
        raise HTTPException(403, "无权操作该仓库")
    batch = db.scalar(select(InventoryBatch).where(InventoryBatch.id == batch_id,
        InventoryBatch.warehouse_id == stock.warehouse_id, InventoryBatch.product_id == stock.product_id,
        InventoryBatch.material_id == stock.material_id, InventoryBatch.packaging_config_id == stock.packaging_config_id,
    ).with_for_update())
    if not batch:
        raise HTTPException(404, "批次不存在")
    before = (batch.detail_json or {}).get("location")
    location = payload.location.strip()
    if location == "待检区":
        raise HTTPException(409, "正式库存不能登记为待检区，请使用质检或隔离流程")
    batch.detail_json = {**(batch.detail_json or {}), "location": location}
    lot = db.scalar(select(FactoryLot).join(ProductionTask).where(
        FactoryLot.batch_no == batch.batch_no, ProductionTask.product_id == stock.product_id,
        ProductionTask.warehouse_id == stock.warehouse_id).with_for_update()) if stock.product_id else None
    if lot:
        before = lot.location
        lot.location = location
    write_operation_log(db, user_id=current_user.id, module="inventory", action="update_batch_location",
        content=f"{batch.batch_no} 库位调整", before_data={"location": before},
        after_data={"stock_id": stock.id, "batch_id": batch.id, "location": location})
    db.commit()
    return api_response(data={"location": location})


class InventoryCostAdjustmentPayload(BaseModel):
    unit_cost: Decimal = Field(gt=0, max_digits=20, decimal_places=8)
    reason: str = Field(min_length=3, max_length=500)


class ReservationReconcileRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


def reservation_stock(db, current_user, stock_id):
    stock = db.scalar(select(Inventory).where(Inventory.id == stock_id).with_for_update())
    if stock is None or not stock.product_id:
        raise HTTPException(404, "产品库存记录不存在")
    if not warehouse_in_scope(db, current_user, stock.warehouse_id):
        raise HTTPException(403, "无权操作该仓库")
    return stock


@router.get("/stocks/{stock_id}/reservations")
def reservation_detail(stock_id: int, current_user: User = Depends(require_roles("inventory", "system_admin")), db: Session = Depends(get_db)):
    from services.reservation_audit import report
    return api_response(data=report(db, reservation_stock(db, current_user, stock_id)))


@router.post("/stocks/{stock_id}/reservations/reconcile")
def reconcile_reservations(stock_id: int, payload: ReservationReconcileRequest,
                           current_user: User = Depends(require_roles("inventory", "system_admin")), db: Session = Depends(get_db)):
    from services.reservation_audit import report, reconcile
    stock = reservation_stock(db, current_user, stock_id)
    before = report(db, stock)
    after = reconcile(db, stock)
    write_operation_log(db, user_id=current_user.id, module="inventory", action="reconcile_sales_reservations",
                        content=payload.reason, before_data=before, after_data=after)
    db.commit()
    return api_response(data=after, msg="已按有效销售单核对占货")


@router.get("/stocks/{stock_id}/cost-adjustments")
def list_inventory_cost_adjustments(
    stock_id: int,
    current_user: User = Depends(require_roles("finance", "finance_super", "manager", "chairman", "system_admin")),
    db: Session = Depends(get_db),
):
    stock = db.get(Inventory, stock_id)
    if stock is None:
        raise HTTPException(status_code=404, detail="库存记录不存在")
    rows = db.execute(
        select(InventoryCostAdjustment, User)
        .outerjoin(User, User.id == InventoryCostAdjustment.created_by_id)
        .where(InventoryCostAdjustment.inventory_id == stock_id)
        .order_by(InventoryCostAdjustment.created_at.desc(), InventoryCostAdjustment.id.desc())
    ).all()
    return api_response(data=[{
        "id": adjustment.id,
        "quantity": float(adjustment.quantity),
        "old_unit_cost": float(adjustment.old_unit_cost),
        "new_unit_cost": float(adjustment.new_unit_cost),
        "old_cost_balance": float(adjustment.old_cost_balance),
        "new_cost_balance": float(adjustment.new_cost_balance),
        "old_cost_status": adjustment.old_cost_status,
        "new_cost_status": adjustment.new_cost_status,
        "reason": adjustment.reason,
        "created_by_name": (user.full_name or user.username) if user else "系统",
        "created_at": adjustment.created_at.isoformat() if adjustment.created_at else None,
    } for adjustment, user in rows])


@router.post("/stocks/{stock_id}/cost-adjustments")
def adjust_inventory_cost(
    stock_id: int,
    payload: InventoryCostAdjustmentPayload,
    current_user: User = Depends(require_roles("finance", "finance_super", "system_admin")),
    db: Session = Depends(get_db),
):
    stock = db.execute(select(Inventory).where(Inventory.id == stock_id).with_for_update()).scalar_one_or_none()
    if stock is None:
        raise HTTPException(status_code=404, detail="库存记录不存在")
    quantity = Decimal(stock.quantity or 0)
    if quantity <= 0:
        raise HTTPException(status_code=409, detail="零库存无需设置期初成本；首次入库会自动形成移动均价")
    if len(payload.reason.strip()) < 3:
        raise HTTPException(status_code=422, detail="调整原因至少需要三个字")
    unit_cost = Decimal(payload.unit_cost)
    new_balance = (quantity * unit_cost).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    if new_balance == Decimal(stock.cost_balance or 0) and stock.cost_status == "estimated":
        raise HTTPException(status_code=409, detail="成本未发生变化")
    adjustment = InventoryCostAdjustment(
        inventory_id=stock.id,
        quantity=quantity,
        old_unit_cost=stock.avg_unit_cost or 0,
        new_unit_cost=unit_cost,
        old_cost_balance=stock.cost_balance or 0,
        new_cost_balance=new_balance,
        old_cost_status=stock.cost_status or "unpriced",
        new_cost_status="estimated",
        reason=payload.reason.strip(),
        created_by_id=current_user.id,
    )
    db.add(adjustment)
    stock.cost_balance = new_balance
    stock.avg_unit_cost = (new_balance / quantity).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)
    stock.cost_status = "estimated"
    db.flush()
    write_operation_log(
        db, user_id=current_user.id, module="inventory", action="adjust_inventory_cost",
        content=f"调整库存 #{stock.id} 单位成本；原因：{adjustment.reason}",
        before_data={"unit_cost": str(adjustment.old_unit_cost), "cost_balance": str(adjustment.old_cost_balance)},
        after_data={"unit_cost": str(stock.avg_unit_cost), "cost_balance": str(stock.cost_balance)},
    )
    db.commit()
    return api_response(data={"id": adjustment.id, "inventory_id": stock.id, "avg_unit_cost": float(stock.avg_unit_cost), "inventory_amount": float(stock.cost_balance), "cost_status": stock.cost_status, "opening_cost_pending": bool(stock.opening_cost_pending)})


@router.get("/stocks")
def list_stocks(
    page: int | None = Query(default=None, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    warehouse_id: int | None = Query(default=None),
    item_type: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    alert_only: bool = Query(default=False),
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    sync_low_stock_alerts(db)
    db.commit()
    query = (
        select(Inventory)
        .options(joinedload(Inventory.product), joinedload(Inventory.material), joinedload(Inventory.packaging_config), joinedload(Inventory.warehouse))
        .outerjoin(Product, Inventory.product_id == Product.id)
        .outerjoin(Material, Inventory.material_id == Material.id)
        .outerjoin(PackagingConfig, Inventory.packaging_config_id == PackagingConfig.id)
        .join(Warehouse, Inventory.warehouse_id == Warehouse.id)
        .order_by(Inventory.updated_at.desc())
    )
    warehouse_ids = _scoped_warehouse_ids(db, current_user)
    if warehouse_ids is not None:
        query = query.where(Inventory.warehouse_id.in_(warehouse_ids or [-1]))
    if warehouse_id:
        query = query.where(Inventory.warehouse_id == warehouse_id)
    if item_type == "product":
        query = query.where(Inventory.product_id.is_not(None))
    elif item_type == "material":
        query = query.where(Inventory.material_id.is_not(None))
    elif item_type == "packaging":
        query = query.where(Inventory.packaging_config_id.is_not(None))
    if keyword:
        pattern = f"%{keyword.strip()}%"
        query = query.where(or_(Product.name.ilike(pattern), Product.product_code.ilike(pattern), Material.name.ilike(pattern), Material.material_code.ilike(pattern), PackagingConfig.packaging_name.ilike(pattern), Warehouse.name.ilike(pattern), Warehouse.code.ilike(pattern)))
    if alert_only:
        query = query.where(
            or_(
                (Inventory.product_id.is_not(None)) & ((Inventory.quantity - Inventory.reserved_quantity) < Product.safety_stock_qty),
                (Inventory.material_id.is_not(None)) & ((Inventory.quantity - Inventory.reserved_quantity) < Material.safety_stock_qty),
            )
        )
    total = None
    if page is not None:
        total = db.execute(select(func.count()).select_from(query.order_by(None).subquery())).scalar_one()
        query = query.offset((page - 1) * page_size).limit(page_size)
    rows = db.execute(query).scalars().all()
    purchase_in_transit = purchase_in_transit_map(db)
    raw_warehouse_id = get_raw_warehouse(db).id
    production_commitments = material_production_commitments(db)
    synthetic_rows = []
    if page is None:
        scoped_ids = warehouse_ids
        if scoped_ids is None:
            scoped_ids = [row[0] for row in db.execute(select(Warehouse.id)).all()]
        existing_keys = {
            (row.warehouse_id, "product", row.product_id) if row.product_id else (row.warehouse_id, "material", row.material_id)
            for row in rows
        }
        warehouses = db.execute(select(Warehouse).where(Warehouse.id.in_(scoped_ids or [-1]))).scalars().all()
        products = db.execute(select(Product)).scalars().all()
        materials = db.execute(select(Material)).scalars().all()
        for warehouse in warehouses:
            for product in products:
                if (warehouse.id, "product", product.id) in existing_keys:
                    continue
                synthetic_rows.append(
                    {
                        "id": -(warehouse.id * 100000000 + product.id * 10 + 1),
                        "warehouse_id": warehouse.id,
                        "warehouse_code": warehouse.code,
                        "warehouse_name": warehouse.name,
                        "item_id": product.id,
                        "item_type": "product",
                        "item_code": product.product_code,
                        "item_name": product.name,
                        "quantity": 0,
                        "reserved_quantity": 0,
                        "warehouse_reserved_quantity": 0,
                        "production_reserved_quantity": 0,
                        "available_quantity": 0,
                        # 该仓库尚无库存行:实有/占用/退货在途均为 0,补货可用量只剩采购在途
                        "expected_available_quantity": float(purchase_in_transit.get(stock_key(product_id=product.id), 0)),
                        "avg_unit_cost": 0, "inventory_amount": 0, "cost_status": "unpriced",
                        "safety_stock_qty": float(product.safety_stock_qty or 0), "below_safety_stock": Decimal(product.safety_stock_qty or 0) > 0, "updated_at": None,
                    }
                )
            for material in materials:
                if (warehouse.id, "material", material.id) in existing_keys:
                    continue
                synthetic_rows.append(
                    {
                    "id": -(warehouse.id * 100000000 + material.id * 10 + 2),
                    "warehouse_id": warehouse.id,
                    "warehouse_code": warehouse.code,
                    "warehouse_name": warehouse.name,
                    "item_id": material.id,
                    "item_type": "material",
                    "item_code": material.material_code,
                    "item_name": material.name,
                    "quantity": 0,
                    "warehouse_reserved_quantity": 0,
                    "production_reserved_quantity": float(production_commitments.get(material.id, 0)) if warehouse.id == raw_warehouse_id else 0,
                    "reserved_quantity": float(production_commitments.get(material.id, 0)) if warehouse.id == raw_warehouse_id else 0,
                    "available_quantity": -float(production_commitments.get(material.id, 0)) if warehouse.id == raw_warehouse_id else 0,
                    # 同上:无库存行时补货可用量只剩采购在途
                    "expected_available_quantity": float(
                        purchase_in_transit.get(stock_key(material_id=material.id), 0)
                        - (production_commitments.get(material.id, 0) if warehouse.id == raw_warehouse_id else 0)
                    ),
                    "avg_unit_cost": 0,
                    "inventory_amount": 0,
                    "cost_status": "unpriced",
                    "safety_stock_qty": float(material.safety_stock_qty or 0),
                    "below_safety_stock": Decimal(material.safety_stock_qty or 0) > 0,
                    "updated_at": None,
                    }
                )
    items = [
            _serialize_stock(
                row,
                purchase_in_transit=purchase_in_transit,
                production_reserved_quantity=(
                    production_commitments.get(row.material_id, Decimal("0"))
                    if row.material_id and row.warehouse_id == raw_warehouse_id
                    else Decimal("0")
                ),
            )
            for row in rows
        ] + synthetic_rows
    from services.production_supply import summary as production_summary
    expected_production = production_summary(db)
    for item in items:
        production = expected_production.get((item["warehouse_id"], item["item_id"])) if item["item_type"] == "product" else None
        item["production_in_transit"] = float(production["expected"]) if production else 0
        item["production_allocated"] = float(production["allocated"]) if production else 0
        if production:
            item["expected_available_quantity"] += float(production["free"])
    if page is not None:
        items = items[:page_size]
        return api_response(data={"items": items, "pagination": {"page": page, "page_size": page_size, "total": total or len(items)}})
    return api_response(data=items)


@router.get("/transactions")
def list_transactions(
    warehouse_id: int | None = Query(default=None), product_id: int | None = Query(default=None), material_id: int | None = Query(default=None), packaging_config_id: int | None = Query(default=None),
    item_type: str | None = Query(default=None, pattern="^(product|material|packaging)$"),
    direction: str | None = Query(default=None, pattern="^(inbound|outbound)$"),
    transaction_type: str | None = Query(default=None), keyword: str | None = Query(default=None),
    start_date: date | None = Query(default=None), end_date: date | None = Query(default=None),
    page: int | None = Query(default=None, ge=1), page_size: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    from models import FactoryLot,FactoryMaterialTicket
    query = (
        select(InventoryTransaction)
        .outerjoin(Warehouse, InventoryTransaction.warehouse_id == Warehouse.id)
        .outerjoin(Product, InventoryTransaction.product_id == Product.id)
        .outerjoin(Material, InventoryTransaction.material_id == Material.id)
        .outerjoin(PackagingConfig, InventoryTransaction.packaging_config_id == PackagingConfig.id)
        .outerjoin(User, InventoryTransaction.created_by_id == User.id)
        .outerjoin(
            InventoryOperationRequest,
            and_(
                InventoryTransaction.related_type == "inventory_operation_request",
                InventoryTransaction.related_id == InventoryOperationRequest.id,
            ),
        )
        .order_by(InventoryTransaction.created_at.desc(), InventoryTransaction.id.desc())
    )
    warehouse_ids = _scoped_warehouse_ids(db, current_user)
    if warehouse_ids is not None:
        query = query.where(InventoryTransaction.warehouse_id.in_(warehouse_ids or [-1]))
    if warehouse_id:
        query = query.where(InventoryTransaction.warehouse_id == warehouse_id)
    if product_id:
        query = query.where(InventoryTransaction.product_id == product_id)
    if material_id:
        query = query.where(InventoryTransaction.material_id == material_id)
    if packaging_config_id:
        query = query.where(InventoryTransaction.packaging_config_id == packaging_config_id)
    if item_type == "product":
        query = query.where(InventoryTransaction.product_id.is_not(None))
    elif item_type == "material":
        query = query.where(InventoryTransaction.material_id.is_not(None))
    elif item_type == "packaging":
        query = query.where(InventoryTransaction.packaging_config_id.is_not(None))
    if direction == "inbound":
        query = query.where(InventoryTransaction.quantity > 0)
    elif direction == "outbound":
        query = query.where(InventoryTransaction.quantity < 0)
    if transaction_type and transaction_type.strip():
        query = query.where(InventoryTransaction.transaction_type == transaction_type.strip())
    if start_date:
        query = query.where(InventoryTransaction.created_at >= datetime.combine(start_date, datetime.min.time()))
    if end_date:
        query = query.where(InventoryTransaction.created_at <= datetime.combine(end_date, datetime.max.time()))
    if keyword and keyword.strip():
        term = keyword.strip()
        query = query.where(
            or_(
                InventoryTransaction.transaction_no.contains(term, autoescape=True),
                InventoryTransaction.transaction_type.contains(term, autoescape=True),
                InventoryTransaction.batch_no.contains(term, autoescape=True),
                and_(InventoryTransaction.related_type=="sales_order",InventoryTransaction.related_id.in_(select(SalesOrder.id).where(SalesOrder.order_no.contains(term,autoescape=True)))),
                and_(InventoryTransaction.related_type=="factory_ticket",InventoryTransaction.related_id.in_(select(FactoryMaterialTicket.id).join(ProductionTask).where(ProductionTask.task_no.contains(term,autoescape=True)))),
                and_(InventoryTransaction.related_type=="factory_lot",InventoryTransaction.related_id.in_(select(FactoryLot.id).join(ProductionTask).where(ProductionTask.task_no.contains(term,autoescape=True)))),
                Warehouse.name.contains(term, autoescape=True),
                Warehouse.code.contains(term, autoescape=True),
                Product.name.contains(term, autoescape=True),
                Product.product_code.contains(term, autoescape=True),
                Material.name.contains(term, autoescape=True),
                Material.material_code.contains(term, autoescape=True),
                PackagingConfig.packaging_name.contains(term, autoescape=True),
                User.full_name.contains(term, autoescape=True),
                User.username.contains(term, autoescape=True),
                InventoryOperationRequest.request_no.contains(term, autoescape=True),
                InventoryOperationRequest.source_no.contains(term, autoescape=True),
                InventoryOperationRequest.remark.contains(term, autoescape=True),
                InventoryOperationRequest.handled_remark.contains(term, autoescape=True),
                InventoryOperationRequest.adjust_reason.contains(term, autoescape=True),
                InventoryOperationRequest.quantity_difference_remark.contains(term, autoescape=True),
            )
        )
    total = None
    if page is not None:
        total = db.execute(select(func.count()).select_from(query.order_by(None).subquery())).scalar_one()
        query = query.offset((page - 1) * page_size).limit(page_size)
    rows = db.execute(query).scalars().all()
    warehouse_ids = {row.warehouse_id for row in rows if row.warehouse_id}
    product_ids = {row.product_id for row in rows if row.product_id}
    material_ids = {row.material_id for row in rows if row.material_id}
    packaging_ids = {row.packaging_config_id for row in rows if row.packaging_config_id}
    user_ids = {row.created_by_id for row in rows if row.created_by_id}
    operation_request_ids = {
        row.related_id
        for row in rows
        if row.related_type == "inventory_operation_request" and row.related_id
    }
    warehouse_map = {
        row.id: row for row in db.execute(select(Warehouse).where(Warehouse.id.in_(warehouse_ids))).scalars().all()
    } if warehouse_ids else {}
    product_map = {
        row.id: row for row in db.execute(select(Product).where(Product.id.in_(product_ids))).scalars().all()
    } if product_ids else {}
    material_map = {
        row.id: row for row in db.execute(select(Material).where(Material.id.in_(material_ids))).scalars().all()
    } if material_ids else {}
    packaging_map = {
        row.id: row for row in db.execute(select(PackagingConfig).where(PackagingConfig.id.in_(packaging_ids))).scalars().all()
    } if packaging_ids else {}
    user_map = {
        row.id: row for row in db.execute(select(User).where(User.id.in_(user_ids))).scalars().all()
    } if user_ids else {}
    operation_request_map = {
        row.id: row
        for row in db.execute(
            select(InventoryOperationRequest).where(InventoryOperationRequest.id.in_(operation_request_ids))
        ).scalars().all()
    } if operation_request_ids else {}
    items = [
        _serialize_transaction(
            row,
            warehouse_map,
            product_map,
            material_map,
            packaging_map,
            user_map=user_map,
            operation_request_map=operation_request_map,
        )
        for row in rows
    ]
    references={}
    for source,model in [('sales_order',SalesOrder),('factory_ticket',FactoryMaterialTicket),('factory_lot',FactoryLot)]:
        ids={r.related_id for r in rows if r.related_type==source and r.related_id}
        for entity in db.scalars(select(model).where(model.id.in_(ids))) if ids else []:
            references[(source,entity.id)]=entity.order_no if source=='sales_order' else db.get(ProductionTask,entity.task_id).task_no
    for row,item in zip(rows,items):
        if not item['related_no']:
            item['related_no']=references.get((row.related_type,row.related_id))
    if page is not None:
        return api_response(data={"items": items, "pagination": {"page": page, "page_size": page_size, "total": total or 0}})
    return api_response(data=items)


@router.get("/operation-requests")
def list_operation_requests(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    repair_pending_transfer_jobs(db)
    from services.factory_inventory_requests import repair as repair_factory
    repair_factory(db)
    from services.sales_inventory_requests import repair as repair_sales
    repair_sales(db)
    query = select(InventoryOperationRequest).order_by(InventoryOperationRequest.created_at.desc(), InventoryOperationRequest.id.desc())
    warehouse_ids = _scoped_warehouse_ids(db, current_user)
    if warehouse_ids is not None:
        assigned_ids = _assigned_operation_request_ids(db, current_user)
        query = query.where(
            or_(
                InventoryOperationRequest.warehouse_id.in_(warehouse_ids or [-1]),
                InventoryOperationRequest.id.in_(assigned_ids or [-1]),
            )
        )
    rows = db.execute(query).scalars().all()
    rows = [row for row in rows if _can_access_operation_request(db, current_user, row)]
    normalized_any = False
    for row in rows:
        normalized_any = normalize_inventory_operation_request_approval(row, db) or normalized_any
    if normalized_any:
        db.commit()
    product_ids = {
        item.get("product_id")
        for row in rows
        for item in ((row.original_items_json or [])+(row.handled_items_json or []))
        if item.get("product_id")
    }
    material_ids = {
        item.get("material_id")
        for row in rows
        for item in ((row.original_items_json or [])+(row.handled_items_json or []))
        if item.get("material_id")
    }
    packaging_ids = {
        item.get("packaging_config_id")
        for row in rows
        for item in ((row.original_items_json or [])+(row.handled_items_json or []))
        if item.get("packaging_config_id")
    }
    product_map = {
        item.id: item
        for item in db.execute(select(Product).where(Product.id.in_(product_ids))).scalars().all()
    } if product_ids else {}
    material_map = {
        item.id: item
        for item in db.execute(select(Material).where(Material.id.in_(material_ids))).scalars().all()
    } if material_ids else {}
    packaging_map = {
        item.id: item
        for item in db.execute(select(PackagingConfig).where(PackagingConfig.id.in_(packaging_ids))).scalars().all()
    } if packaging_ids else {}

    def item_lines(row: InventoryOperationRequest) -> list[dict]:
        lines: list[dict] = []
        is_sample = row.source_type == "supplier_sample" or row.request_category == "supplier_sample"
        for item in (row.handled_items_json if row.status=="completed" and row.handled_items_json else row.original_items_json) or []:
            product = product_map.get(item.get("product_id"))
            material = material_map.get(item.get("material_id"))
            packaging = packaging_map.get(item.get("packaging_config_id"))
            if product:
                item_type_label = "产品"
                item_name = product.name
            elif material:
                item_type_label = "原料"
                item_name = material.name
            elif packaging:
                item_type_label = "包装"
                item_name = packaging.packaging_name
            else:
                item_type_label = "物品"
                item_name = (
                    item.get("item_name")
                    or item.get("product_name")
                    or item.get("material_name")
                    or item.get("packaging_name")
                    or "未识别物品"
                )
            if is_sample:
                item_type_label = "样品"
            quantity = item.get("quantity")
            if quantity is None:
                quantity = item.get("requested_quantity") or item.get("planned_quantity") or 0
            lines.append({
                "item_type_label": item_type_label,
                "item_name": item_name,
                "quantity": float(Decimal(str(quantity or 0))),
                "batch_no":item.get("batch_no"),
                "quantity_pending":bool(item.get("quantity_pending")),
                "unit":product.unit if product else material.unit if material else "个",
            })
        return lines

    return api_response(
        data=[
            {
                "id": row.id,
                "request_no": row.request_no,
                "operation_type": row.operation_type,
                "request_category": row.request_category,
                "request_category_label": inventory_request_category_label(row.request_category),
                "source_module": row.source_module,
                "source_type": row.source_type,
                "source_id": row.source_id,
                "source_no": row.source_no,
                "warehouse_id": row.warehouse_id,
                "status": row.status,
                "status_label": status_label(row.status),
                "remark": row.remark,
                "handled_remark": row.handled_remark,
                "adjust_reason": row.adjust_reason,
                "quantity_difference_remark": row.quantity_difference_remark,
                "original_items": row.original_items_json or [],
                "handled_items": row.handled_items_json or [],
                "item_lines": item_lines(row),
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "completed_at": row.completed_at.isoformat() if row.completed_at else None,
                "factory_task_id": factory_task_id(db,row),
                "sales_order_id": db.get(InventoryDispatchQueue,row.source_id).sales_order_id if row.source_type=="sales_dispatch" else None,
            }
            for row in rows
        ]
    )


@router.get("/operation-requests/{request_id}")
def get_operation_request_detail(request_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.execute(select(InventoryOperationRequest).where(InventoryOperationRequest.id == request_id)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="库存作业请求不存在")
    if not _can_access_operation_request(db, current_user, row):
        raise HTTPException(status_code=403, detail="仅可查看本仓库范围内的库存作业")
    if normalize_inventory_operation_request_approval(row, db):
        db.commit()
    source_detail = _operation_source_detail(db, row)
    batch_choices=[]
    if row.source_type=='stock_transfer' and row.operation_type=='outbound':
        transfer=db.get(StockTransfer,row.source_id)
        if transfer.product_id:
            from services.sales_batches import choices
            batch_choices=choices(db,row.warehouse_id,transfer.product_id)
        else:
            from models import InventoryBatch
            batches=list(db.scalars(select(InventoryBatch).where(InventoryBatch.warehouse_id==row.warehouse_id,
                InventoryBatch.material_id==transfer.material_id,InventoryBatch.packaging_config_id==transfer.packaging_config_id,
                InventoryBatch.product_id==transfer.product_id,InventoryBatch.quantity>0)))
            batch_choices=[dict(batch_no=b.batch_no,quantity=b.quantity) for b in batches]
            stock=db.scalar(select(Inventory).where(Inventory.warehouse_id==row.warehouse_id,Inventory.product_id==transfer.product_id,
                Inventory.material_id==transfer.material_id,Inventory.packaging_config_id==transfer.packaging_config_id))
            unbatched=stock.quantity-sum((b.quantity for b in batches),Decimal(0)) if stock else Decimal(0)
            if unbatched>0:batch_choices.append(dict(batch_no=None,quantity=unbatched))
    return api_response(
        data={
            "id": row.id,
            "request_no": row.request_no,
            "operation_type": row.operation_type,
            "request_category": row.request_category,
            "request_category_label": inventory_request_category_label(row.request_category),
            "source_module": row.source_module,
            "source_type": row.source_type,
            "source_id": row.source_id,
            "source_no": row.source_no,
            "warehouse_id": row.warehouse_id,
            "status": row.status,
            "status_label": status_label(row.status),
            "remark": row.remark,
            "handled_remark": row.handled_remark,
            "adjust_reason": row.adjust_reason,
            "quantity_difference_remark": row.quantity_difference_remark,
            "original_items": row.original_items_json or [],
            "handled_items": row.handled_items_json or [],
            "source_detail": source_detail,
            "batch_choices":batch_choices,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "completed_at": row.completed_at.isoformat() if row.completed_at else None,
            "factory_task_id": factory_task_id(db,row),
        }
    )


@router.post('/operation-requests/{request_id}/complete')
def complete_operation_request(
    request_id: int,
    payload: InventoryOperationHandleRequest,
    current_user: User = Depends(require_roles("inventory")),
    db: Session = Depends(get_db),
):
    row = db.execute(select(InventoryOperationRequest).where(InventoryOperationRequest.id == request_id)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="库存作业请求不存在")
    if not _can_access_operation_request(db, current_user, row):
        raise HTTPException(status_code=403, detail="仅可处理本仓库范围内的库存作业")
    return complete_inventory_operation_request(request_id, payload, current_user, db)


@router.post("/operation-requests/{request_id}/reject")
def reject_operation_request(
    request_id: int,
    payload: InventoryOperationRejectRequest,
    current_user: User = Depends(require_roles("inventory")),
    db: Session = Depends(get_db),
):
    row = db.execute(select(InventoryOperationRequest).where(InventoryOperationRequest.id == request_id)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="库存作业请求不存在")
    if not _can_access_operation_request(db, current_user, row):
        raise HTTPException(status_code=403, detail="仅可处理本仓库范围内的库存作业")
    from services.factory_inventory_requests import SOURCES,reject as reject_factory
    if row.source_type in SOURCES:
        reject_factory(db,row,current_user,payload.reject_reason)
        write_operation_log(db,user_id=current_user.id,module="inventory",action="reject_factory_request",
                            content=payload.reject_reason,after_data={"request_id":row.id})
        db.commit()
        return api_response(data={"status":row.status})
    if row.source_type=="sales_dispatch":
        raise HTTPException(409,"销售发货请处理订单异常或释放占货，不能直接驳回库存任务")
    if row.status not in {"pending", "processing"}:
        raise HTTPException(status_code=409, detail="当前库存作业状态不允许驳回")
    row.status = "rejected"
    row.handled_by_id = current_user.id
    row.completed_at = now_local()
    row.handled_remark = payload.reject_reason
    if row.source_type == "stock_transfer":
        transfer = db.execute(select(StockTransfer).where(StockTransfer.id == row.source_id).with_for_update()).scalar_one_or_none()
        if transfer:
            transfer.status = "outbound_rejected" if row.operation_type == "outbound" else "inbound_rejected"
            transfer.reject_reason = payload.reject_reason
            create_notification(
                db,
                title=f"移库作业已拒绝 {transfer.transfer_no}",
                content=f"原因：{payload.reject_reason}。{'尚未出库' if row.operation_type == 'outbound' else '货物已出源仓，尚未入目标仓，请人工处理在途实物'}。",
                module="inventory",
                recipient_user_ids=[transfer.created_by_id],
                created_by_id=current_user.id,
                category="warning",
            )
    if row.request_category == "production_material_issue":
        if row.source_type == "production_task":
            task = db.execute(
                select(ProductionTask)
                .options(joinedload(ProductionTask.usages).joinedload(ProductionMaterialUsage.material))
                .where(ProductionTask.id == row.source_id)
            ).unique().scalar_one_or_none()
            if task is not None:
                for usage in task.usages:
                    if Decimal(usage.actual_quantity or 0) > 0:
                        continue
                    usage.inventory_approval_status = "rejected"
                    usage.inventory_approved_by_id = current_user.id
                    usage.inventory_approved_at = now_local()
                    usage.inventory_remark = payload.reject_reason
                    if usage.special_request_status == "pending_approval":
                        usage.special_request_status = "rejected"
                task.status = "pending_material"
                create_notification(
                    db,
                    title="领料申请已拒绝",
                    content=f"生产任务 {task.task_no} 的领料出库申请已拒绝，原因：{payload.reject_reason}",
                    module="production",
                    recipient_user_ids=[task.created_by_id],
                    created_by_id=current_user.id,
                    category="warning",
                )
        elif row.source_type == "production_material_usage":
            usage = db.execute(
                select(ProductionMaterialUsage)
                .options(joinedload(ProductionMaterialUsage.production_task), joinedload(ProductionMaterialUsage.material))
                .where(ProductionMaterialUsage.id == row.source_id)
            ).unique().scalar_one_or_none()
            if usage is not None:
                usage.inventory_approval_status = "rejected"
                usage.inventory_approved_by_id = current_user.id
                usage.inventory_approved_at = now_local()
                usage.inventory_remark = payload.reject_reason
                if usage.special_request_status == "pending_approval":
                    usage.special_request_status = "rejected"
                if usage.production_task is not None:
                    usage.production_task.status = "pending_material"
                    create_notification(
                        db,
                        title="领料申请已拒绝",
                        content=(
                            f"生产任务 {usage.production_task.task_no} 的原料 "
                            f"{usage.material.name if usage.material else usage.material_id} 出库申请已拒绝，原因：{payload.reject_reason}"
                        ),
                        module="production",
                        recipient_user_ids=[usage.production_task.created_by_id],
                        created_by_id=current_user.id,
                        category="warning",
                    )
    complete_todos(db, business_type="inventory_operation_request", business_id=row.id)
    rejection_recipient_ids = [row.requested_by_id] if row.requested_by_id else []
    rejection_title = "库存作业请求已驳回"
    if row.request_category == "sales_return_inbound" and row.source_type == "sales_return":
        from services.sales_return_workflow import sales_return_notice_user_ids
        sales_return = db.get(SalesReturn, row.source_id)
        if sales_return is not None:
            rejection_recipient_ids = sales_return_notice_user_ids(db, sales_return)
            rejection_title = "销售退换货回库作业已驳回"
    if rejection_recipient_ids:
        create_notification(
            db,
            title=rejection_title,
            content=f"库存作业 {row.request_no} 已驳回，原因：{payload.reject_reason}",
            module=row.source_module or "inventory",
            recipient_user_ids=rejection_recipient_ids,
            created_by_id=current_user.id,
            category="warning",
        )
    db.commit()
    return api_response(data={"id": row.id, "status": row.status})


@router.post("/manual-operations")
def create_manual_operation(
    payload: InventoryManualOperationCreateRequest,
    current_user: User = Depends(require_roles("inventory")),
    db: Session = Depends(get_db),
):
    if not warehouse_in_scope(db, current_user, payload.warehouse_id):
        raise HTTPException(status_code=403, detail="仅可处理本仓库范围内的手工出入库")
    if not payload.items:
        raise HTTPException(status_code=409, detail="请至少填写一条库存明细")
    operation_reason = payload.remark.strip()
    if len(operation_reason) < 2:
        raise HTTPException(status_code=409, detail="请填写具体的出入库原因")
    for item in payload.items:
        if sum(bool(value) for value in (item.product_id, item.material_id, item.packaging_config_id)) != 1:
            raise HTTPException(status_code=409, detail="每条手工出入库明细必须且只能选择一种库存对象")
        if item.product_id:
            exists = db.execute(select(Product.id).where(Product.id == item.product_id)).scalar_one_or_none()
            if exists is None:
                raise HTTPException(status_code=404, detail="手工出入库产品不存在")
        if item.material_id:
            exists = db.execute(select(Material.id).where(Material.id == item.material_id)).scalar_one_or_none()
            if exists is None:
                raise HTTPException(status_code=404, detail="手工出入库原料不存在")
        if item.packaging_config_id:
            exists = db.execute(select(PackagingConfig.id).where(PackagingConfig.id == item.packaging_config_id)).scalar_one_or_none()
            if exists is None:
                raise HTTPException(status_code=404, detail="手工出入库包装不存在")

    request = InventoryOperationRequest(
        request_no=next_business_no(db, "RK" if payload.operation_type == "inbound" else "CK"),
        operation_type=payload.operation_type,
        request_category="manual_inbound_request" if payload.operation_type == "inbound" else "manual_outbound_request",
        source_module="inventory",
        source_type="manual_operation",
        source_id=0,
        source_no=(payload.source_no or "").strip() or None,
        warehouse_id=payload.warehouse_id,
        requested_by_id=current_user.id,
        status="pending",
        remark=operation_reason,
        original_items_json=[
            {
                "product_id": item.product_id,
                "material_id": item.material_id,
                "packaging_config_id": item.packaging_config_id,
                "batch_no": item.batch_no,
                "quantity": float(item.quantity),
                "unit_cost": float(item.unit_cost or 0),
            }
            for item in payload.items
        ],
        handled_items_json=[],
    )
    db.add(request)
    db.flush()
    request.source_id = request.id
    request.source_no = request.source_no or request.request_no

    return complete_inventory_operation_request(
        request.id,
        InventoryOperationHandleRequest(
            items=payload.items,
            handled_remark=operation_reason,
            adjust_reason=None,
        ),
        current_user,
        db,
    )


@router.post("/stock-takes")
def create_stock_take(
    payload: StockTakeCreate | None = Body(default=None),
    warehouse_id: int | None = None,
    current_user: User = Depends(require_roles("inventory")),
    db: Session = Depends(get_db),
):
    target_warehouse_id = payload.warehouse_id if payload else warehouse_id
    if not warehouse_in_scope(db, current_user, target_warehouse_id):
        raise HTTPException(status_code=403, detail="仅可创建本仓库范围内的盘点任务")
    if target_warehouse_id is None:
        raise HTTPException(status_code=400, detail="请选择仓库")
    task = StockTakeTask(
        task_no=next_business_no(db, "PD"),
        warehouse_id=target_warehouse_id,
        submitted_by_id=current_user.id,
        status="completed" if payload and payload.items else "pending",
    )
    db.add(task)
    db.flush()
    inventories = db.execute(select(Inventory).where(Inventory.warehouse_id == target_warehouse_id)).scalars().all()
    for inventory in inventories:
        db.add(
            StockTakeItem(
                stock_take_task_id=task.id,
                inventory_id=inventory.id,
                system_quantity=inventory.quantity,
                counted_quantity=inventory.quantity,
                difference_quantity=0,
            )
        )
    db.flush()

    if payload and payload.items:
        result = _apply_stock_take_submission(task, payload, current_user, db)
        db.commit()
        return api_response(data={"id": task.id, "task_no": task.task_no, **result})
    db.commit()
    return api_response(data={"id": task.id, "task_no": task.task_no})


@router.get("/stock-takes/template")
def get_stock_take_template(
    warehouse_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    warehouse = db.execute(select(Warehouse).where(Warehouse.id == warehouse_id)).scalar_one_or_none()
    if warehouse is None:
        raise HTTPException(status_code=404, detail="仓库不存在")
    if not warehouse_in_scope(db, current_user, warehouse_id):
        raise HTTPException(status_code=403, detail="仅可查看本仓库范围内的盘点模板")
    inventories = db.execute(
        select(Inventory)
        .options(joinedload(Inventory.product), joinedload(Inventory.material), joinedload(Inventory.packaging_config))
        .where(Inventory.warehouse_id == warehouse_id)
        .order_by(Inventory.id.asc())
    ).scalars().all()
    return api_response(
        data={
            "warehouse_id": warehouse.id,
            "warehouse_name": warehouse.name,
            "items": [_serialize_stock_take_template_item(item) for item in inventories],
        }
    )


@router.get("/stock-takes")
def list_stock_takes(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    query = select(StockTakeTask).order_by(StockTakeTask.created_at.desc())
    warehouse_ids = _scoped_warehouse_ids(db, current_user)
    if warehouse_ids is not None:
        query = query.where(StockTakeTask.warehouse_id.in_(warehouse_ids or [-1]))
    rows = db.execute(query).scalars().all()
    warehouse_ids = {row.warehouse_id for row in rows}
    warehouses = {
        row.id: row for row in db.execute(select(Warehouse).where(Warehouse.id.in_(warehouse_ids))).scalars().all()
    } if warehouse_ids else {}
    items = db.execute(select(StockTakeItem).where(StockTakeItem.stock_take_task_id.in_([row.id for row in rows]))).scalars().all() if rows else []
    items_map: dict[int, list[StockTakeItem]] = {}
    for item in items:
        items_map.setdefault(item.stock_take_task_id, []).append(item)
    return api_response(data=[_serialize_stock_take_task(row, warehouses, items_map) for row in rows])


@router.get("/stock-takes/{task_id}")
def get_stock_take_detail(task_id: int, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    task = db.execute(select(StockTakeTask).where(StockTakeTask.id == task_id)).scalar_one_or_none()
    if task is not None and not warehouse_in_scope(db, current_user, task.warehouse_id):
        raise HTTPException(status_code=403, detail="仅可处理本仓库范围内的盘点任务")
    if task is None:
        raise HTTPException(status_code=404, detail="盘点任务不存在")
    if not warehouse_in_scope(db, current_user, task.warehouse_id):
        raise HTTPException(status_code=403, detail="仅可查看本仓库范围内的盘点任务")
    warehouse = db.execute(select(Warehouse).where(Warehouse.id == task.warehouse_id)).scalar_one_or_none()
    items = db.execute(
        select(StockTakeItem)
        .options(
            joinedload(StockTakeItem.inventory).joinedload(Inventory.product),
            joinedload(StockTakeItem.inventory).joinedload(Inventory.material),
            joinedload(StockTakeItem.inventory).joinedload(Inventory.packaging_config),
        )
        .where(StockTakeItem.stock_take_task_id == task.id)
        .order_by(StockTakeItem.id.asc())
    ).scalars().all()
    return api_response(
        data={
            "id": task.id,
            "task_no": task.task_no,
            "warehouse_id": task.warehouse_id,
            "warehouse_name": warehouse.name if warehouse else None,
            "status": task.status,
            "status_label": status_label(task.status),
            "difference_note": clean_display_text(task.difference_note, "库存盘点差异调整") if task.difference_note else "",
            "approved_at": task.approved_at.isoformat() if task.approved_at else None,
            "items": [_serialize_stock_take_item(item, item.inventory) for item in items],
        }
    )


@router.put("/stock-takes/{task_id}/items")
def save_stock_take_items(
    task_id: int,
    payload: StockTakeSubmit,
    current_user: User = Depends(require_roles("inventory")),
    db: Session = Depends(get_db),
):
    task = db.execute(select(StockTakeTask).where(StockTakeTask.id == task_id)).scalar_one_or_none()
    if task is not None and not warehouse_in_scope(db, current_user, task.warehouse_id):
        raise HTTPException(status_code=403, detail="仅可处理本仓库范围内的盘点任务")
    if task is None:
        raise HTTPException(status_code=404, detail="盘点任务不存在")
    if task.status == "completed":
        raise HTTPException(status_code=409, detail="盘点任务已完成，不能重复修改")
    result = _apply_stock_take_submission(task, payload, current_user, db)
    db.commit()
    return api_response(data=result, msg="盘点任务已完成并完成差异入账")


@router.post("/stock-takes/{task_id}/approve")
def approve_stock_take(task_id: int, current_user: User = Depends(require_roles("inventory", "manager", "chairman")), db: Session = Depends(get_db)):
    task = db.execute(select(StockTakeTask).where(StockTakeTask.id == task_id)).scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail="盘点任务不存在")
    if task.status == "completed":
        raise HTTPException(status_code=409, detail="盘点任务已完成")
    items = db.execute(select(StockTakeItem).where(StockTakeItem.stock_take_task_id == task.id)).scalars().all()
    payload = StockTakeSubmit(
        difference_note=task.difference_note,
        items=[
            {
                "stock_take_item_id": item.id,
                "inventory_id": item.inventory_id,
                "counted_quantity": item.counted_quantity,
                "reason": item.reason,
            }
            for item in items
        ],
    )
    result = _apply_stock_take_submission(task, payload, current_user, db)
    db.commit()
    return api_response(msg="盘点任务已完成并完成差异入账", data=result)
@router.post('/operation-requests/{request_id}/approve')
def approve_operation_request(
    request_id: int,
    payload: InventoryOperationApprovalRequest,
    current_user: User = Depends(require_roles('manager', 'system_admin')),
    db: Session = Depends(get_db),
):
    row = db.execute(select(InventoryOperationRequest).where(InventoryOperationRequest.id == request_id)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail='\u5e93\u5b58\u4f5c\u4e1a\u8bf7\u6c42\u4e0d\u5b58\u5728')
    if not _can_access_operation_request(db, current_user, row):
        raise HTTPException(status_code=403, detail='\u4ec5\u53ef\u5ba1\u6279\u5f53\u524d\u6743\u9650\u8303\u56f4\u5185\u7684\u5e93\u5b58\u4f5c\u4e1a\u8bf7\u6c42')
    return approve_inventory_operation_request(request_id, payload, current_user, db)
