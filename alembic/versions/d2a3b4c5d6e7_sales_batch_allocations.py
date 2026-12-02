"""Reserve physical batches for sales placement."""
from alembic import op
import sqlalchemy as sa

revision = "d2a3b4c5d6e7"
down_revision = "d1f2a3b4c5d6"
branch_labels = None
depends_on = None


def upgrade():
    if sa.inspect(op.get_bind()).has_table("sales_batch_allocations"):
        return
    op.create_table(
        "sales_batch_allocations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("sales_order_item_id", sa.Integer(), sa.ForeignKey("sales_order_items.id"), nullable=False, index=True),
        sa.Column("warehouse_id", sa.Integer(), sa.ForeignKey("warehouses.id"), nullable=False),
        sa.Column("batch_no", sa.String(80)),
        sa.Column("quantity", sa.Numeric(18, 4), nullable=False),
        sa.Column("shipped_quantity", sa.Numeric(18, 4), nullable=False),
        sa.Column("released", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    op.drop_table("sales_batch_allocations")
