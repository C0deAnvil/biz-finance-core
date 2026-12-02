"""Allocate one production supply to multiple demands."""
from alembic import op
import sqlalchemy as sa

revision = "d3b4c5d6e7f8"
down_revision = "d2a3b4c5d6e7"
branch_labels = None
depends_on = None


def upgrade():
    if sa.inspect(op.get_bind()).has_table("production_supply_allocations"):
        return
    op.create_table(
        "production_supply_allocations",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("task_id", sa.Integer, sa.ForeignKey("production_tasks.id"), nullable=False, index=True),
        sa.Column("demand_id", sa.Integer, sa.ForeignKey("fulfillment_demands.id"), nullable=False, index=True),
        sa.Column("quantity", sa.Numeric(18, 4), nullable=False),
        sa.Column("received_quantity", sa.Numeric(18, 4), nullable=False),
        sa.UniqueConstraint("task_id", "demand_id", name="uq_production_supply_demand"),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
    )
    op.execute("""
        INSERT INTO production_supply_allocations
            (task_id, demand_id, quantity, received_quantity, created_at, updated_at)
        SELECT t.id, d.id,
            CASE WHEN t.planned_quantity < d.required_quantity THEN t.planned_quantity ELSE d.required_quantity END,
            0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
        FROM production_tasks t
        JOIN fulfillment_demands d ON d.id = t.fulfillment_demand_id
        WHERE t.status IN ('factory_open', 'factory_review')
          AND d.status <> 'cancelled' AND d.required_quantity > 0
    """)


def downgrade():
    op.drop_table("production_supply_allocations")
