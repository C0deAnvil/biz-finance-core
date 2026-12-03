"""Preview old-task removal; --apply first backs up then deletes empty tasks or archives linked history."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select
from database import SessionLocal
from models import User,Role,Inventory,InventoryTransaction
from services import legacy_production_cleanup as cleanup
from services.time_utils import now_local


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    with SessionLocal() as db:
        try:
            admin=db.scalar(select(User).join(Role).where(Role.code=="system_admin",User.is_active.is_(True)).order_by(User.id))
            if not admin:
                raise RuntimeError("需要启用的系统管理员账号记录日志")
            tasks=cleanup.candidates(db)
            rows=cleanup.plan(db,tasks)
            print(json.dumps({"mode":"APPLY" if args.apply else "PREVIEW", "delete":sum(r['action']=='delete' for r in rows),
                "archive":sum(r['action']=='archive' for r in rows),"tasks":[dict(id=r['task'].id,no=r['task'].task_no,action=r['action'],reason=r['reason']) for r in rows]},ensure_ascii=False,indent=2))
            if not args.apply:
                db.rollback()
                return
            target=Path("output/backups")/("legacy-production-"+now_local().strftime('%Y%m%d-%H%M%S-%f')+".json")
            target.parent.mkdir(parents=True,exist_ok=True)
            def serialize(row):
                return {c.name:getattr(row,c.name) for c in row.__table__.c}
            backup=[dict(task=serialize(r['task']),usages=[serialize(u) for u in r['usages']],
                         requests=[serialize(o) for o in cleanup.linked_requests(db,r['task'],r['usages'])]) for r in rows]
            with target.open('x',encoding='utf-8') as stream:
                json.dump(backup,stream,ensure_ascii=False,indent=2,default=str)
            def signature():
                return (db.execute(select(Inventory.id,Inventory.quantity,Inventory.reserved_quantity,Inventory.cost_balance).order_by(Inventory.id)).all(),
                        db.execute(select(InventoryTransaction.id,InventoryTransaction.quantity,InventoryTransaction.total_cost).order_by(InventoryTransaction.id)).all())
            before=signature()
            cleanup.apply(db,rows,admin,str(target.resolve()))
            if signature()!=before:
                raise RuntimeError("库存或成本流水发生非预期变化，已中止并回滚")
            db.commit()
            print("COMMITTED. Backup:",target.resolve())
        except Exception:
            db.rollback()
            raise


if __name__=='__main__':
    main()
