"""Material tickets and weighed production batches."""
from alembic import op
import sqlalchemy as sa

revision = "d1f2a3b4c5d6"
down_revision = "c0e1f2a3b4c5"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("bom_items")}
    for name in ("min_quantity", "max_quantity"):
        if name not in columns:
            op.add_column("bom_items", sa.Column(name, sa.Numeric(18, 4)))
    if not inspector.has_table("factory_material_tickets"):
        create_tickets()
    if not inspector.has_table("factory_lots"):
        create_lots()


def create_tickets():
    op.create_table("factory_material_tickets",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("task_id", sa.Integer, sa.ForeignKey("production_tasks.id"), nullable=False, index=True),
        sa.Column("material_id", sa.Integer, sa.ForeignKey("materials.id"), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("source_id", sa.Integer, sa.ForeignKey("factory_material_tickets.id")),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("requested", sa.Numeric(18, 4), nullable=False),
        sa.Column("actual", sa.Numeric(18, 4), nullable=False, default=0),
        sa.Column("consumed", sa.Numeric(18, 4), nullable=False, default=0),
        sa.Column("unit_cost", sa.Numeric(20, 8), nullable=False, default=0),
        sa.Column("batch_no", sa.String(80)),
        sa.Column("applicant_id", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("reviewer_id", sa.Integer, sa.ForeignKey("users.id")),
        sa.Column("keeper_id", sa.Integer, sa.ForeignKey("users.id")),
        sa.Column("attachment_id", sa.Integer, sa.ForeignKey("attachments.id")),
        sa.Column("note", sa.Text),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def create_lots():
    op.create_table("factory_lots",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("task_id", sa.Integer, sa.ForeignKey("production_tasks.id"), nullable=False, index=True),
        sa.Column("parent_lot_id", sa.Integer, sa.ForeignKey("factory_lots.id")),
        sa.Column("batch_no", sa.String(80), nullable=False, unique=True),
        sa.Column("quality_task_id", sa.Integer, sa.ForeignKey("quality_tasks.id"), nullable=False, unique=True),
        sa.Column("receipt_attachment_id", sa.Integer, sa.ForeignKey("attachments.id"), nullable=False),
        sa.Column("received_by", sa.Integer, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("quantity", sa.Numeric(18, 4), nullable=False),
        sa.Column("sample_quantity", sa.Numeric(18, 4), nullable=False, default=0),
        sa.Column("material_cost", sa.Numeric(20, 4), nullable=False),
        sa.Column("sources", sa.JSON, nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("grade", sa.String(30)),
        sa.Column("location", sa.String(120), nullable=False),
        sa.Column("staging_location", sa.String(120), nullable=False),
        sa.Column("moved_by", sa.Integer, sa.ForeignKey("users.id")),
        sa.Column("moved_at", sa.DateTime),
        sa.Column("disposition", sa.Text),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    op.drop_table("factory_lots")
    op.drop_table("factory_material_tickets")
    op.drop_column("bom_items", "max_quantity")
    op.drop_column("bom_items", "min_quantity")
