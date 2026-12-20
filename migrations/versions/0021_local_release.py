"""A Local Release is recorded on the file (#893, ADR-0058).

``files.local_released_at`` is when FrostVault released the file's Local Copy
(a ``free-space`` Job, manual or automatic, or its reconciliation after a
restart): the Owner chose to keep the file only in the cloud. It is NULL for
every other file, including one whose Local Copy is missing because it was
deleted on the server. It holds only while the Local Copy stays missing
(``files_local_release_ck``): any observation of a Local Copy at the file
ends it, a scan or the watcher seeing the path still absent keeps it.

Backfill: a file whose Local Copy is missing today and whose latest completed
``free-space`` Job targeted its Current, and that was not seen on the server
after the Job, gets the Job's completion time. Older releases left no trace
(their Jobs were collected, or Current changed since) and stay unrecorded.
"""
from __future__ import annotations

from alembic import op


revision = "0021_local_release"
down_revision = "0020_kept_cloud_key_copies"
branch_labels = None
depends_on = None


SCHEMA = """
ALTER TABLE files
    ADD COLUMN local_released_at timestamptz,
    ADD CONSTRAINT files_local_release_ck CHECK (
        local_released_at IS NULL OR local_presence IS NOT DISTINCT FROM 'missing'
    );

UPDATE files f
SET local_released_at = latest.finished_at
FROM (
    SELECT DISTINCT ON (j.file_id) j.file_id, j.archive_version_id, j.finished_at
    FROM jobs j
    WHERE j.action = 'free-space' AND j.status = 'completed'
    ORDER BY j.file_id, j.finished_at DESC, j.id DESC
) latest
WHERE latest.file_id = f.id
  AND f.local_presence = 'missing'
  AND f.current_version_id IS NOT NULL
  AND latest.archive_version_id = f.current_version_id
  -- Not seen on the server since: a copy that came back and left again was
  -- deleted, not released.
  AND (f.local_seen_at IS NULL OR f.local_seen_at <= latest.finished_at);
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    raise RuntimeError(
        "0021_local_release has no downgrade: restore a metadata backup instead"
    )
