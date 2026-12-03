"""Worker-facing task sheet, excluding customer details, sales prices and costs."""
from io import BytesIO
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Spacer
from sqlalchemy import select
from models import PlacementPrintJob
from services.stock_transfer_printing import _p


def enqueue(db, task):
    row = db.scalar(select(PlacementPrintJob).where(
        PlacementPrintJob.production_task_id == task.id, PlacementPrintJob.document_kind == "production"))
    if not row:
        row = PlacementPrintJob(production_task_id=task.id, document_kind="production", status="pending")
        db.add(row)
        db.flush()
    return row


def render_task_pdf(task):
    meta = task.ext_json or {}
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=16*mm, rightMargin=16*mm,
                            topMargin=14*mm, bottomMargin=14*mm, title="生产任务单 "+task.task_no)
    story = [_p("生产任务单",19,1,True), Spacer(1,7*mm)]
    fields = [
        ("任务编号",task.task_no,"制单日期",task.created_at.strftime("%Y-%m-%d") if task.created_at else "-"),
        ("生产产品",task.product.name,"产品编码",task.product.product_code),
        ("产品规格",meta.get("specification"),"包装",meta.get("packaging")),
        ("期望产量",f"{task.planned_quantity.normalize():f} {meta.get('unit','')}","车间 / 班组",meta.get("workshop")),
        ("执行工人",meta.get("worker"),"工人编号",meta.get("worker_id")),
        ("生产负责人",task.created_by.full_name if task.created_by else "-","目标仓库",task.warehouse.name if task.warehouse else "-"),
    ]
    table=Table([[_p(v,bold=(i%2==0)) for i,v in enumerate(row)] for row in fields],
                colWidths=[27*mm,62*mm,27*mm,62*mm])
    table.setStyle(TableStyle([("GRID",(0,0),(-1,-1),.8,colors.black),
        ("VALIGN",(0,0),(-1,-1),"MIDDLE"),("TOPPADDING",(0,0),(-1,-1),7),("BOTTOMPADDING",(0,0),(-1,-1),7)]))
    story += [table,Spacer(1,7*mm),_p("生产要求",12,bold=True),_p(task.notes or "按工艺及现场作业要求生产。"),Spacer(1,6*mm),_p("领料参考（可分批申请，由库管核对实发）",11,bold=True)]
    data=[[_p(v,bold=True) for v in ["原料","单位","参考用量范围","本次申请（手填）"]]]
    for usage in task.usages:
        limits=meta.get("limits",{}).get(str(usage.material_id),[])
        data.append([_p(usage.material.name),_p(usage.material.unit),_p(" ～ ".join(str(v) for v in limits)),_p(" ")])
    table=Table(data,colWidths=[62*mm,20*mm,62*mm,34*mm],repeatRows=1)
    table.setStyle(TableStyle([("GRID",(0,0),(-1,-1),.7,colors.black),
        ("VALIGN",(0,0),(-1,-1),"MIDDLE"),("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),8)]))
    story += [table,Spacer(1,6*mm),_p("操作流程：申请领料 → 库管实际出库 → 核对待检实收 → 逐批质检 → 正式入库。"),
        _p("数量以库管核对实收为准。纸质填写内容需录入系统并附凭证。"),Spacer(1,14*mm),
        _p("生产负责人：____________    执行工人：____________    日期：____________")]
    doc.build(story)
    return buffer.getvalue()
