"""How long each step of a Vault's last Full Scan took (ADR-0064).

Only the progress bar of the next scan reads it: the share of each step. The
runtime status is lost at a restart, which is when the bar is wanted most. A
scan that follows the registration of the watches is kept apart from one that
does not: the first has one more step and reads the cloud ahead. Absent until
a scan has succeeded: no share is invented.
"""
from __future__ import annotations

from alembic import op


revision = "0026_scan_step_durations"
down_revision = "0025_excluded_files_deletion"
branch_labels = None
depends_on = None


SCHEMA = """
CREATE TABLE vault_scan_durations (
    vault_id bigint NOT NULL REFERENCES vaults(id) ON DELETE CASCADE,
    after_registration boolean NOT NULL,
    registration_seconds double precision,
    traversal_seconds double precision NOT NULL,
    cloud_seconds double precision NOT NULL,
    closing_seconds double precision NOT NULL,
    finished_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT vault_scan_durations_pkey PRIMARY KEY (vault_id, after_registration),
    CONSTRAINT vault_scan_durations_registration_ck
        CHECK ((registration_seconds IS NOT NULL) = after_registration),
    CONSTRAINT vault_scan_durations_positive_ck
        CHECK (LEAST(registration_seconds, traversal_seconds, cloud_seconds, closing_seconds) >= 0)
);
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    raise RuntimeError(
        "0026_scan_step_durations has no downgrade: restore a metadata backup instead"
    )
