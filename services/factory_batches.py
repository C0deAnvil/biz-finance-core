"""Weighed production receipts, material custody and batch release."""
from decimal import Decimal
from fastapi import HTTPException
from sqlalchemy import select
from models import (
    Attachment, FactoryLot, FulfillmentDemand, FactoryMaterialTicket as Ticket, InventoryBatch, InventoryTransaction,
    ProductionTask, QualityTask, Role, User,
)
from services.core import (_role_user_ids, apply_inventory_change, create_notification, create_todo,
                           ensure_inventory_record, next_business_no)
from services.organization import get_department_ancestor_ids
from services.production_service import _inventory_user_ids_for_warehouse, _raw_warehouse
from services.quality_workflow import resolve_quality_recipients_for_warehouse
from services.time_utils import now_local
from services.production_units import weight_per_unit

ZERO = Decimal(0)
QUANTUM = Decimal("0.0001")


def check(condition, message, code=409):
    if not condition:
        raise HTTPException(code, message)


def lock_task(db, task_id):
    task = db.scalar(select(ProductionTask).where(ProductionTask.id == task_id).with_for_update())
    check(task and (task.ext_json or {}).get("factory_flow"), "生产任务不存在", 404)
    return task


def keepers(db, warehouse_id):
    return _inventory_user_ids_for_warehouse(db, warehouse_id)


def supervisors(db, task):
    worker = db.get(User, task.ext_json["worker_id"])
    path = get_department_ancestor_ids(db, worker.department_id)
    if not path:
        return []
    candidates = db.execute(select(User.id, User.department_id).join(Role).where(
        User.department_id.in_(path), User.is_active.is_(True), User.id != worker.id,
        (Role.code == "manager") | ((Role.code == "production") & User.data_scope.in_(["department", "sub_department", "team", "all"])),
    )).all()
    for department_id in path:
        ids = [ident for ident, department in candidates if department == department_id]
        if ids:
            return ids
    return []


def announce(db, task, user, title, ids):
    if ids:
        create_notification(db, title=title, content=f"{task.task_no} · {task.product.name} · {title}",
                            module="production", recipient_user_ids=list(set(ids)), created_by_id=user.id)


def access(db, task, user, group):
    if user.role.code == "system_admin" or (group in {"raw", "finished"} and user.role.code == "inventory_super"):
        return
    if group == "worker":
        allowed = {task.created_by_id, task.ext_json["worker_id"]}
    elif group == "supervisor":
        allowed = supervisors(db, task)
    else:
        wh = _raw_warehouse(db).id if group == "raw" else task.warehouse_id
        allowed = keepers(db, wh)
    check(user.id in allowed, "当前人员无权处理本环节", 403)


def evidence(db, user, business, ident, attachment_id):
    doc = db.get(Attachment, attachment_id)
    check(doc and doc.business_type == business and doc.business_id == ident
          and doc.uploaded_by_id == user.id, "请上传本单对应的纸质凭证或检测报告")
    if business != "factory_qc":
        check(doc.original_name.lower().endswith((".jpg", ".jpeg", ".png", ".pdf")), "纸质凭证请上传照片或扫描件")
    return doc


def tickets(db, task):
    return list(db.scalars(select(Ticket).where(Ticket.task_id == task.id).order_by(Ticket.id).with_for_update()))


def lots(db, task):
    return list(db.scalars(select(FactoryLot).where(FactoryLot.task_id == task.id).order_by(FactoryLot.id).with_for_update()))


def balance(rows, issue):
    returned = sum((r.actual for r in rows if r.source_id == issue.id and r.status == "posted"), ZERO)
    return issue.actual - returned - issue.consumed


