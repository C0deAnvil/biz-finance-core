"""Daily production records and durable production task printing."""
from alembic import op
import sqlalchemy as sa
import json

revision = "d5d6e7f8a9b0"
down_revision = "d4c5d6e7f8a9"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("factory_production_runs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("run_no", sa.String(80), nullable=False, unique=True),
        sa.Column("task_id", sa.Integer, sa.ForeignKey("production_tasks.id"), nullable=False, index=True),
        sa.Column("production_date", sa.Date, nullable=False),
        sa.Column("snapshot", sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("task_id", "production_date", name="uq_factory_run_task_date"))
    with op.batch_alter_table("factory_lots") as batch:
        batch.add_column(sa.Column("run_id", sa.Integer, nullable=True))
        batch.create_foreign_key("fk_factory_lot_run", "factory_production_runs", ["run_id"], ["id"])
        batch.create_index("ix_factory_lots_run_id", ["run_id"])
    with op.batch_alter_table("placement_print_jobs") as batch:
        batch.alter_column("queue_id", existing_type=sa.Integer, nullable=True)
        batch.add_column(sa.Column("production_task_id", sa.Integer, nullable=True))
        batch.create_foreign_key("fk_print_job_production_task", "production_tasks", ["production_task_id"], ["id"])
        batch.create_unique_constraint("uq_print_job_production_kind", ["production_task_id", "document_kind"])
    bind = op.get_bind()
    runs = sa.Table("factory_production_runs", sa.MetaData(), autoload_with=bind)
    found = {}
    for row in bind.execute(sa.text("""
        SELECT l.id, l.task_id, l.created_at, t.created_by_id, t.ext_json
        FROM factory_lots l JOIN production_tasks t ON t.id=l.task_id
        ORDER BY l.id
    """)).mappings().all():
        created = row["created_at"]
        if isinstance(created, str):
            from datetime import datetime
            created = datetime.fromisoformat(created)
        day = created.date()
        key = (row["task_id"], day)
        if key not in found:
            meta = row["ext_json"] or {}
            if isinstance(meta, str):
                meta = json.loads(meta)
            worker = meta.get("worker_id", 0)
            result = bind.execute(runs.insert().values(
                run_no=f"RC{day:%y%m%d}-{int(worker):03d}-{row['task_id']}",
                task_id=row["task_id"], production_date=day, created_at=created, updated_at=created,
                snapshot={**meta, "responsible_id": row["created_by_id"], "backfilled": True}))
            found[key] = result.inserted_primary_key[0]
        bind.execute(sa.text("UPDATE factory_lots SET run_id=:run WHERE id=:id"),
                     {"run": found[key], "id": row["id"]})


def downgrade():
    with op.batch_alter_table("placement_print_jobs") as batch:
        batch.drop_constraint("uq_print_job_production_kind", type_="unique")
        batch.drop_constraint("fk_print_job_production_task", type_="foreignkey")
        batch.drop_column("production_task_id")
    with op.batch_alter_table("factory_lots") as batch:
        batch.drop_constraint("fk_factory_lot_run", type_="foreignkey")
        batch.drop_index("ix_factory_lots_run_id")
        batch.drop_column("run_id")
    op.drop_table("factory_production_runs")
