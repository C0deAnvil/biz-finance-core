"""生产补货需求与分批领料、待检实收、逐批质检和正式上架的接口测试。"""

from helpers import (
    allow_quality_inbound,
    complete_operation_request,
    create_bom,
    create_material,
    create_production_product,
    find_operation_request,
    find_quality_task_by_batch,
    raw_material_inbound,
    request_operation_items,
    stock_of,
    submit_inspection,
    uniq,
    warehouse_map,
)


def _create_production_setup(client, login, *, planned_quantity: float = 10, material_usage_qty: float = 20):
    """创建原料/成品/BOM/原料库存,返回 (product_id, material_id, warehouses)。"""
    warehouses = warehouse_map(client, login)
    material_id = create_material(client, login)
    product_id = create_production_product(client, login)
    create_bom(client, login, product_id=product_id, material_id=material_id, standard_quantity=2)
    raw_material_inbound(client, login, material_id=material_id, quantity=material_usage_qty * 10, warehouse_id=warehouses["raw"])
    return product_id, material_id, warehouses


def _create_demand(client, login, product_id: int, shortage: float) -> int:
    login("inventory01")
    resp = client.post(
        "/api/inventory/fulfillment-demands",
        json={"product_id": product_id, "shortage_quantity": shortage, "remark": "pytest 补货需求"},
    )
    assert resp.status_code == 200, f"创建补货需求失败: {resp.text}"
    return resp.json()["data"]["id"]


def _find_demand(client, login, demand_id: int) -> dict:
    """补货需求只有列表接口,按 id 过滤。"""
    login("inventory01")
    resp = client.get("/api/inventory/fulfillment-demands")
    assert resp.status_code == 200, f"补货需求列表失败: {resp.text}"
    for row in resp.json().get("data") or []:
        if int(row.get("id") or 0) == demand_id:
            return row
    raise AssertionError(f"未找到补货需求 #{demand_id}")


def _create_task(client, login, *, product_id: int, demand_id: int | None = None, planned_quantity: float) -> int:
    login("production01")
    payload = {
        "product_id": product_id,
        "planned_quantity": planned_quantity,
        "warehouse_id": None,
        "notes": "pytest 生产任务",
    }
    if demand_id:
        payload["fulfillment_demand_id"] = demand_id
    resp = client.post("/api/production/tasks", json=payload)
    assert resp.status_code == 200, f"创建生产任务失败: {resp.text}"
    return resp.json()["data"]["id"]


def _task_detail(client, login, task_id: int) -> dict:
    login("production01")
    resp = client.get(f"/api/production/tasks/{task_id}")
    assert resp.status_code == 200, f"查询生产任务失败: {resp.text}"
    return resp.json().get("data") or {}


def _submit_material_request(client, login, task_id: int, material_id: int, quantity: float) -> None:
    login("production01")
    resp = client.post(
        f"/api/production/tasks/{task_id}/material-request",
        json={"material_usages": [{"material_id": material_id, "requested_quantity": quantity, "reason": "pytest 领料"}]},
    )
    assert resp.status_code == 200, f"提交领料申请失败: {resp.text}"


def _approve_material_usage(client, login, usage_id: int) -> None:
    login("inventory01")
    resp = client.post(
        f"/api/production/special-requests/{usage_id}/approve",
        json={"decision": "approved", "remark": "pytest 库存审批"},
    )
    assert resp.status_code == 200, f"领料审批失败: {resp.text}"


def _complete_task(client, login, task_id: int, produced: float) -> dict:
    login("production01")
    resp = client.post(
        f"/api/production/tasks/{task_id}/complete",
        json={"produced_quantity": produced, "scrap_quantity": 0, "requires_quality": True, "preliminary_acceptance_note": "pytest 完工初验"},
    )
    assert resp.status_code == 200, f"完工登记失败: {resp.text}"
    return resp.json().get("data") or {}


def _production_material_issue_full(client, login, *, task_id: int) -> None:
    """走完领料流程:提交领料 → 库存审批 → 库管执行原料出库。"""
    detail = _task_detail(client, login, task_id)
    usages = detail.get("usages") or []
    assert usages, f"任务应自动生成 BOM 领料明细: {detail}"
    usage = usages[0]
    _submit_material_request(client, login, task_id, usage["material_id"], float(usage["planned_quantity"]))
    _approve_material_usage(client, login, usage["id"])

    # 审批后触发原料出库作业(production_material_issue)
    op = find_operation_request(client, login, category="production_material_issue", source_id=task_id, statuses={"pending"})
    complete_operation_request(client, login, request_id=op["id"], items=request_operation_items(op))

    detail = _task_detail(client, login, task_id)
    assert detail["status"] == "material_issued", f"出库后任务应为已领料,实际: {detail['status']}"


