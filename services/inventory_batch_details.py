"""Warehouse-scoped batch records. Opening balances are metadata, not new receipts."""
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select

from models import (Attachment, FactoryLot, FactoryProductionRun, Inventory, InventoryBatch, InventoryTransaction,
                    ProductionTask, QualityInspection, QualityTask, SalesBatchAllocation,
                    SalesOrderItem)
from services.time_utils import now_local
from services.production_units import weight_per_unit

ZERO = Decimal(0)
LABELS = {"testing": "待检", "putaway": "合格待上架", "isolate": "待隔离",
          "isolated": "不合格区", "reworking": "待返工", "stored": "已正式入库",
          "scrapped": "已报废", "reworked": "已返工转批"}


def batch_record(db, stock, batch=None, lot=None, include_history=False):
    """Use actual production and QC records when present; label assumptions explicitly."""
    from services.sales_batches import reserved
    if lot is None and stock.product_id and batch:
        lot = db.scalar(select(FactoryLot).join(ProductionTask).where(
            FactoryLot.batch_no == batch.batch_no, ProductionTask.product_id == stock.product_id))
    task = db.get(ProductionTask, lot.task_id) if lot else None
    run = db.get(FactoryProductionRun, lot.run_id) if lot and lot.run_id else None
    meta = dict(batch.detail_json or {}) if batch else {}
    task_meta = task.ext_json or {} if task else {}
    own_lot = lot and task.warehouse_id == stock.warehouse_id
    number = batch.batch_no if batch else lot.batch_no
    quantity = batch.quantity if batch else lot.quantity - lot.sample_quantity
    held = reserved(db, stock.warehouse_id, stock.product_id, number) if stock.product_id and batch else ZERO
    inspections = list(db.scalars(select(QualityInspection).join(QualityTask).where(
        QualityTask.batch_no == lot.batch_no, QualityTask.production_task_id == lot.task_id,
    ).order_by(QualityInspection.id))) if lot and include_history else []
    reports = list(db.scalars(select(Attachment).join(QualityTask, QualityTask.id == Attachment.business_id).where(
        Attachment.business_type == "factory_qc", QualityTask.batch_no == lot.batch_no,
        QualityTask.production_task_id == lot.task_id))) if lot and include_history else []
    qc = db.get(QualityTask, lot.quality_task_id) if lot else None
    transactions = list(db.scalars(select(InventoryTransaction).where(
        InventoryTransaction.warehouse_id == stock.warehouse_id,
        InventoryTransaction.product_id == stock.product_id,
        InventoryTransaction.material_id == stock.material_id,
        InventoryTransaction.packaging_config_id == stock.packaging_config_id,
        InventoryTransaction.batch_no == number,
    ).order_by(InventoryTransaction.created_at, InventoryTransaction.id))) if include_history else []
    outbound = [t for t in transactions if t.quantity < 0]
    inbound = [t for t in transactions if t.quantity > 0]
    return dict(
        id=batch.id if batch else None, lot_id=lot.id if lot else None, batch_no=number,
        product=stock.product.name if stock.product else stock.material.name if stock.material else stock.packaging_config.packaging_name,
        specification=task_meta.get("specification") or meta.get("specification") or (stock.product.specification if stock.product else None),
        packaging=task_meta.get("packaging") or meta.get("packaging") or "历史未记录",
        unit=stock.product.unit if stock.product else stock.material.unit if stock.material else "个",
        quantity=quantity, reserved=held, available=max(quantity-held, ZERO),
        received_quantity=lot.quantity if lot else meta.get("opening_quantity"),
        grade=(lot.grade if lot else batch.quality_grade) or "未记录",
        status=LABELS.get(lot.status, lot.status) if own_lot else "已正式入库",
        production_date=lot.created_at.date().isoformat() if lot else meta.get("production_date"),
        worker=task_meta.get("worker") or meta.get("worker"),
        worker_no=str(task_meta.get("worker_id", meta.get("worker_no", ""))),
        received_at=lot.created_at if own_lot else meta.get("received_at") or (inbound[0].created_at if inbound else None),
        putaway_at=lot.moved_at if own_lot and lot.status == "stored" else meta.get("received_at") or (inbound[0].created_at if inbound else None),
        location=meta.get("location", lot.location if own_lot else ""),
        last_outbound_at=outbound[-1].created_at if outbound else None,
        source=meta.get("source_note") or ("生产实收批次" if lot else "历史批次"),
        assumed=bool(meta.get("assumed")), quality_no=qc.quality_no if qc else None,
        unit_weight_unknown=bool(meta.get("unit_weight_unknown")),
        run_no=run.run_no if run else None,
        quality_task_id=qc.id if qc else None, receipt_attachment_id=lot.receipt_attachment_id if lot else None,
        inspections=[dict(id=i.id, grade=i.grade, result=i.result_text, summary=i.report_summary,
                          inspected_at=i.inspected_at) for i in inspections],
        reports=[dict(id=a.id, name=a.original_name) for a in reports],
        movements=[dict(id=t.id, document=t.transaction_no, type=t.transaction_type, quantity=t.quantity,
                        created_at=t.created_at, source_type=t.related_type, source_id=t.related_id) for t in transactions],
    )


