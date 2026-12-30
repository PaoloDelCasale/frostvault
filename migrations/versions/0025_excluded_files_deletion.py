"""Cloud deletion of excluded files that are still on the server (ADR-0061).

``cloud_purge_requests.excluded_files`` marks a Delayed Cloud Deletion the
Owner asked for files excluded from upload, whose Local Copy is present. Every
existing request covered files with no Local Copy, so none is.

``cleanup_batches_guard`` keeps refusing a grant for a file with a Local Copy,
except for such a request, where the Local Copy must be present.
"""
from __future__ import annotations

from alembic import op


revision = "0025_excluded_files_deletion"
down_revision = "0024_release_check"
branch_labels = None
depends_on = None


SCHEMA = """
ALTER TABLE cloud_purge_requests
    ADD COLUMN excluded_files boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT cloud_purge_requests_excluded_files_ck
        CHECK (NOT (excluded_files AND (automatic OR stop_protection)));

CREATE OR REPLACE FUNCTION cleanup_batches_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        NEW.created_at := now();
        IF NEW.purge_group_id IS NOT NULL THEN
            -- A claimed cloud-purge Job of a Delayed Cloud Deletion request
            -- consented to this very Current, and no Local Copy is present; or,
            -- in a deletion of excluded files, the Local Copy is (ADR-0061).
            IF NOT EXISTS (
                SELECT 1 FROM files f
                JOIN archive_versions c ON c.id = f.current_version_id
                JOIN jobs j ON j.file_id = f.id AND j.vault_id = f.vault_id
                JOIN cloud_purge_requests r ON r.group_id = j.group_id
                WHERE f.id = NEW.file_id AND f.vault_id = NEW.vault_id
                  AND j.group_id = NEW.purge_group_id AND j.action = 'cloud-purge'
                  AND j.status = 'cleaning' AND j.archive_version_id = c.id
                  AND c.integrity = 'verified' AND f.replacing_version_id IS NULL
                  AND f.held_version_id IS NULL
                  AND CASE WHEN r.excluded_files THEN f.local_presence = 'present'
                           ELSE f.local_presence IS NULL OR f.local_presence = 'missing' END
            ) THEN
                RAISE EXCEPTION 'a cloud deletion grants only the consented Current of a claimed purge'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM files f JOIN archive_versions k ON k.id = f.current_version_id
            WHERE f.id = NEW.file_id AND f.vault_id = NEW.vault_id
              AND k.id = NEW.keeper_id AND k.integrity = 'verified'
        ) THEN
            RAISE EXCEPTION 'a cleanup keeper is the verified Current of its file'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP = 'DELETE' THEN
        IF EXISTS (SELECT 1 FROM cleanup_candidates WHERE batch_id = OLD.id) THEN
            RAISE EXCEPTION 'a cleanup batch ends only after its candidate versions are removed'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN OLD;
    END IF;
    IF (NEW.id, NEW.vault_id, NEW.file_id, NEW.keeper_id, NEW.purge_group_id, NEW.provider,
        NEW.path_since, NEW.source_root, NEW.root_identity, NEW.created_at)
       IS DISTINCT FROM
       (OLD.id, OLD.vault_id, OLD.file_id, OLD.keeper_id, OLD.purge_group_id, OLD.provider,
        OLD.path_since, OLD.source_root, OLD.root_identity, OLD.created_at)
       OR (NEW.job_id IS NOT NULL AND NEW.job_id IS DISTINCT FROM OLD.job_id) THEN
        RAISE EXCEPTION 'a cleanup batch is frozen'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END
$$;
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    raise RuntimeError(
        "0025_excluded_files_deletion has no downgrade: restore a metadata backup instead"
    )
