"""Batch provenance and warehouse location, including opening balances."""
from alembic import op
import sqlalchemy as sa

revision = "d4c5d6e7f8a9"
down_revision = "d3b4c5d6e7f8"
branch_labels = None
depends_on = None


def upgrade():
    if "detail_json" not in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("inventory_batches")}:
        op.add_column("inventory_batches", sa.Column("detail_json", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("inventory_batches", "detail_json")
