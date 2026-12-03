"""Preview/apply product opening batches without changing stock or financial totals.

Run from project root after alembic upgrade head; stop business writes while applying.
Default is a rolled-back preview. --apply commits the entire conversion atomically.
"""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select
from database import SessionLocal
from models import Inventory, InventoryTransaction, Role, SalesOrderItem, User
from services.inventory_batch_details import convert_opening_products
from services.time_utils import now_local


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, default=now_local().date(),
                        help="Assumed production/receipt date, YYYY-MM-DD (default: today UTC+8)")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--details", action="store_true", help="Print each affected stock record")
    args = parser.parse_args()
    with SessionLocal() as db:
        try:
            admin = db.scalar(select(User).join(Role).where(
                Role.code == "system_admin", User.is_active.is_(True)).order_by(User.id))
            if not admin:
                raise RuntimeError("需要一个启用的系统管理员账号记录转换日志")
            def signature():
                return (
                    db.execute(select(Inventory.id, Inventory.quantity, Inventory.reserved_quantity,
                        Inventory.cost_balance, Inventory.avg_unit_cost, Inventory.cost_status).order_by(Inventory.id)).all(),
                    db.execute(select(SalesOrderItem.id, SalesOrderItem.placed_quantity,
                        SalesOrderItem.shipped_quantity, SalesOrderItem.reserved_quantity).order_by(SalesOrderItem.id)).all(),
                    db.scalar(select(func.count()).select_from(InventoryTransaction)),
                )
            before = signature()
            result = convert_opening_products(db, args.date, admin.id)
            db.flush()
            if signature() != before:
                raise RuntimeError("库存、成本、订单数量或流水发生非预期变更，已中止转换")
            print(json.dumps({"mode": "APPLY" if args.apply else "PREVIEW (rolled back)",
                "date": args.date.isoformat(), "worker_no": "000",
                "stock_count": len(result), "new_batches": sum(r["batches"] for r in result),
                "enriched_batches": sum(r["enriched"] for r in result),
                "stocks": result if args.details else result[:3]},
                ensure_ascii=False, indent=2))
            if args.apply:
                db.commit()
                print("COMMITTED. Stock totals, costs and order reservations are unchanged.")
            else:
                db.rollback()
                print("PREVIEW ONLY. Run with --apply to commit.")
        except Exception:
            db.rollback()
            raise


if __name__ == "__main__":
    main()
