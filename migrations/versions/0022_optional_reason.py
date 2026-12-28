"""The reason of a cloud deletion is optional (#905).

``cloud_purge_requests.reason`` and ``vault_deletions.reason`` may be NULL: the
Owner gave none. A recorded reason still is 1 to 500 characters long, so an
empty text is never stored. Existing reasons stay as they are.
"""
from __future__ import annotations

from alembic import op


revision = "0022_optional_reason"
down_revision = "0021_local_release"
branch_labels = None
depends_on = None


SCHEMA = """
ALTER TABLE cloud_purge_requests ALTER COLUMN reason DROP NOT NULL;
ALTER TABLE vault_deletions ALTER COLUMN reason DROP NOT NULL;
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    raise RuntimeError(
        "0022_optional_reason has no downgrade: restore a metadata backup instead"
    )
