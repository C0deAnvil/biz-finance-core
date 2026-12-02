from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from models import (
    CashFlowRecord,
    FinancialAccount,
    Inventory,
    InventoryBatch,
    InventoryCostAdjustment,
    InventoryTransaction,
    Material,
    Notification,
    NotificationRecipient,
    OperationLog,
    PackagingConfig,
    Product,
    Role,
    SequenceCounter,
    TodoItem,
    User,
    Warehouse,
)
from services.realtime import realtime_manager
from services.request_trace import emit
from services.time_utils import now_local

LOW_STOCK_BUSINESS_TYPE = 'low_stock_alert'


def model_to_dict(instance, fields: list[str] | None = None) -> dict:
    data = {}
    for column in instance.__table__.columns:
        if fields and column.name not in fields:
            continue
        value = getattr(instance, column.name)
        if isinstance(value, Decimal):
            data[column.name] = float(value)
        elif isinstance(value, (datetime, date)):
            data[column.name] = value.isoformat()
        else:
            data[column.name] = value
    return data


def jsonable(data):
    return json.loads(json.dumps(data, default=str))


def next_business_no(
    db: Session,
    prefix: str,
    business_date: date | None = None,
    *,
    sequence_key: str | None = None,
) -> str:
    current_date = business_date or date.today()
    date_key = current_date.strftime('%Y%m%d')
    counter_key = sequence_key or prefix
    if db.get_bind().dialect.name in {"mysql", "mariadb"}:
        from sqlalchemy.dialects.mysql import insert
        statement = insert(SequenceCounter).values(sequence_key=counter_key, business_date=date_key, current_value=1)
        db.execute(statement.on_duplicate_key_update(current_value=SequenceCounter.current_value + 1))
        value = db.scalar(select(SequenceCounter.current_value).where(
            SequenceCounter.sequence_key == counter_key, SequenceCounter.business_date == date_key).with_for_update())
        return f"{prefix}{date_key}{value:03d}"
    counter = db.execute(
        select(SequenceCounter).where(
            SequenceCounter.sequence_key == counter_key,
            SequenceCounter.business_date == date_key,
        ).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if counter is None:
        counter = SequenceCounter(sequence_key=counter_key, business_date=date_key, current_value=0)
        db.add(counter)
        db.flush()
    counter.current_value += 1
    db.flush()
    return f'{prefix}{date_key}{counter.current_value:03d}'


def create_todo(
    db: Session,
    *,
    title: str,
    description: str | None,
    module: str,
    assigned_user_id: int,
    business_type: str | None = None,
    business_id: int | None = None,
    priority: str = 'normal',
):
    if business_type is not None and business_id is not None:
        existing = db.execute(
            select(TodoItem)
            .where(
                TodoItem.business_type == business_type,
                TodoItem.business_id == business_id,
                TodoItem.assigned_user_id == assigned_user_id,
                TodoItem.status != 'completed',
            )
            .order_by(TodoItem.id.asc())
        ).scalars().first()
        if existing is not None:
            return existing

    todo = TodoItem(
        title=title,
        description=description,
        module=module,
        assigned_user_id=assigned_user_id,
        business_type=business_type,
        business_id=business_id,
        priority=priority,
    )
    db.add(todo)
    db.flush()
    emit(
        'todo_created',
        todo_id=todo.id,
        business_type=business_type,
        business_id=business_id,
        assigned_user_id=assigned_user_id,
        module=module,
    )
    realtime_manager.push_to_user(
        assigned_user_id,
        {
            'type': 'todo_created',
            'id': todo.id,
            'title': todo.title,
            'description': todo.description,
            'module': todo.module,
            'status': todo.status,
            'priority': todo.priority,
            'created_at': todo.created_at.isoformat() if todo.created_at else None,
        },
    )
    return todo


def complete_todos(
    db: Session,
    *,
    todo_ids: list[int] | None = None,
    business_type: str | None = None,
    business_id: int | None = None,
    assigned_user_id: int | None = None,
):
    statement = select(TodoItem).where(TodoItem.status != 'completed')
    if todo_ids:
        statement = statement.where(TodoItem.id.in_(todo_ids))
    if business_type:
        statement = statement.where(TodoItem.business_type == business_type)
    if business_id is not None:
        statement = statement.where(TodoItem.business_id == business_id)
    if assigned_user_id is not None:
        statement = statement.where(TodoItem.assigned_user_id == assigned_user_id)

    rows = db.execute(statement).scalars().all()
    completed_at = now_local()
    for row in rows:
        row.status = 'completed'
        row.completed_at = completed_at
        realtime_manager.push_to_user(row.assigned_user_id, {'type': 'todo_completed', 'id': row.id})
    db.flush()
    return rows


def create_notification(
    db: Session,
    *,
    title: str,
    content: str,
    module: str,
    recipient_user_ids: list[int],
    category: str = 'info',
    created_by_id: int | None = None,
    is_popup: bool = True,
):
    unique_recipient_ids = [user_id for user_id in dict.fromkeys(recipient_user_ids) if user_id is not None]

    notification = Notification(
        title=title,
        content=content,
        module=module,
        category=category,
        is_popup=is_popup,
        created_by_id=created_by_id,
    )
    db.add(notification)
    db.flush()
    recipients = []
    for user_id in unique_recipient_ids:
        recipient = NotificationRecipient(notification_id=notification.id, user_id=user_id)
        recipients.append(recipient)
        db.add(recipient)
    db.flush()
    emit(
        'notification_created',
        notification_id=notification.id,
        module=module,
        recipient_user_ids=unique_recipient_ids,
        category=category,
    )
    for recipient in recipients:
        realtime_manager.push_to_user(
            recipient.user_id,
            {
                'type': 'notification_created',
                'id': recipient.id,
                'notification_id': notification.id,
                'title': notification.title,
                'content': notification.content,
                'module': notification.module,
                'category': notification.category,
                'created_at': recipient.created_at.isoformat() if recipient.created_at else None,
            },
        )
    return notification


def ensure_todo(
    db: Session,
    *,
    title: str,
    description: str | None,
    module: str,
    assigned_user_id: int,
    business_type: str | None = None,
    business_id: int | None = None,
    priority: str = 'normal',
):
    """Create one pending todo per user and business object."""
    return create_todo(
        db,
        title=title,
        description=description,
        module=module,
        assigned_user_id=assigned_user_id,
        business_type=business_type,
        business_id=business_id,
        priority=priority,
    )


def ensure_notification(
    db: Session,
    *,
    title: str,
    content: str,
    module: str,
    recipient_user_ids: list[int],
    category: str = 'info',
    created_by_id: int | None = None,
    is_popup: bool = True,
):
    """Create a notification only when this workflow message is absent."""
    unique_recipient_ids = [user_id for user_id in dict.fromkeys(recipient_user_ids) if user_id is not None]
    if unique_recipient_ids:
        existing = db.execute(
            select(Notification)
            .join(NotificationRecipient, NotificationRecipient.notification_id == Notification.id)
            .where(
                Notification.title == title,
                Notification.content == content,
                Notification.module == module,
                NotificationRecipient.user_id.in_(unique_recipient_ids),
            )
            .order_by(Notification.id.asc())
        ).scalars().first()
        if existing is not None:
            return existing
    return create_notification(
        db,
        title=title,
        content=content,
        module=module,
        recipient_user_ids=unique_recipient_ids,
        category=category,
        created_by_id=created_by_id,
        is_popup=is_popup,
    )


def write_operation_log(
    db: Session,
    *,
    user_id: int | None,
    module: str,
    action: str,
    content: str,
    before_data=None,
    after_data=None,
):
    log = OperationLog(
        user_id=user_id,
        module=module,
        action=action,
        content=content,
        before_data=jsonable(before_data),
        after_data=jsonable(after_data),
    )
    db.add(log)
    db.flush()
    return log


def ensure_inventory_record(
    db: Session,
    *,
    warehouse_id: int,
    product_id: int | None = None,
    material_id: int | None = None,
    packaging_config_id: int | None = None,
    for_update: bool = False,
):
    conditions = [Inventory.warehouse_id == warehouse_id]
    conditions.append(Inventory.product_id == product_id if product_id is not None else Inventory.product_id.is_(None))
    conditions.append(Inventory.material_id == material_id if material_id is not None else Inventory.material_id.is_(None))
    conditions.append(
        Inventory.packaging_config_id == packaging_config_id
        if packaging_config_id is not None
        else Inventory.packaging_config_id.is_(None)
    )
    query = select(Inventory).where(*conditions)
    if for_update:
        query = query.with_for_update()
    inventory = db.execute(query).scalar_one_or_none()
    if inventory is None:
        if for_update:
            # NULL 参与的 MySQL UNIQUE 不足以阻止同一物料的并发首次建账。
            # 仅在缺行时串行化本仓首次创建；已有库存行仍只锁该库存行。
            db.execute(select(Warehouse.id).where(Warehouse.id == warehouse_id).with_for_update()).scalar_one()
            inventory = db.execute(query).scalar_one_or_none()
            if inventory is not None:
                return inventory
        inventory = Inventory(
            warehouse_id=warehouse_id,
            product_id=product_id,
            material_id=material_id,
            packaging_config_id=packaging_config_id,
            quantity=0,
            reserved_quantity=0,
            avg_unit_cost=0,
            cost_balance=0,
            cost_status="unpriced",
        )
        db.add(inventory)
        db.flush()
    return inventory


def _role_user_ids(db: Session, *role_codes: str, exclude_user_id: int | None = None) -> list[int]:
    """按角色解析在岗用户 id(全系统唯一实现)。

    改造前这个函数在 api/ 与 services/ 下有 13 处定义、4 种写法(基础版、带
    exclude_user_id、带空守卫、以及两者兼具+去重)。此处取各版本的并集,
    三项差异都是"不传即无影响",故对原先所有调用点都等价:
      - 空 role_codes 直接返回 []("code IN ()" 本就匹配不到,只是省一次查询)
      - exclude_user_id 默认 None 时不排除任何人
      - 去重:一个用户只有一个 role_id,join 不会产生重复行,故去重亦为无操作
    """
    if not role_codes:
        return []
    user_ids = [
        row.id
        for row in db.execute(
            select(User).join(Role, User.role_id == Role.id).where(Role.code.in_(role_codes), User.is_active.is_(True))
        ).scalars().all()
    ]
    if exclude_user_id is not None:
        user_ids = [user_id for user_id in user_ids if user_id != exclude_user_id]
    return list(dict.fromkeys(user_ids))


# 公开别名:services/workflow.py 等模块以无下划线的名字使用同一实现
role_user_ids = _role_user_ids


FINANCE_ROLE_CODES = ("finance", "finance_super")


def assignable_finance_user_ids(db: Session) -> list[int]:
    """可被指派财务事务的在岗人员(普通财务 + 超级财务)。

    注意与各域里的 _finance_user_ids 区分:后者只取 finance 角色,
    且无人时会回落 system_admin 并抛错(用于"必须有人接单"的工作流派发);
    本函数用于校验"用户选的这个财务合不合法",无人时返回空列表即可。
    """
    return _role_user_ids(db, *FINANCE_ROLE_CODES)


def resolve_assigned_finance_user_id(
    db: Session,
    assigned_finance_user_id: int | None,
    *,
    required: bool = False,
) -> int | None:
    """校验/兜底"指定财务人员",供所有财务事务共用。

    需求要求提交客户订单审批、收款申请、报销、采购付款等财务事务时都要指定一个财务。
    改造前只有采购付款做了这件事,且校验逻辑写在采购域内无法复用。

    - 显式指定:必须是在岗的 finance / finance_super,否则 409(不能把活派给非财务)。
    - 未指定且 required=False:按当前待办量最少者轮询分配,避免总落在同一个人头上。
    - 未指定且 required=True:直接 409,要求调用方必须选人。
    """
    candidate_ids = assignable_finance_user_ids(db)
    if assigned_finance_user_id is not None:
        if assigned_finance_user_id not in candidate_ids:
            raise HTTPException(status_code=409, detail="指定的财务人员不存在或已停用")
        return assigned_finance_user_id
    if required:
        raise HTTPException(status_code=409, detail="请指定处理该事务的财务人员")
    if not candidate_ids:
        return None
    # 轮询:以未完成财务待办数最少者为准(同数时取 id 最小,保证结果稳定可测)
    pending_counts = dict(
        db.execute(
            select(TodoItem.assigned_user_id, func.count(TodoItem.id))
            .where(
                TodoItem.assigned_user_id.in_(candidate_ids),
                TodoItem.status != "completed",
            )
            .group_by(TodoItem.assigned_user_id)
        ).all()
    )
    return min(candidate_ids, key=lambda uid: (pending_counts.get(uid, 0), uid))


QUALITY_ROLE_CODES = ("quality", "quality_super")


def resolve_assigned_inspector_id(db: Session, assigned_inspector_id: int | None) -> int | None:
    """校验"指定质检员":必须是在岗的 quality / quality_super,否则 409。

    未指定时**返回 None,不做自动分配**——这一点是刻意的:
    "指定质检员"意味着该任务由此人独占(他人越权录入会被 403 拦),
    若在未指定时自动派人,等于凭空给任务上锁,把原本该仓库任何质检员
    都能领的任务锁死在一个人身上。未指定的任务仍按仓库广播待办,
    由该仓库质检员或超级质检员自行领取。
    """
    if assigned_inspector_id is None:
        return None
    if assigned_inspector_id not in _role_user_ids(db, *QUALITY_ROLE_CODES):
        raise HTTPException(status_code=409, detail="指定的质检员不存在或已停用")
    return assigned_inspector_id


def resolve_workflow_recipients(
    db: Session,
    *role_codes: str,
    fallback_role_codes: tuple[str, ...] = ('system_admin',),
    exclude_user_ids: set[int] | None = None,
    workflow: str = 'workflow',
    business_type: str | None = None,
    business_id: int | None = None,
) -> list[int]:
    """Resolve active workflow owners and fail explicitly when none exist."""
    excluded = exclude_user_ids or set()
    primary_ids = [user_id for user_id in _role_user_ids(db, *role_codes) if user_id not in excluded]
    selected_ids = list(dict.fromkeys(primary_ids))
    resolution = 'primary'
    if not selected_ids and fallback_role_codes:
        selected_ids = [user_id for user_id in _role_user_ids(db, *fallback_role_codes) if user_id not in excluded]
        selected_ids = list(dict.fromkeys(selected_ids))
        resolution = 'fallback'

    emit(
        'workflow_recipient_resolution',
        workflow=workflow,
        business_type=business_type,
        business_id=business_id,
        requested_roles=list(role_codes),
        fallback_roles=list(fallback_role_codes),
        resolution=resolution,
        recipient_user_ids=selected_ids,
    )
    if not selected_ids:
        raise HTTPException(
            status_code=503,
            detail=f'{workflow} 未找到可处理人员，请先配置有效的责任人或系统管理员账号',
        )
    return selected_ids


def ensure_workflow_routing(
    db: Session,
    *,
    title: str,
    description: str | None,
    module: str,
    business_type: str,
    business_id: int,
    recipient_role_codes: tuple[str, ...],
    notification_content: str,
    notification_recipient_user_ids: list[int] | None = None,
    priority: str = 'normal',
    category: str = 'info',
    created_by_id: int | None = None,
    workflow: str = 'workflow',
):
    """Persist and repair one workflow's todos and notification idempotently."""
    recipient_ids = resolve_workflow_recipients(
        db,
        *recipient_role_codes,
        workflow=workflow,
        business_type=business_type,
        business_id=business_id,
    )
    todos = [
        ensure_todo(
            db,
            title=title,
            description=description,
            module=module,
            assigned_user_id=user_id,
            business_type=business_type,
            business_id=business_id,
            priority=priority,
        )
        for user_id in recipient_ids
    ]
    notification = ensure_notification(
        db,
        title=title,
        content=notification_content,
        module=module,
        recipient_user_ids=list(dict.fromkeys([*(notification_recipient_user_ids or []), *recipient_ids])),
        category=category,
        created_by_id=created_by_id,
    )
    emit(
        'workflow_routed',
        workflow=workflow,
        business_type=business_type,
        business_id=business_id,
        recipient_user_ids=recipient_ids,
        todo_ids=[todo.id for todo in todos],
        notification_id=notification.id if notification else None,
    )
    return todos, notification


def _inventory_item_context(inventory: Inventory) -> dict:
    item = inventory.product or inventory.material or inventory.packaging_config
    safety_stock_qty = Decimal(getattr(item, 'safety_stock_qty', 0) or 0)
    available_quantity = Decimal(inventory.quantity or 0) - Decimal(inventory.reserved_quantity or 0)
    return {
        'item_name': getattr(item, 'name', None) or getattr(item, 'packaging_name', '未命名物料'),
        'item_code': getattr(item, 'product_code', None) or getattr(item, 'material_code', None) or (f'BZ-{item.id}' if item else '-'),
        'item_type': 'product' if inventory.product_id else ('material' if inventory.material_id else 'packaging'),
        'warehouse_name': inventory.warehouse.name if inventory.warehouse else f'仓库#{inventory.warehouse_id}',
        'safety_stock_qty': safety_stock_qty,
        'available_quantity': available_quantity,
    }


def _pending_low_stock_todos(db: Session, inventory_id: int) -> list[TodoItem]:
    return db.execute(
        select(TodoItem).where(
            TodoItem.business_type == LOW_STOCK_BUSINESS_TYPE,
            TodoItem.business_id == inventory_id,
            TodoItem.status != 'completed',
        )
    ).scalars().all()


def _sync_low_stock_alert_for_inventory(
    db: Session,
    inventory: Inventory,
    *,
    notify_on_recovery: bool = False,
):
    context = _inventory_item_context(inventory)
    safety_stock_qty = Decimal(context['safety_stock_qty'])
    available_quantity = Decimal(context['available_quantity'])
    pending_todos = _pending_low_stock_todos(db, inventory.id)
    pending_user_ids = [todo.assigned_user_id for todo in pending_todos]

    if safety_stock_qty <= 0:
        if pending_todos:
            complete_todos(db, business_type=LOW_STOCK_BUSINESS_TYPE, business_id=inventory.id)
        return

    if inventory.product_id:
        from services.replenishment_service import sync_product_low_stock_replenishment

        sync_product_low_stock_replenishment(db, inventory=inventory, notify_on_recovery=notify_on_recovery)
    elif inventory.material_id:
        from services.replenishment_service import sync_material_low_stock_replenishment

        sync_material_low_stock_replenishment(db, inventory=inventory, notify_on_recovery=notify_on_recovery)

    is_below = available_quantity < safety_stock_qty
    target_user_ids = list(dict.fromkeys(_role_user_ids(db, 'manager', 'chairman')))

    if is_below:
        missing_user_ids = [user_id for user_id in target_user_ids if user_id not in pending_user_ids]
        if not missing_user_ids:
            return

        description = (
            f"{context['warehouse_name']} 的 {context['item_name']}（{context['item_code']}）当前可用库存 "
            f"{float(available_quantity)}，已低于安全库存 {float(safety_stock_qty)}。"
        )
        for user_id in missing_user_ids:
            create_todo(
                db,
                title=f"安全库存预警：{context['item_name']}",
                description=description,
                module='inventory',
                assigned_user_id=user_id,
                business_type=LOW_STOCK_BUSINESS_TYPE,
                business_id=inventory.id,
            )
        create_notification(
            db,
            title='安全库存预警',
            content=description,
            module='inventory',
            recipient_user_ids=missing_user_ids,
            category='warning',
        )
        return

    if pending_todos:
        complete_todos(db, business_type=LOW_STOCK_BUSINESS_TYPE, business_id=inventory.id)
        if notify_on_recovery:
            create_notification(
                db,
                title='安全库存恢复',
                content=(
                    f"{context['warehouse_name']} 的 {context['item_name']}（{context['item_code']}）可用库存已恢复至 "
                    f"{float(available_quantity)}，不再低于安全库存 {float(safety_stock_qty)}。"
                ),
                module='inventory',
                recipient_user_ids=pending_user_ids,
                category='info',
                is_popup=False,
            )


def sync_low_stock_alerts(db: Session):
    finished_warehouse = db.execute(
        select(Warehouse).where(Warehouse.warehouse_type == 'finished').order_by(Warehouse.id.asc())
    ).scalars().first()
    raw_warehouse = db.execute(
        select(Warehouse).where(Warehouse.warehouse_type == 'raw').order_by(Warehouse.id.asc())
    ).scalars().first()
    if finished_warehouse:
        existing_product_ids = {
            row[0]
            for row in db.execute(
                select(Inventory.product_id).where(
                    Inventory.warehouse_id == finished_warehouse.id,
                    Inventory.product_id.is_not(None),
                )
            ).all()
        }
        product_ids = [
            row[0]
            for row in db.execute(select(Product.id).where(Product.is_active.is_(True))).all()
        ]
        for product_id in product_ids:
            if product_id not in existing_product_ids:
                ensure_inventory_record(db, warehouse_id=finished_warehouse.id, product_id=product_id)
    if raw_warehouse:
        existing_material_ids = {
            row[0]
            for row in db.execute(
                select(Inventory.material_id).where(
                    Inventory.warehouse_id == raw_warehouse.id,
                    Inventory.material_id.is_not(None),
                )
            ).all()
        }
        material_ids = [
            row[0]
            for row in db.execute(select(Material.id).where(Material.is_active.is_(True))).all()
        ]
        for material_id in material_ids:
            if material_id not in existing_material_ids:
                ensure_inventory_record(db, warehouse_id=raw_warehouse.id, material_id=material_id)
    packaging_ids = [
        row[0]
        for row in db.execute(
            select(PackagingConfig.id).where(
                PackagingConfig.entity_type == 'global',
                PackagingConfig.is_active.is_(True),
            )
        ).all()
    ]
    if packaging_ids:
        warehouses = db.execute(select(Warehouse.id)).all()
        existing_packaging_keys = {
            (row.warehouse_id, row.packaging_config_id)
            for row in db.execute(
                select(Inventory).where(Inventory.packaging_config_id.in_(packaging_ids))
            ).scalars().all()
        }
        for (warehouse_id,) in warehouses:
            for packaging_config_id in packaging_ids:
                if (warehouse_id, packaging_config_id) not in existing_packaging_keys:
                    ensure_inventory_record(
                        db,
                        warehouse_id=warehouse_id,
                        packaging_config_id=packaging_config_id,
                    )
    db.flush()
    inventories = db.execute(select(Inventory).order_by(Inventory.id.asc())).scalars().all()
    for inventory in inventories:
        _sync_low_stock_alert_for_inventory(db, inventory)
    db.flush()


def apply_inventory_change(
    db: Session,
    *,
    warehouse_id: int,
    quantity: Decimal,
    transaction_type: str,
    unit_cost: Decimal = Decimal('0'),
    total_cost: Decimal | None = None,
    cost_status: str | None = None,
    batch_no: str | None = None,
    product_id: int | None = None,
    material_id: int | None = None,
    packaging_config_id: int | None = None,
    related_type: str | None = None,
    related_id: int | None = None,
    sales_order_item_id: int | None = None,
    replace_opening_estimate: bool = False,
    created_by_id: int | None = None,
):
    # 入库也必须锁住成本行，避免两张采购单并发入库时覆盖移动平均价。
    inventory = ensure_inventory_record(
        db,
        warehouse_id=warehouse_id,
        product_id=product_id,
        material_id=material_id,
        packaging_config_id=packaging_config_id,
        for_update=True,
    )
    quantity = Decimal(quantity)
    previous_qty = Decimal(inventory.quantity or 0)
    previous_balance = Decimal(inventory.cost_balance or 0)
    if previous_qty == 0:
        previous_balance = Decimal("0")
    if previous_qty > 0 and previous_balance == 0 and Decimal(inventory.avg_unit_cost or 0) > 0:
        # ORM-created fixtures / pre-upgrade rows may not yet carry the balance.
        previous_balance = (previous_qty * Decimal(inventory.avg_unit_cost)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    previous_status = inventory.cost_status or "unpriced"
    if product_id and batch_no:
        from models import FactoryLot
        lot = db.scalar(select(FactoryLot).where(FactoryLot.batch_no == batch_no))
        if lot:
            formal_receipt = related_type == "factory_lot" and related_id == lot.id and lot.status == "putaway" and quantity > 0
            if not formal_receipt and lot.status != "stored":
                raise HTTPException(409, "该生产批次尚未正式入库，不能用于库存作业")
    if product_id and quantity < 0:
        from services.sales_batches import reserved
        held = reserved(db, warehouse_id, product_id, batch_no)
        if batch_no:
            physical = db.scalar(select(InventoryBatch.quantity).where(
                InventoryBatch.warehouse_id == warehouse_id, InventoryBatch.product_id == product_id,
                InventoryBatch.batch_no == batch_no)) or Decimal(0)
        else:
            batched = db.scalars(select(InventoryBatch.quantity).where(
                InventoryBatch.warehouse_id == warehouse_id, InventoryBatch.product_id == product_id,
                InventoryBatch.quantity > 0)).all()
            physical = previous_qty - sum(batched, Decimal(0))
        if -quantity > physical - held:
            raise HTTPException(409, "该批次余量已被销售置货锁定或数量不足")
    if product_id and quantity < 0:
        # Released factory stock must follow its physical lot on every outbound movement.
        from models import FactoryLot
        tracked = db.execute(select(InventoryBatch.batch_no, InventoryBatch.quantity)
            .join(FactoryLot, FactoryLot.batch_no == InventoryBatch.batch_no)
            .where(InventoryBatch.product_id == product_id, InventoryBatch.warehouse_id == warehouse_id,
                   InventoryBatch.quantity > 0).with_for_update()).all()
        balances = dict(tracked)
        if batch_no and batch_no not in balances and db.scalar(select(FactoryLot.id).where(FactoryLot.batch_no == batch_no)):
            raise HTTPException(409, "该生产批次尚未在此仓上架或已出完")
        if batch_no in balances:
            if -quantity > balances[batch_no]:
                raise HTTPException(409, "该成品批号库存不足")
        elif -quantity > previous_qty - sum(balances.values(), Decimal(0)):
            raise HTTPException(409, "请填写实际出库的生产批号，按批次核对数量")
    inventory.quantity = previous_qty + quantity
    if inventory.quantity < 0:
        raise ValueError('库存数量不能小于0')

    money_quantum = Decimal("0.0001")
    unit_quantum = Decimal("0.00000001")
    if quantity > 0:
        if Decimal(unit_cost) < 0 or (total_cost is not None and Decimal(total_cost) < 0):
            raise ValueError("入库成本不能为负数")
        movement_value = (Decimal(total_cost) if total_cost is not None else quantity * Decimal(unit_cost)).quantize(money_quantum, rounding=ROUND_HALF_UP)
        movement_unit_cost = (movement_value / quantity).quantize(unit_quantum, rounding=ROUND_HALF_UP)
        movement_status = cost_status or ("actual" if movement_value > 0 else "unpriced")
        if replace_opening_estimate and inventory.opening_cost_pending and previous_qty > 0 and movement_value > 0:
            # 首次真实采购仅重估尚在库的期初数量；历史出库流水保持原账面成本。
            replacement_balance = (previous_qty * movement_unit_cost).quantize(money_quantum, rounding=ROUND_HALF_UP)
            db.add(InventoryCostAdjustment(
                inventory_id=inventory.id,
                quantity=previous_qty,
                old_unit_cost=inventory.avg_unit_cost or 0,
                new_unit_cost=movement_unit_cost,
                old_cost_balance=previous_balance,
                new_cost_balance=replacement_balance,
                old_cost_status=previous_status,
                new_cost_status="actual",
                reason="首次采购价替代剩余期初库存暂估价",
                created_by_id=created_by_id,
            ))
            previous_balance = replacement_balance
            previous_status = "actual"
            inventory.opening_cost_pending = False
        inventory.cost_balance = previous_balance + movement_value
        inventory.cost_status = (
            movement_status if previous_qty == 0 else
            "unpriced" if "unpriced" in {previous_status, movement_status} else
            "estimated" if "estimated" in {previous_status, movement_status} else
            "actual"
        )
    elif quantity < 0:
        if previous_qty <= 0:
            raise ValueError("库存数量不足")
        issue_value = previous_balance if inventory.quantity == 0 else (previous_balance * (-quantity) / previous_qty).quantize(money_quantum, rounding=ROUND_HALF_UP)
        movement_value = -issue_value
        movement_unit_cost = (issue_value / (-quantity)).quantize(unit_quantum, rounding=ROUND_HALF_UP)
        movement_status = previous_status
        inventory.cost_balance = previous_balance - issue_value
        inventory.cost_status = previous_status if inventory.quantity else "unpriced"
        if not inventory.quantity:
            inventory.opening_cost_pending = False
    else:
        raise ValueError("库存变动数量不能为 0")
    inventory.avg_unit_cost = (
        (Decimal(inventory.cost_balance) / Decimal(inventory.quantity)).quantize(unit_quantum, rounding=ROUND_HALF_UP)
        if inventory.quantity else Decimal("0")
    )

    transaction = InventoryTransaction(
        transaction_no=next_business_no(db, 'KC'),
        transaction_type=transaction_type,
        warehouse_id=warehouse_id,
        product_id=product_id,
        material_id=material_id,
        packaging_config_id=packaging_config_id,
        batch_no=batch_no,
        quantity=quantity,
        unit_cost=movement_unit_cost,
        total_cost=movement_value,
        cost_status=movement_status,
        related_type=related_type,
        related_id=related_id,
        sales_order_item_id=sales_order_item_id,
        created_by_id=created_by_id,
    )
    db.add(transaction)

    if batch_no:
        batch = db.execute(
            select(InventoryBatch).where(
                InventoryBatch.warehouse_id == warehouse_id,
                InventoryBatch.batch_no == batch_no,
                InventoryBatch.product_id == product_id,
                InventoryBatch.material_id == material_id,
                InventoryBatch.packaging_config_id == packaging_config_id,
            )
        ).scalar_one_or_none()
        if batch is None:
            batch = InventoryBatch(
                warehouse_id=warehouse_id,
                product_id=product_id,
                material_id=material_id,
                packaging_config_id=packaging_config_id,
                batch_no=batch_no,
                quantity=0,
                unit_cost=movement_unit_cost,
            )
            db.add(batch)
        batch.quantity = Decimal(batch.quantity or 0) + quantity
        batch.unit_cost = movement_unit_cost

    db.flush()
    _sync_low_stock_alert_for_inventory(db, inventory, notify_on_recovery=True)
    return inventory, transaction


def create_cash_flow(
    db: Session,
    *,
    flow_type: str,
    business_type: str,
    business_id: int,
    related_no: str | None,
    amount: Decimal,
    happened_at: datetime,
    remark: str | None = None,
    company_account_id: int | None = None,
):
    # 历史流水允许未关联账户；所有新流水必须落到企业账户。未显式传入时，
    # 仅可在系统恰好维护一个启用企业账户时自动使用该账户，避免多账户错记。
    if company_account_id is None:
        accounts = db.execute(
            select(FinancialAccount.id).where(
                FinancialAccount.owner_type == "company",
                FinancialAccount.is_active.is_(True),
            ).order_by(FinancialAccount.id)
        ).scalars().all()
        if len(accounts) != 1:
            raise HTTPException(status_code=409, detail="新资金流水必须关联企业账户；请在业务单据中选择账户")
        company_account_id = accounts[0]
    account = db.get(FinancialAccount, company_account_id)
    if account is None or account.owner_type != "company" or not account.is_active:
        raise HTTPException(status_code=409, detail="资金流水必须关联启用的企业账户")
    record = CashFlowRecord(
        record_no=next_business_no(db, 'ZJ'),
        flow_type=flow_type,
        business_type=business_type,
        business_id=business_id,
        related_no=related_no,
        company_account_id=company_account_id,
        amount=amount,
        happened_at=happened_at,
        remark=remark,
    )
    db.add(record)
    db.flush()
    return record