def convert_opening_products(db, day, user_id=None):
    """Locked, transactional and repeatable. Neither ledger nor physical totals change.

    Split known weight units into <=1 tonne lots; unknown unit weights remain a
    single opening lot. Never invent package, QC grade or purchasing evidence.
    """
    from services.core import write_operation_log
    from services.sales_batches import reserved
    stocks = list(db.scalars(select(Inventory).where(
        Inventory.product_id.is_not(None), Inventory.quantity > 0,
    ).order_by(Inventory.id).with_for_update()))
    summary = []
    prefix = day.strftime("%Y%m%d") + "000"
    existing = set(db.scalars(select(InventoryBatch.batch_no).where(InventoryBatch.batch_no.startswith(prefix))))
    existing.update(db.scalars(select(FactoryLot.batch_no).where(FactoryLot.batch_no.startswith(prefix))))
    sequence = 0
    for stock in stocks:
        batches = list(db.scalars(select(InventoryBatch).where(
            InventoryBatch.warehouse_id == stock.warehouse_id, InventoryBatch.product_id == stock.product_id,
            InventoryBatch.material_id.is_(None), InventoryBatch.packaging_config_id.is_(None),
        ).order_by(InventoryBatch.id).with_for_update()))
        if any(b.quantity < 0 for b in batches):
            raise HTTPException(409, f"库存 #{stock.id} 存在负批次数量，须先核对")
        remainder = stock.quantity - sum((b.quantity for b in batches), ZERO)
        if remainder < 0:
            raise HTTPException(409, f"库存 #{stock.id} 批次合计超过实有库存，须先核对")
        enriched = 0
        for batch in batches:
            if batch.quantity <= 0 or (batch.detail_json or {}).get("assumed"):
                continue
            if db.scalar(select(FactoryLot.id).where(FactoryLot.batch_no == batch.batch_no)):
                continue
            meta = dict(batch.detail_json or {})
            for key, value in {"production_date": day.isoformat(), "received_at": day.isoformat()+"T00:00:00",
                "worker_no": "000", "worker": "期初工人 000", "opening_quantity": str(batch.quantity),
                "source_note": "历史批次补全档案（生产及入库日期、工人按指定假设登记）",
                "converted_at": now_local().isoformat(), "location": ""}.items():
                meta.setdefault(key, value)
            meta["assumed"] = True
            batch.detail_json = meta
            enriched += 1
        created = []
        weight = weight_per_unit(stock.product.unit)
        size = (Decimal(1000) / weight).quantize(Decimal(".0001"), rounding="ROUND_DOWN") if weight else remainder
        if remainder and size <= 0:
            raise HTTPException(409, f"库存 #{stock.id} 单位重量无法按当前数量精度拆批")
        if remainder and weight and remainder / size > 10000:
            raise HTTPException(409, f"库存 #{stock.id} 将超过一万批，请核对计量单位后分批处理")
        remaining = remainder
        while remaining > 0:
            sequence += 1
            number = f"{prefix}{sequence:06d}"
            while number in existing:
                sequence += 1
                number = f"{prefix}{sequence:06d}"
            existing.add(number)
            qty = min(remaining, size)
            batch = InventoryBatch(warehouse_id=stock.warehouse_id, product_id=stock.product_id,
                batch_no=number, quantity=qty, unit_cost=stock.avg_unit_cost,
                source_type="opening_conversion", detail_json={
                    "production_date": day.isoformat(), "received_at": day.isoformat()+"T00:00:00",
                    "worker_no": "000", "worker": "期初工人 000", "opening_quantity": str(qty),
                    "assumed": True, "source_note": "历史库存补建批次（生产及入库日期、工人按指定假设登记）",
                    "converted_at": now_local().isoformat(), "location": "", "unit_weight_unknown": weight is None,
                })
            db.add(batch)
            created.append(batch)
            remaining -= qty
        db.flush()
        # Preserve old partially shipped rows and move only their remaining locks.
        holds = list(db.scalars(select(SalesBatchAllocation).join(SalesOrderItem).where(
            SalesBatchAllocation.warehouse_id == stock.warehouse_id,
            SalesOrderItem.product_id == stock.product_id, SalesBatchAllocation.batch_no.is_(None),
            SalesBatchAllocation.released.is_(False),
        ).order_by(SalesBatchAllocation.id).with_for_update()))
        free = {b.batch_no: b.quantity - reserved(db, stock.warehouse_id, stock.product_id, b.batch_no) for b in created}
        for hold in holds:
            remaining_hold = hold.quantity - hold.shipped_quantity
            if remaining_hold < 0:
                raise HTTPException(409, "历史置货数量小于已出库数量，须先核对")
            hold.quantity = hold.shipped_quantity
            hold.released = True
            for batch in created:
                take = min(remaining_hold, free[batch.batch_no])
                if take > 0:
                    db.add(SalesBatchAllocation(sales_order_item_id=hold.sales_order_item_id,
                        warehouse_id=stock.warehouse_id, batch_no=batch.batch_no, quantity=take,
                        shipped_quantity=ZERO, released=False))
                    free[batch.batch_no] -= take
                    remaining_hold -= take
            if remaining_hold:
                raise HTTPException(409, f"库存 #{stock.id} 历史无批号占货超过未分批库存，转换已中止")
        db.flush()
        if created or enriched:
            summary.append(dict(stock_id=stock.id, product=stock.product.name, quantity=str(remainder),
                                batches=len(created), enriched=enriched,
                                first=created[0].batch_no if created else None, last=created[-1].batch_no if created else None))
    if summary and user_id is not None:
        write_operation_log(db, user_id=user_id, module="inventory", action="convert_opening_batches",
                            content="按指定日期、工人000补建历史产品批次，不增减实物与金额",
                            after_data={"date": day.isoformat(), "stocks": summary})
    return summary