def request_material(db, task, user, p):
    access(db, task, user, "worker")
    check(task.status == "factory_open", "当前任务已停止领料")
    rows = tickets(db, task)
    key = str(p.material_id)
    check(key in task.ext_json["limits"], "请选择任务 BOM 中的原料")
    status = "pending"
    if p.kind == "return":
        source = next((r for r in rows if r.id == p.source_id and r.material_id == p.material_id and r.kind == "issue" and r.status == "posted"), None)
        check(source, "请选择本任务的原领料记录")
        pending = sum((r.requested for r in rows if r.source_id == source.id and r.status == "pending"), ZERO)
        check(p.quantity <= balance(rows, source) - pending, "退料超过该批次剩余可退量")
    else:
        check(not p.source_id, "领料申请不能指定退料来源")
        gross = sum((r.actual if r.status == "posted" else r.requested for r in rows
                     if r.kind == "issue" and r.material_id == p.material_id and r.status not in {"rejected", "withdrawn"}), ZERO)
        if gross + p.quantity > Decimal(task.ext_json["limits"][key][1]):
            status = "review"
            check(p.note and p.note.strip(), "超出累计上限，请说明原因")
            check(set(supervisors(db, task)) - {user.id}, "执行工人所在部门尚未配置主管")
    row = Ticket(task_id=task.id, material_id=p.material_id, kind=p.kind, source_id=p.source_id,
                 requested=p.quantity, applicant_id=user.id, status=status, note=p.note)
    db.add(row)
    announce(db, task, user, "累计领料超限待审批" if status == "review" else "领退料待库管处理",
             supervisors(db, task) if status == "review" else keepers(db, _raw_warehouse(db).id))


def review_ticket(db, task, row, user, approve):
    access(db, task, user, "supervisor")
    check(row.status == "review" and user.id != row.applicant_id, "申请须由其他主管审核")
    row.status = "pending" if approve else "rejected"
    row.reviewer_id = user.id
    announce(db, task, user, "领料已批准" if approve else "领料已驳回",
             keepers(db, _raw_warehouse(db).id) if approve else [row.applicant_id])


def post_ticket(db, task, row, user, p):
    access(db, task, user, "raw")
    check(task.status == "factory_open" and row.status == "pending", "单据已处理或仍待审批")
    check(p.quantity == row.requested or p.note.strip(), "实际数量与申请数量不同，请填写差异原因")
    evidence(db, user, "factory_ticket", row.id, p.attachment_id)
    wh = _raw_warehouse(db).id
    if row.kind == "issue":
        gross = sum((r.actual if r.status == "posted" else r.requested for r in tickets(db, task)
                     if r.id != row.id and r.material_id == row.material_id and r.kind == "issue" and r.status not in {"rejected", "withdrawn"}), ZERO)
        cap = Decimal(task.ext_json["limits"][str(row.material_id)][1])
        check(p.quantity <= row.requested or gross + p.quantity <= cap, "实发数量超过获准额度，请另行申请")
        check(p.batch_no and p.batch_no.strip(), "请填写实际原料批号")
        batch_no = p.batch_no.strip()
        inv = ensure_inventory_record(db, warehouse_id=wh, material_id=row.material_id, for_update=True)
        check(p.quantity <= inv.quantity - inv.reserved_quantity, "原料可用库存不足")
        batches = list(db.scalars(select(InventoryBatch).where(InventoryBatch.warehouse_id == wh,
                            InventoryBatch.material_id == row.material_id).with_for_update()))
        batch = next((b for b in batches if b.batch_no == batch_no), None)
        if not batch:
            # Identify physically labelled legacy stock only up to its unbatched balance.
            check(p.quantity <= inv.quantity - sum((max(ZERO, b.quantity) for b in batches), ZERO),
                  "此批号无可用库存，请核对原料批号")
            db.add(InventoryBatch(warehouse_id=wh, material_id=row.material_id, batch_no=batch_no,
                                  quantity=p.quantity, unit_cost=inv.avg_unit_cost, source_type="legacy_identified"))
            db.flush()
        else:
            check(p.quantity <= batch.quantity, "原料批次余量不足")
        qty, cost, cost_status = -p.quantity, ZERO, None
    else:
        rows = tickets(db, task)
        source = db.get(Ticket, row.source_id)
        check(p.quantity <= min(row.requested, balance(rows, source)), "实际退料超出可退量")
        qty, cost, batch_no = p.quantity, source.unit_cost, source.batch_no
        cost_status = db.scalar(select(InventoryTransaction.cost_status).where(InventoryTransaction.related_type == "factory_ticket", InventoryTransaction.related_id == source.id, InventoryTransaction.quantity < 0))
    _, tx = apply_inventory_change(db, warehouse_id=wh, material_id=row.material_id, batch_no=batch_no,
                                   quantity=qty, unit_cost=cost, cost_status=cost_status, transaction_type="production_material_" + row.kind,
                                   related_type="factory_ticket", related_id=row.id, created_by_id=user.id)
    row.actual, row.unit_cost, row.batch_no = p.quantity, tx.unit_cost, batch_no
    row.status, row.keeper_id, row.attachment_id = "posted", user.id, p.attachment_id
    if p.note.strip():
        row.note = f"{row.note or ''}\n库管核对说明 {p.note.strip()}".strip()
    usage = next(u for u in task.usages if u.material_id == row.material_id)
    usage.actual_quantity -= qty
    usage.issued_quantity += max(-qty, ZERO)
    # Warehouse confirmation and posting are atomic in the new workflow.
    # Returns reduce net custody, while cumulative confirmed issues remain auditable.
    usage.approved_quantity = usage.issued_quantity
    if not task.started_at:
        task.started_at = now_local()


