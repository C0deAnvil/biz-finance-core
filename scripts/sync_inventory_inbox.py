"""Preview/backfill the unified inventory inbox without changing stock or costs."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sqlalchemy import select
from database import SessionLocal
from models import Inventory,InventoryTransaction,InventoryOperationRequest,SalesOrderItem,User,Role
from services.factory_inventory_requests import repair as repair_factory
from services.sales_inventory_requests import repair as repair_sales
from services.core import write_operation_log
from services.time_utils import now_local


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    with SessionLocal() as db:
        try:
            def signature():
                return (db.execute(select(Inventory.id,Inventory.quantity,Inventory.reserved_quantity,Inventory.cost_balance).order_by(Inventory.id)).all(),
                    db.execute(select(InventoryTransaction.id,InventoryTransaction.quantity,InventoryTransaction.total_cost).order_by(InventoryTransaction.id)).all(),
                    db.execute(select(SalesOrderItem.id,SalesOrderItem.shipped_quantity,SalesOrderItem.placed_quantity,SalesOrderItem.reserved_quantity).order_by(SalesOrderItem.id)).all())
            before=signature()
            old=list(db.scalars(select(InventoryOperationRequest).order_by(InventoryOperationRequest.id)))
            saved=[{c.name:getattr(r,c.name) for c in r.__table__.c} for r in old]
            original={r.id:r.status for r in old}
            target=None
            if args.apply:
                target=Path('output/backups')/('inventory-inbox-'+now_local().strftime('%Y%m%d-%H%M%S-%f')+'.json')
                target.parent.mkdir(parents=True,exist_ok=True)
                with target.open('x',encoding='utf-8') as stream:json.dump(saved,stream,ensure_ascii=False,indent=2,default=str)
            repair_factory(db);repair_sales(db);db.flush()
            if signature()!=before:
                raise RuntimeError('库存、成本流水或销售占货数量发生非预期变化，已中止同步')
            rows=list(db.scalars(select(InventoryOperationRequest)))
            result={'new_requests':sum(r.id not in original for r in rows),'changed_statuses':sum(r.id in original and r.status!=original[r.id] for r in rows)}
            print(json.dumps(result))
            if args.apply:
                admin=db.scalar(select(User).join(Role).where(Role.code=='system_admin',User.is_active.is_(True)).order_by(User.id))
                if not admin:raise RuntimeError('需要启用的管理员记录同步日志')
                write_operation_log(db,user_id=admin.id,module='inventory',action='sync_inventory_inbox',content='同步新生产与按批次销售发货请求，停用旧流程请求',after_data={**result,'backup':str(target.resolve())})
                db.commit();print('COMMITTED. Stock, costs and sales quantities unchanged. Backup:',target.resolve())
            else:
                db.rollback();print('PREVIEW ONLY. Run with --apply to commit.')
        except Exception:
            db.rollback();raise


if __name__=='__main__':main()