def test_manual_demand_routes_production(client, login):
    """生产型产品手动补货需求应路由到生产(fulfillment_mode=production, 状态 pending)。"""
    product_id, _, _ = _create_production_setup(client, login)
    demand_id = _create_demand(client, login, product_id, shortage=10)
    demand = _find_demand(client, login, demand_id)
    assert demand.get("fulfillment_mode") == "production", demand
    assert demand.get("status") == "pending", demand


def test_production_task_full_chain(client, login, tmp_path, monkeypatch):
    """从正式 HTTP 入口核对实际出库、纸质凭证、待检实收和库管上架。"""
    from decimal import Decimal
    from sqlalchemy import select
    from config import settings
    from database import SessionLocal
    from models import BOM, BOMItem, Material, Product, User, Warehouse
    from services.core import apply_inventory_change

    from dataclasses import replace
    monkeypatch.setattr("api.routers.files.settings", replace(settings, upload_dir=tmp_path))
    with SessionLocal() as db:
        raw = db.scalar(select(Warehouse).where(Warehouse.code == "LANGFANG_RAW"))
        qc = db.scalar(select(User).where(User.username == "quality01"))
        # This fixture has its own warehouse and inspector assignment.
        wh = Warehouse(code=uniq("WH"), name=uniq("测试成品仓"), warehouse_type="finished", qc_user_id=qc.id)
        product = Product(product_code=uniq("P"), name=uniq("成品"), unit="吨", fulfillment_mode="production")
        material = Material(material_code=uniq("M"), name=uniq("原料"))
        db.add_all([wh, product, material])
        db.flush()
        bom = BOM(product_id=product.id)
        db.add(bom)
        db.flush()
        db.add(BOMItem(bom_id=bom.id, material_id=material.id, standard_quantity=Decimal(1)))
        input_batch = uniq("RAW")
        apply_inventory_change(db, warehouse_id=raw.id, material_id=material.id, quantity=Decimal(3),
                               transaction_type="purchase_inbound", batch_no=input_batch, unit_cost=Decimal(12))
        db.commit()
        product_id, material_id, warehouse_id = product.id, material.id, wh.id

    def post(path, **kwargs):
        response = client.post(path, **kwargs)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def upload(kind, ident):
        return post("/api/files/upload", data={"business_type": kind, "business_id": ident, "attachment_type": "核算凭证"},
                    files={"file": ("proof.pdf", b"%PDF-1.4 test proof", "application/pdf")})["id"]

    login("production01")
    task = post("/api/production/tasks", json={"product_id": product_id, "planned_quantity": "1.4",
                "workshop": "测试车间", "warehouse_id": warehouse_id})
    route = f"/api/production/factory/{task['id']}"
    post(route + "/materials", json={"kind": "issue", "material_id": material_id, "quantity": "1.4"})
    login("inventory_super01")
    ticket = client.get(route).json()["data"]["tickets"][0]["id"]
    post(f"{route}/tickets/{ticket}/post", json={"quantity": "1.4", "batch_no": input_batch,
                                                 "attachment_id": upload("factory_ticket", ticket)})
    post(route + "/receipt", json={"quantity": "1.4", "confirmation": "1.4", "location": "待检一排",
         "attachment_id": upload("factory_receipt", task["id"]), "lot_inputs": [{str(ticket): 1}, {str(ticket): ".4"}]})
    lots = client.get(route).json()["data"]["lots"]
    assert len(lots) == 2
    assert stock_of(client, login, warehouse_id=warehouse_id, product_id=product_id) == 0
    for lot in lots:
        login("quality01")
        report = upload("factory_qc", lot["quality_id"])
        post("/api/quality/inspections", json={"quality_task_id": lot["quality_id"], "sequence_no": 1,
             "result_text": "检验合格", "grade": "高级品", "inspected_quantity": lot["quantity"], "report_attachment_id": report})
        login("inventory_super01")
        post(f"{route}/lots/{lot['id']}/move", json={"quantity": lot["quantity"], "location": "成品二排"})
    login("production01")
    post(route + "/close", json={"approve": True})
    assert _task_detail(client, login, task["id"])["status"] == "completed"
    assert stock_of(client, login, warehouse_id=warehouse_id, product_id=product_id) == 1.4