def quality_task(db, task, batch_no, user):
    ids = resolve_quality_recipients_for_warehouse(db, warehouse_id=task.warehouse_id, fallback_user_ids=[])
    check(ids, "请先为成品仓库配置质检人员")
    qc = QualityTask(quality_no=next_business_no(db, "ZJY"), production_task_id=task.id, batch_no=batch_no,
                     source_category="factory_batch", status="pending", required_tests=1,
                     target_warehouse_id=task.warehouse_id, submitted_by_id=user.id,
                     assigned_inspector_id=ids[0] if len(ids) == 1 else None)
    db.add(qc)
    db.flush()
    for recipient in ids:
        create_todo(db, title=f"批次待质检 {batch_no}", description=task.task_no, module="quality", assigned_user_id=recipient, business_type="quality_task", business_id=qc.id)
    return qc


def batch_sequence(db, task):
    worker_id = task.ext_json["worker_id"]
    db.scalar(select(User.id).where(User.id == worker_id).with_for_update())
    prefix = f"{now_local():%Y%m%d}-{worker_id}-"
    previous = db.scalars(select(FactoryLot.batch_no).where(FactoryLot.batch_no.like(prefix + "%")).with_for_update()).all()
    seq = max((int(b.split("-")[-1]) for b in previous), default=0)
    return prefix, seq


