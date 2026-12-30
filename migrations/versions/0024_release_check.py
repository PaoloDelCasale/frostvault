"""The Release Check: whether a newer FrostVault exists (#924, ADR-0060).

``release_check`` holds exactly one row: whether the daily check is on (it is,
until the Owner turns it off) and the newest release GitHub last named.

- ``read_at`` is when that answer arrived, ``checked_at`` when FrostVault last
  asked; a failed request keeps the answer.
"""
from __future__ import annotations

from alembic import op


revision = "0024_release_check"
down_revision = "0023_display_currency"
branch_labels = None
depends_on = None


SCHEMA = """
CREATE TABLE release_check (
    id smallint PRIMARY KEY DEFAULT 1,
    enabled boolean NOT NULL DEFAULT true,
    latest_version text COLLATE "C",
    read_at timestamptz,
    checked_at timestamptz,
    CONSTRAINT release_check_single_row_ck CHECK (id = 1),
    CONSTRAINT release_check_latest_version_ck CHECK (latest_version ~ '^[0-9]+[.][0-9]+[.][0-9]+$'),
    CONSTRAINT release_check_read_ck CHECK ((latest_version IS NULL) = (read_at IS NULL))
);

INSERT INTO release_check (id) VALUES (1);
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    raise RuntimeError(
        "0024_release_check has no downgrade: restore a metadata backup instead"
    )