def receive(db, task, user, p):
    access(db, task, user, "finished")
    check(task.status == "factory_open", "任务已停止收货")
    check(p.quantity == p.confirmation, "两次实收数量不同，请重新核对")
    evidence(db, user, "factory_receipt", task.id, p.attachment_id)
    ensure_inventory_record(db, warehouse_id=task.warehouse_id, product_id=task.product_id, for_update=True)
    check(not db.scalar(select(FactoryLot.id).where(FactoryLot.receipt_attachment_id == p.attachment_id).limit(1).with_for_update()),
          "这张核算凭证已登记")
    rows = tickets(db, task)
    inputs, total_cost = [], ZERO
    totals = dict(p.inputs)
    if p.lot_inputs:
        check(not totals, "请按批填写耗料或填写同一混料总量")
        for material_inputs in p.lot_inputs:
            check(material_inputs, "每批至少需要一个实际耗用的原料批号")
            for key, quantity in material_inputs.items():
                totals[key] = totals.get(key, ZERO) + quantity
    prices = {}
    for key, qty in totals.items():
        issue = next((r for r in rows if r.id == key and r.kind == "issue" and r.status == "posted"), None)
        pending_return = sum((r.requested for r in rows if r.source_id == key and r.status == "pending"), ZERO)
        check(issue and qty <= balance(rows, issue) - pending_return, "本次耗料超过来源批次剩余量")
        tx = db.scalar(select(InventoryTransaction).where(InventoryTransaction.related_type == "factory_ticket",
                       InventoryTransaction.related_id == key, InventoryTransaction.quantity < 0))
        cost_status = tx.cost_status if tx else (task.ext_json or {}).get("legacy_ticket_cost_status", {}).get(str(key), "unpriced")
        inputs.append({"cost_status": cost_status, "ticket": key, "material": issue.material_id, "batch": issue.batch_no, "quantity": str(qty)})
        issue.consumed += qty
        prices[key] = issue.unit_cost
        total_cost += qty * issue.unit_cost
    check(inputs, "请登记本次生产实际耗用的原料批次")
    unit = task.ext_json["unit"].lower().strip()
    kg = weight_per_unit(unit) or p.kg_per_unit
    check(kg, "该产品按件计量，请填写每库存单位的实际净重（公斤）")
    size = (Decimal(1000) / kg).quantize(QUANTUM, rounding="ROUND_DOWN")
    check(size > 0 and p.quantity <= size * 1000, "请核对重量，单次核算最多一千批")
    count = int((p.quantity / size).to_integral_value(rounding="ROUND_CEILING"))
    check(not p.lot_inputs or len(p.lot_inputs) == count, "实际耗料明细的批次数与实重拆批不一致")
    prefix, seq = batch_sequence(db, task)
    from services.production_runs import ensure_run
    run = ensure_run(db, task)
    remaining, remaining_cost = p.quantity, total_cost.quantize(QUANTUM)
    allocations = [Decimal(i["quantity"]) for i in inputs]
    for index in range(count):
        seq += 1
        qty = min(size, remaining)
        cost = remaining_cost if qty == remaining else (total_cost * qty / p.quantity).quantize(QUANTUM, rounding="ROUND_DOWN")
        batch = f"{prefix}{seq:03d}"
        qc = quality_task(db, task, batch, user)
        sources = []
        for i, source in enumerate(inputs):
            used = allocations[i] if qty == remaining else (Decimal(source["quantity"]) * qty / p.quantity).quantize(QUANTUM, rounding="ROUND_DOWN")
            if p.lot_inputs:
                used = p.lot_inputs[index].get(source["ticket"], ZERO)
            allocations[i] -= used
            if not used:
                continue
            sources.append({**source, "quantity": str(used)})
        if p.lot_inputs and qty != remaining:
            cost = sum((Decimal(src["quantity"]) * prices[src["ticket"]] for src in sources), ZERO).quantize(QUANTUM, rounding="ROUND_DOWN")
        db.add(FactoryLot(task_id=task.id, run_id=run.id, batch_no=batch, quality_task_id=qc.id, received_by=user.id,
                          receipt_attachment_id=p.attachment_id, quantity=qty, material_cost=cost, sources=sources,
                          location=p.location.strip() or "待检区", staging_location=p.location.strip() or "待检区", status="testing"))
        remaining -= qty
        remaining_cost -= cost
    task.produced_quantity += p.quantity
    task.accepted_quantity += p.quantity
    announce(db, task, user, "新生产批次已进入待检区", resolve_quality_recipients_for_warehouse(db, warehouse_id=task.warehouse_id, fallback_user_ids=[]))


def inspect(db, qc, user, p):
    task = lock_task(db, qc.production_task_id)
    lot = db.scalar(select(FactoryLot).where(FactoryLot.quality_task_id == qc.id).with_for_update())
    check(lot and lot.status == "testing", "该批次已质检")
    ids = resolve_quality_recipients_for_warehouse(db, warehouse_id=task.warehouse_id, fallback_user_ids=[])
    check(user.role.code in {"system_admin", "quality_super"} or user.id in ids, "请由该仓库的质检员处理", 403)
    check(p.report_attachment_id, "请上传检测报告并选择质量等级")
    evidence(db, user, "factory_qc", qc.id, p.report_attachment_id)
    check(p.sample_consumption_qty <= lot.quantity - lot.sample_quantity and p.inspected_quantity <= lot.quantity - lot.sample_quantity, "数量超过本批实收")
    lot.grade = p.grade
    lot.sample_quantity += p.sample_consumption_qty
    passed = p.grade != "不合格品"
    lot.status = "putaway" if passed else "isolate"
    qc.status = "completed"
    recipients = keepers(db, task.warehouse_id)
    if not passed:
        recipients += [task.ext_json["worker_id"], task.created_by_id, *_role_user_ids(db, "manager", "chairman")]
    announce(db, task, user, f"{lot.batch_no} {p.grade}，请{'上架' if passed else '转入不合格区'}", recipients)
    from services.factory_inventory_requests import sync_task
    sync_task(db,task)
    return passed


def move(db, task, lot, user, p):
    access(db, task, user, "finished")
    check(lot.status in {"putaway", "isolate"}, "该批次当前无需移库")
    location = p.location.strip()
    if lot.status == "putaway":
        check(not location or location not in {lot.staging_location, "待检区"}, "正式入库不能继续保存在待检区")
    else:
        location = location or "不合格区"
        check(location != lot.staging_location, "不合格品须转入不合格区")
    qty = lot.quantity - lot.sample_quantity
    check(p.quantity == qty, "移库数量须与该批扣除取样后的实存一致")
    if lot.status == "putaway":
        if qty:
            statuses = {i.get("cost_status", "unpriced") for i in lot.sources}
            cost_status = "unpriced" if "unpriced" in statuses else "estimated" if "estimated" in statuses else "actual"
            apply_inventory_change(db, warehouse_id=task.warehouse_id, product_id=task.product_id, cost_status=cost_status,
                                   quantity=qty, total_cost=(lot.material_cost * qty / lot.quantity).quantize(QUANTUM),
                                   batch_no=lot.batch_no, related_type="factory_lot", related_id=lot.id,
                                   transaction_type="production_finished_inbound", created_by_id=user.id)
            batch = db.scalar(select(InventoryBatch).where(InventoryBatch.warehouse_id == task.warehouse_id,
                              InventoryBatch.product_id == task.product_id, InventoryBatch.batch_no == lot.batch_no))
            batch.quality_grade, batch.source_type, batch.source_id = lot.grade, "factory_lot", lot.id
            batch.detail_json = {"location": location, "production_date": lot.created_at.date().isoformat(),
                "received_at": lot.created_at.isoformat(), "worker": task.ext_json.get("worker"),
                "worker_no": str(task.ext_json["worker_id"]), "packaging": task.ext_json.get("packaging"),
                "specification": task.ext_json.get("specification")}
        lot.status = "stored"
    else:
        lot.status = "isolated"
    lot.location, lot.moved_at, lot.moved_by = location, now_local(), user.id
    db.flush()
    from services.production_supply import receive_supply
    receive_supply(db, task)


def close_task(db, task, user, p):
    if task.status == "factory_review":
        access(db, task, user, "supervisor")
        check(user.id != task.ext_json.get("close_by"), "结案需由其他主管审核")
        if not p.approve:
            task.status = "factory_open"
            return
    else:
        access(db, task, user, "worker")
        check(task.status == "factory_open", "任务已结案")
    rows = tickets(db, task)
    check(all(r.status in {"posted", "rejected", "withdrawn"} for r in rows), "请先处理未完领退料单")
    check(all(l.status in {"stored", "scrapped", "reworked"} for l in lots(db, task)), "请完成各批质检、上架或不合格处置")
    losses = {str(r.id): str(balance(rows, r)) for r in rows if r.kind == "issue" and r.status == "posted" and balance(rows, r)}
    check(task.status == "factory_review" or not losses or p.note.strip(), "剩余原料请先退回，实际损耗请填写原因")
    low = any(u.actual_quantity < Decimal(task.ext_json["limits"][str(u.material_id)][0]) for u in task.usages)
    if task.status == "factory_open":
        task.ext_json = {**task.ext_json, "losses": losses, "close_note": p.note, "close_by": user.id}
        if low:
            check(p.note.strip() and set(supervisors(db, task)) - {user.id}, "低于用料下限，请说明原因并配置部门主管")
            task.status = "factory_review"
            announce(db, task, user, "净实领低于下限，结案待审批", supervisors(db, task))
            return
    task.status, task.completed_at = "completed", now_local()
    from services.production_supply import receive_supply
    receive_supply(db, task)
